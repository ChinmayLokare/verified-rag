"""A small client for the VerifiedRAG HTTP API, used by the MCP server (design.md 8.7).

The MCP server never touches the database or the model directly: it calls the API, so auth,
rate limits, spend caps and the verifier apply to every client agent.

Tokens: ``VRAG_API_TOKEN`` if set, otherwise the tokens ``vrag login`` saved in
``~/.vrag/tokens.json``, refreshed through Cognito when they expire. Against a local API in dev
auth mode no token is needed.
"""

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

TOKEN_FILE = Path.home() / ".vrag" / "tokens.json"
_COGNITO_TARGET = "AWSCognitoIdentityProviderService.InitiateAuth"


class ApiError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"{status}: {detail}")
        self.status = status
        self.detail = detail


@dataclass
class Tokens:
    access_token: str
    refresh_token: str | None
    expires_at: float


def cognito_auth(
    region: str, client_id: str, flow: str, params: dict[str, str], http: httpx.Client | None = None
) -> Tokens:
    """Cognito InitiateAuth (USER_PASSWORD_AUTH or REFRESH_TOKEN_AUTH); public, no AWS keys."""
    client = http or httpx.Client(timeout=15)
    r = client.post(
        f"https://cognito-idp.{region}.amazonaws.com/",
        headers={"X-Amz-Target": _COGNITO_TARGET, "Content-Type": "application/x-amz-json-1.1"},
        json={"AuthFlow": flow, "ClientId": client_id, "AuthParameters": params},
    )
    if r.status_code != 200:
        raise ApiError(r.status_code, str(r.json().get("message", "login failed")))
    result = r.json().get("AuthenticationResult")
    if not result:
        raise ApiError(400, "Cognito asked for another step (e.g. a new password); use the web app")
    return Tokens(
        access_token=result["AccessToken"],
        refresh_token=result.get("RefreshToken", params.get("REFRESH_TOKEN")),
        expires_at=time.time() + int(result.get("ExpiresIn", 3600)),
    )


def save_tokens(tokens: Tokens, path: Path = TOKEN_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(tokens.__dict__), encoding="utf-8")
    if os.name == "posix":
        path.chmod(0o600)


def load_tokens(path: Path = TOKEN_FILE) -> Tokens | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return Tokens(**data)
    except (OSError, ValueError, TypeError):
        return None


class TokenSource:
    """The current access token, refreshed a minute before it expires."""

    def __init__(
        self,
        region: str,
        client_id: str,
        path: Path = TOKEN_FILE,
        env: str = "VRAG_API_TOKEN",
        http: httpx.Client | None = None,
    ) -> None:
        self.region = region
        self.client_id = client_id
        self.path = path
        self.env = env
        self.http = http

    def __call__(self) -> str | None:
        fixed = os.environ.get(self.env)
        if fixed:
            return fixed
        tokens = load_tokens(self.path)
        if tokens is None:
            return None
        if tokens.expires_at - time.time() > 60:
            return tokens.access_token
        if not (tokens.refresh_token and self.region and self.client_id):
            return None
        fresh = cognito_auth(
            self.region,
            self.client_id,
            "REFRESH_TOKEN_AUTH",
            {"REFRESH_TOKEN": tokens.refresh_token},
            self.http,
        )
        save_tokens(fresh, self.path)
        return fresh.access_token


class ApiClient:
    def __init__(
        self,
        base_url: str,
        token: TokenSource | None = None,
        http: httpx.Client | None = None,
        timeout_s: float = 330.0,  # the agent's own timeout plus margin
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.http = http or httpx.Client(timeout=timeout_s)

    def _headers(self) -> dict[str, str]:
        token = self.token() if self.token is not None else None
        return {"Authorization": f"Bearer {token}"} if token else {}

    def _check(self, r: httpx.Response) -> Any:
        if r.status_code >= 400:
            try:
                body = r.json()
                detail = str(body.get("detail", r.text))
                if body.get("candidates"):
                    detail += "; candidates: " + ", ".join(body["candidates"])
            except ValueError:
                detail = r.text[:300]
            raise ApiError(r.status_code, detail)
        return r.json()

    def ask(self, question: str, pack: str = "finance") -> dict[str, Any]:
        r = self.http.post(
            f"{self.base_url}/v1/ask",
            json={"question": question, "pack": pack},
            headers=self._headers(),
        )
        return self._check(r)

    def get_fact(
        self, entity: str, concept: str, year: int, period: str = "FY", pack: str = "finance"
    ) -> list[dict[str, Any]]:
        r = self.http.get(
            f"{self.base_url}/v1/facts",
            params={
                "entity": entity,
                "concept": concept,
                "year": year,
                "period": period,
                "pack": pack,
            },
            headers=self._headers(),
        )
        return self._check(r)

    def search(
        self,
        query: str,
        entity: str | None = None,
        year: int | None = None,
        section: str | None = None,
        pack: str = "finance",
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"q": query, "pack": pack}
        for key, value in (("entity", entity), ("year", year), ("section", section)):
            if value is not None:
                params[key] = value
        r = self.http.get(f"{self.base_url}/v1/search", params=params, headers=self._headers())
        return self._check(r)

    def source(self, ref: str) -> dict[str, Any]:
        r = self.http.get(f"{self.base_url}/v1/sources/{ref}", headers=self._headers())
        return self._check(r)
