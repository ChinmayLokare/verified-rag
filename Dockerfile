# The API image for AWS Lambda (docs/adr/0014). One image; the Lambda Web Adapter runs uvicorn
# behind a Function URL with response streaming. Models are baked in, so the function never
# downloads anything and runs with a read-only filesystem (only /tmp is writable).
#
#   docker build -t vrag-api .
#   docker run --rm -p 8080:8080 --read-only --tmpfs /tmp -e API_AUTH_MODE=dev \
#     -e DATABASE_URL=postgresql://vrag:vrag@host.docker.internal:5433/vrag vrag-api

FROM public.ecr.aws/docker/library/python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# Dependencies first (cached layer), then the project itself.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --extra aws --no-install-project
COPY src ./src
RUN uv sync --locked --no-dev --extra aws --no-editable

# Bake the embedding, reranker and injection models (pinned in config) into /opt/models.
COPY packs ./packs
ENV MODEL_CACHE_DIR=/opt/models
RUN /app/.venv/bin/python -c "\
from verified_rag.config import Settings; \
from verified_rag.text.models import FastEmbedder, FastReranker; \
from verified_rag.text.injection import OnnxInjectionClassifier; \
s = Settings(); \
FastEmbedder(s.embedding_model, s.model_cache_dir).embed_query('warm up'); \
FastReranker(s.reranker_model, s.model_cache_dir).score('q', ['warm up']); \
OnnxInjectionClassifier(s.injection_model, s.model_cache_dir, s.injection_model_revision).scores(['warm up'])"  && chmod -R a+rX /opt/models

FROM public.ecr.aws/docker/library/python:3.12-slim
COPY --from=public.ecr.aws/awsguru/aws-lambda-adapter:1.1.0 /lambda-adapter /opt/extensions/lambda-adapter
RUN useradd --create-home --uid 1000 app
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY --from=build /opt/models /opt/models
COPY packs ./packs
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PACKS_DIR=/app/packs \
    MODEL_CACHE_DIR=/opt/models \
    HF_HUB_OFFLINE=1 \
    HF_HOME=/tmp/hf \
    HOME=/tmp \
    AWS_LWA_PORT=8080 \
    AWS_LWA_READINESS_CHECK_PATH=/health \
    AWS_LWA_INVOKE_MODE=response_stream
USER app
EXPOSE 8080
CMD ["uvicorn", "--factory", "verified_rag.api.app:create_app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log"]
