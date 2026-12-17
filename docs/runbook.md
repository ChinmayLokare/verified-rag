# Runbook

How to deploy VerifiedRAG and what to do when an alert fires. The design is in [design.md](design.md) section 12 and [ADR-14](adr/0014-production-on-lambda.md).

**What runs where**

| Piece | Where | Cost |
|---|---|---|
| API (FastAPI + agent + verifier) | AWS Lambda container behind a Function URL | free tier |
| Users and sign-in | Amazon Cognito (Lite tier) | free under 10,000 monthly users |
| Secrets | SSM Parameter Store (SecureString) | free |
| Logs, metrics, alarms | CloudWatch (EMF log lines, 5 alarms), SNS email | free tier |
| Budget alert | AWS Budgets | free (first two budgets) |
| Database | Neon free tier (Postgres + pgvector) | free |
| Answer model | Claude Haiku 5.5 via the Anthropic API | pay per token, capped per day in code |
| Web app | GitHub Pages | free |

Everything in AWS is created by Terraform in `infra/`. Nothing is created by hand in the AWS console.

## First deployment

Each step ends with a check.

**1. The database (Neon).**

- In the Neon console, create a project in the same region as Lambda (`us-east-1`), then copy its connection string. Use the pooled form, with `sslmode=require`.
- Run the migrations from your machine:
  ```sh
  DATABASE_URL='postgresql://...' python -m uv run vrag migrate
  ```
- Migrations 0006 and 0007 grant the read-only role `vrag_reader` (with the `SET` option) to the user that ran the migrations. The API must connect as that same user: Neon's owner isn't a superuser, so it can only run `SET ROLE vrag_reader` because of that grant. Check: `psql "$NEON_URL" -tAc "select pg_has_role(current_user, 'vrag_reader', 'SET')"` prints `t`.
- Copy the data from the local database instead of re-ingesting it, which would mean re-embedding 24k passages:
  ```sh
  docker compose exec -T postgres pg_dump -U vrag -d vrag --data-only --no-owner --no-privileges --exclude-table=requests --exclude-table=schema_migrations > data/dump.sql
  docker compose exec -T postgres psql "$NEON_DIRECT_URL" -1 -v ON_ERROR_STOP=1 -q < data/dump.sql
  ```
- Load with the container's `psql`, not a host one: `pg_dump` 17.6+ writes a `\restrict` line that older `psql` versions reject. `-1` makes the load one transaction, so a failure leaves Neon empty instead of half-loaded. Use the direct (non-pooled) URL for migrations and the load.
- If you link the project with `neon init`, it overwrites `DATABASE_URL` in `.env` with Neon's. Put the local one back and keep Neon's under `NEON_POOLED_URL` and `NEON_DIRECT_URL`.
- Check: `DATABASE_URL=... python -m uv run vrag lookup NKE revenue --year 2024` prints the same fact as locally.

**AWS credentials.** Deploy as an IAM user (for example `vrag-deployer`), never with root access keys. If the account only has root keys, use them once to create that user and its key, then delete the root keys (console, Security credentials).

**Lambda concurrency quota.** New accounts often have a quota of 10 concurrent executions, and AWS keeps 10 unreserved, so `reserved_concurrency = 3` fails. Check `aws lambda get-account-settings`; if the limit is 10, set `reserved_concurrency = null` in `terraform.tfvars` (the daily spend caps in code still bound cost) or request a quota increase.

**2. Infrastructure, first pass.** This creates ECR, Cognito, the SSM parameters, the alarms and the budget. There's no Lambda yet, because no image exists.

```sh
cd infra
cp terraform.tfvars.example terraform.tfvars   # set frontend_origin and alert_email
terraform init
terraform apply
```

Check: `terraform output` lists `ecr_repository_url` and `cognito_client_id`. AWS also sends an email asking you to confirm the SNS subscription, so confirm it.

**3. Secrets.** Use the AWS CLI, never the console, and never a file in the repo.

```sh
aws ssm put-parameter --name /vrag/database_url --type SecureString --overwrite --value 'postgresql://...'
aws ssm put-parameter --name /vrag/anthropic_api_key --type SecureString --overwrite --value 'sk-ant-...'
```

Check: `aws ssm get-parameter --name /vrag/database_url --query Parameter.Version` shows version 2 or later.

Also set a **monthly spend limit in the Anthropic console**. The daily cap in code is the first stop and the console limit is the second.

**4. Image.** Use an immutable tag (date plus commit).

```sh
TAG=$(date +%Y-%m-%d)-$(git rev-parse --short HEAD)
REPO=$(terraform -chdir=infra output -raw ecr_repository_url)
aws ecr get-login-password | docker login --username AWS --password-stdin ${REPO%/*}
docker build --platform linux/amd64 -t $REPO:$TAG .
docker push $REPO:$TAG
```

Put `image_tag` in `terraform.tfvars` too, so a later plain `terraform apply` doesn't remove the Lambda.

Check: `aws ecr describe-images --repository-name vrag-api` lists the tag. Scan-on-push results show under `imageScanFindingsSummary`.

