"""Build the answer model from config. Model IDs and parameters never live in code."""

import os
from typing import Any

from langchain_core.language_models import BaseChatModel

from verified_rag.config import Settings


class ModelConfigError(RuntimeError):
    pass


def build_chat_model(settings: Settings) -> BaseChatModel:
    if settings.llm_provider == "ollama":
        from langchain_ollama import ChatOllama

        kwargs: dict[str, Any] = {
            "model": settings.llm_model,
            "base_url": settings.ollama_base_url,
            "num_ctx": settings.llm_num_ctx,
            "num_predict": settings.llm_max_tokens,
        }
        if settings.llm_temperature is not None:
            kwargs["temperature"] = settings.llm_temperature
        if settings.llm_reasoning is not None:
            kwargs["reasoning"] = settings.llm_reasoning
        return ChatOllama(**kwargs)

    # Anthropic (M6 production default: Claude Haiku 5.5, ADR-14).
    from langchain_anthropic import ChatAnthropic

    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise ModelConfigError("llm_provider=anthropic needs ANTHROPIC_API_KEY in the environment")
    # No sampling parameters: current Claude models reject non-default temperature/top_p/top_k,
    # and API version 2026-10-21 rejects them on every model. llm_temperature is Ollama-only.
    kwargs = {
        "model": settings.llm_model,
        "max_tokens": settings.llm_max_tokens,
        "max_retries": settings.llm_max_retries,
        "default_request_timeout": settings.llm_request_timeout_s,
    }
    if settings.llm_effort is not None:
        kwargs["reasoning_effort"] = settings.llm_effort
    if settings.llm_thinking is not None:
        kwargs["thinking"] = {"type": settings.llm_thinking}
    if settings.llm_prompt_cache:
        # Automatic caching: the system prompt, tool schemas and earlier turns are a stable
        # prefix across the agent loop, so later calls read them from the cache.
        kwargs["model_kwargs"] = {"cache_control": {"type": "ephemeral"}}
    return ChatAnthropic(**kwargs)
