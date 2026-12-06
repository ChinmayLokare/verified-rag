"""Runtime configuration, read from the environment (and a local .env file in development).

Secrets never live in the repo. In AWS they come from SSM Parameter Store into the environment.
Pack-specific settings (for example the SEC User-Agent) are read by the pack itself.
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = Field(
        default="postgresql://vrag:vrag@localhost:5433/vrag",
        description="Postgres connection URL. The default matches docker-compose.yml.",
    )
    packs_dir: Path = Field(default=Path("packs"), description="Folder holding domain packs.")
    raw_dir: Path = Field(
        default=Path("data/raw"), description="Raw document store for local development."
    )
    query_timeout_ms: int = Field(default=3000, ge=100, le=60_000)
    query_max_rows: int = Field(default=500, ge=1, le=10_000)

    # --- answer model (ADR-7: cheapest model that meets the correctness target) ---------------
    llm_provider: Literal["ollama", "anthropic"] = "ollama"
    llm_model: str = "qwen2.5:3b"  # fits a 4 GB GPU fully; see docs/adr/0010
    ollama_base_url: str = "http://127.0.0.1:11434"
    # Sampling parameters are optional: newer Claude models reject some of them. Leave None to
    # use the provider default.
    llm_temperature: float | None = 0.0
    llm_reasoning: bool | None = Field(
        default=False, description="Ollama 'thinking' mode; slower on small GPUs"
    )
    llm_num_ctx: int = Field(default=4096, ge=2048, description="Ollama context window")
    llm_max_tokens: int = Field(default=2048, ge=256)
    # Anthropic only (production, ADR-14). None leaves the provider default. Check the provider's
    # current docs before changing: Haiku 5.5 accepts thinking "disabled" only at effort <= high.
    llm_effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    llm_thinking: Literal["adaptive", "disabled"] | None = None
    llm_prompt_cache: bool = True
    llm_max_retries: int = Field(default=2, ge=0, le=5)
    llm_request_timeout_s: float = Field(default=60.0, gt=0)
    # Prices for the cost cap, USD per million tokens. Zero for local models.
    llm_input_usd_per_mtok: float = 0.0
    llm_output_usd_per_mtok: float = 0.0

    # --- text path (M3, ADR-11): local CPU models through fastembed ---------------------------
    embedding_model: str = "BAAI/bge-small-en-v1.5"  # 384 dimensions, matches the schema
    reranker_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    model_cache_dir: Path = Field(
        default=Path("data/models"), description="Downloaded embedding/reranker weights"
    )
    search_candidates: int = Field(default=20, ge=1, le=200, description="Per retriever")
    search_rerank_pool: int = Field(default=20, ge=1, le=100, description="Fused, then reranked")
    search_top_k: int = Field(default=4, ge=1, le=20, description="Passages shown to the model")
    # Textual claims: a support check by the answer model after the verbatim-quote check.
    verify_text_judge: bool = True

    # --- eval grader (M4): grades answers against reference answers --------------------------
    # None means "same as the answer model". Set EVAL_GRADER_PROVIDER=anthropic and
    # EVAL_GRADER_MODEL for a paid grader; eval runs then need --paid.
    eval_grader_provider: Literal["ollama", "anthropic"] | None = None
    eval_grader_model: str | None = None

    # --- agent limits (design.md 8.2) ----------------------------------------------------------
    agent_max_model_calls: int = Field(default=12, ge=2, le=50)
    agent_timeout_s: float = Field(default=300.0, gt=0)
    agent_max_cost_usd: float = Field(default=0.05, ge=0)
    agent_max_retries: int = Field(default=1, ge=0, le=3)
    # M5: refuse verified answers below these confidences (verify/confidence.py), chosen on a
    # held-out split by evals/harness/calibrate.py (evals/calibration.json, docs/adr/0013).
    # Answers with only numeric claims: calibrated on the 139-question calib set.
    agent_min_confidence: float = Field(default=0.95, ge=0.0, le=1.01)
    # Answers with textual claims: not calibrated yet (too few answered "why" questions), so 0.
    agent_min_confidence_textual: float = Field(default=0.0, ge=0.0, le=1.01)

    # --- API (M6, docs/adr/0014) ---------------------------------------------------------------
    # "cognito" verifies Cognito access tokens; "dev" lets every local request in as one user and
    # refuses to start in AWS Lambda. Secure by default: set API_AUTH_MODE=dev in a local .env.
    api_auth_mode: Literal["cognito", "dev"] = "cognito"
    cognito_region: str = ""
    cognito_user_pool_id: str = ""
    cognito_client_id: str = ""
    api_cors_origins: list[str] = Field(default_factory=list[str])
    api_max_question_chars: int = Field(default=500, ge=20, le=2000)
    # Limits. The global daily cap is the hard stop on model spend (ADR-7: under $10 a month).
    api_requests_per_minute: int = Field(default=10, ge=1)
    api_asks_per_day: int = Field(default=30, ge=1)
    api_user_daily_usd: float = Field(default=0.10, ge=0)
    api_daily_usd: float = Field(default=0.25, ge=0)
    # Lambda: comma-separated ENV_NAME=/ssm/parameter/name pairs read into the environment at
    # startup (SecureString, decrypted). Empty locally.
    ssm_parameters: str = ""
    # Where the MCP server and `vrag login` find the API (VRAG_API_URL wins if set).
    api_url: str = Field(default="http://127.0.0.1:8000", validation_alias="VRAG_API_URL")

    # --- input guard (M6): prompt-injection classifier on questions and passages -------------
    injection_classifier: bool = True
    injection_model: str = "protectai/deberta-v3-base-prompt-injection-v2"  # Apache-2.0, ONNX
    # Hugging Face commit, pinned so the weights can't change under us (supply chain, LLM03).
    injection_model_revision: str | None = "90c9989b1a342275dd0d1a95aad283c04e075671"
    injection_threshold: float = Field(default=0.9, gt=0, le=1)


@lru_cache
def get_settings() -> Settings:
    return Settings()
