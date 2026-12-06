"""The MCP server (M6): tools call the HTTP API with the user's token; nothing bypasses it.

The API and Cognito are mocked with httpx transports; no network, no model.
"""

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from verified_rag.mcp.client import ApiClient, Tokens, TokenSource, load_tokens, save_tokens
from verified_rag.mcp.server import build_server


def _api(seen: list[httpx.Request]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/v1/ask":
            return httpx.Response(
                200, json={"status": "answered", "answer_text": "ok", "claims": []}
            )
        if request.url.path == "/v1/facts":
            return httpx.Response(
                422, json={"detail": "company 'Acme' is ambiguous", "candidates": ["A", "B"]}
            )
        if request.url.path.startswith("/v1/sources/"):
            return httpx.Response(200, json={"kind": "fact", "fact": {"ref": "f_1"}})
        return httpx.Response(404, json={"detail": "not found"})

    return httpx.Client(transport=httpx.MockTransport(handler))


class _Token(TokenSource):
    def __init__(self) -> None:
        super().__init__("us-east-1", "client")

    def __call__(self) -> str | None:
        return "tok-123"


def _call(server: Any, name: str, args: dict[str, Any]) -> Any:
    return asyncio.run(server.call_tool(name, args))


def test_tools_are_listed() -> None:
    server = build_server(ApiClient("http://api.test", None, _api([])))
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert names == {"ask", "get_fact", "search_documents", "get_source"}


def test_ask_goes_through_the_api_with_the_token() -> None:
    seen: list[httpx.Request] = []
    server = build_server(ApiClient("http://api.test", _Token(), _api(seen)))
    result = _call(server, "ask", {"question": "What was Example's revenue?"})
    text = json.dumps(result, default=str)
    assert "answered" in text
    [request] = seen
    assert request.url.path == "/v1/ask"
    assert request.headers["Authorization"] == "Bearer tok-123"
    assert json.loads(request.content) == {
        "question": "What was Example's revenue?",
        "pack": "finance",
    }


def test_api_refusals_become_tool_errors_with_candidates() -> None:
    server = build_server(ApiClient("http://api.test", None, _api([])))
    with pytest.raises(Exception, match="ambiguous; candidates: A, B"):
        _call(server, "get_fact", {"company": "Acme", "concept": "revenue", "fiscal_year": 2024})


def test_token_source_env_file_and_refresh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "tokens.json"
    calls: list[dict[str, Any]] = []

    def cognito(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        assert request.headers["X-Amz-Target"].endswith("InitiateAuth")
        return httpx.Response(
            200, json={"AuthenticationResult": {"AccessToken": "fresh", "ExpiresIn": 3600}}
        )

    source = TokenSource(
        "us-east-1", "client", path, http=httpx.Client(transport=httpx.MockTransport(cognito))
    )
    assert source() is None  # not logged in

    save_tokens(Tokens("current", "refresh-1", time.time() + 3600), path)
    assert source() == "current"

    save_tokens(Tokens("old", "refresh-1", time.time() + 10), path)  # about to expire
    assert source() == "fresh"
    assert calls[0]["AuthFlow"] == "REFRESH_TOKEN_AUTH"
    assert calls[0]["AuthParameters"] == {"REFRESH_TOKEN": "refresh-1"}
    saved = load_tokens(path)
    assert saved is not None
    assert saved.refresh_token == "refresh-1"  # Cognito doesn't return a new refresh token

    monkeypatch.setenv("VRAG_API_TOKEN", "from-env")
    assert source() == "from-env"