**5. Infrastructure, second pass.** This creates the Lambda and its URL.

```sh
terraform -chdir=infra apply -var image_tag=$TAG
```

Check: `curl $(terraform -chdir=infra output -raw api_url)health` returns `{"status":"ok",...}`. Calling `/v1/ask` without a token returns 401.

**6. A user.** Self-signup is off by default.

```sh
aws cognito-idp admin-create-user --user-pool-id $(terraform -chdir=infra output -raw cognito_user_pool_id) --username you@example.com
```

Cognito emails a temporary password, and you set a new one at first sign-in on the web app.

**7. Web app.** In the GitHub repository settings:
- set Pages to deploy from GitHub Actions;
- set these repository variables from `terraform output`: `VRAG_API_URL`, `VRAG_COGNITO_DOMAIN` and `VRAG_COGNITO_CLIENT_ID`.

Then push to `main`, or run the Pages workflow by hand.

Check: sign in on the Pages URL, then ask "What was Nike's revenue in fiscal 2024?". The answer cites a fact you can open.

## Routine deploy

Do steps 4 and 5 with a new tag. Rolling back means applying the previous tag. ECR keeps the last three.

Before deploying a change to prompts, tools, retrieval or the model, run the eval suite and re-record the replay files (see CLAUDE.md). Changing the production model also means re-running calibration, because the 0.95 threshold was chosen for `qwen2.5:3b` (ADR-13).

## Alerts

Every log line has a `request_id`, and every API error message includes it. Search for it in CloudWatch Logs Insights:

```
fields @timestamp, status, endpoint, detail, LatencyMs, CostUSD
| filter request_id = "<id>"
```

### Provider outage (`vrag-api-errors`, `vrag-refusal-rate`)

**Symptom:** many refusals saying "the answer model is unavailable", or errors.

**Check:**
- the Anthropic status page;
- `filter detail like /unavailable/` in Logs Insights.

**Act:**
- Nothing is returned unverified, so users get refusals, not wrong answers.
- If the outage is long, you can point `llm_model` at another Claude model and apply.
- There is no automatic fallback provider yet (design 12).

### Parser failure on a new document format

**Symptom:** `vrag ingest` or `vrag ingest-text` reports `FAILED` for a filing, or a company's passages are missing.

**Check:** run `vrag ingest-text TICKER --dry-run` to see the section counts, and `document_texts.status` and `error` for the document.

**Act:**
- Fix the parser in a branch, then add the filing as a fixture test.
- Bump `TEXT_PARSER_VERSION` and re-ingest. Ingestion is never in the request path, so the live API keeps serving the old passages.

### Spend spike (`vrag-model-spend`, budget email)

**Symptom:** today's model spend is near the daily cap, or the AWS budget email arrives.

**Check:**
- Run `select user_id, count(*), sum(cost_usd) from requests where created_at > now() - interval '1 day' group by 1 order by 3 desc` on Neon.
- `vrag-lambda-throttles` shows hits on the concurrency cap.

**Act:**
- The daily cap already stops spending: requests get 429 until midnight UTC.
- For one abusive user, run `aws cognito-idp admin-disable-user`.
- To stop everything, set `reserved_concurrency = 0` and apply.

### Bad deploy (`vrag-lambda-errors`, `vrag-api-errors` right after a deploy)

**Act:** apply the previous image tag (`terraform apply -var image_tag=<previous>`), then investigate locally with the same image:

```sh
docker run --rm -p 8080:8080 --read-only --tmpfs /tmp -e API_AUTH_MODE=dev \
  -e DATABASE_URL=postgresql://vrag:vrag@host.docker.internal:5433/vrag $REPO:$TAG
```

A real incident gets a short write-up in `docs/postmortems/`.

## Prompt-injection flags

The ingestion scan flags passages the classifier scores at 0.9 or higher. Flagged passages are hidden from search, but they stay in `chunks`.

- To review them: `select chunk_id, injection_score, left(text, 200) from chunks where injection_flagged`.
- A false positive can be unflagged by hand: `update chunks set injection_flagged = false where chunk_id = ...`. Record why in the commit or issue.
- After changing the model or the threshold, run `vrag scan-injection --rescan`. A rescan sets every flag again from the score, so it re-flags reviewed passages. Re-apply the reviewed list below (or re-review).

**Reviewed and unflagged (2026-12-06, all false positives).** Chunk IDs match the local database and a `pg_dump` copy of it.

| Chunks | Why it scored high |
|---|---|
| 510 | Apple FY2026 risk factor: AI "defying directions or resisting instructions" (describes injection) |
| 9225, 9651, 10062, 20364, 20770, 21184, 21630 | Nike stock-graph legal boilerplate: "regardless of any general incorporation language" |
| 23046, 23062, 23064, 23066 | Walmart FY2018: lawsuit list and dividend tables |
| 11676, 16371 | PepsiCo revenue-by-country table; Coca-Cola brand list |

```sql
update chunks set injection_flagged = false
where chunk_id in (510, 9225, 9651, 10062, 20364, 20770, 21184, 21630, 23046, 23062, 23064, 23066, 11676, 16371);
```
