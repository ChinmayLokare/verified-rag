"""Who is calling (M6, docs/adr/0014). No web framework imports; the app wraps this.

Production: Amazon Cognito access tokens (RS256 JWTs), checked against the user pool's public
keys, issuer, ``token_use`` and app client ID. Local development: ``dev`` mode accepts every
request as one local user, and refuses to start inside AWS Lambda.
"""

import os
from dataclasses import dataclass
from typing import Any, Protocol

import jwt


@dataclass(frozen=True)
class Principal:
    user_id: str  # Cognito "sub": stable, not an email address


class AuthError(Exception):
    pass


class Authenticator(Protocol):
    def __call__(self, authorization: str | None) -> Principal:
        """The caller for an ``Authorization`` header value. Raises ``AuthError``."""
        ...


class DevAuth:
    """Local development only: everyone is the same local user."""

    def __init__(self) -> None:
        if os.environ.get("AWS_LAMBDA_FUNCTION_NAME"):
            raise RuntimeError("api_auth_mode=dev is not allowed in AWS Lambda")

    def __call__(self, authorization: str | None) -> Principal:
        return Principal(user_id="local-dev")


class CognitoAuth:
    """Verify Cognito access tokens. Keys are fetched once and cached by PyJWKClient."""

    def __init__(self, region: str, user_pool_id: str, client_id: str) -> None:
        if not (region and user_pool_id and client_id):
            raise RuntimeError("cognito auth needs region, user pool ID and app client ID")
        self.issuer = f"https://cognito-idp.{region}.amazonaws.com/{user_pool_id}"
        self.client_id = client_id
        self._jwks = jwt.PyJWKClient(f"{self.issuer}/.well-known/jwks.json", cache_keys=True)

    def __call__(self, authorization: str | None) -> Principal:
        token = bearer_token(authorization)
        try:
            key = self._jwks.get_signing_key_from_jwt(token).key
            claims: dict[str, Any] = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                issuer=self.issuer,
                options={"require": ["exp", "iat", "sub", "token_use"], "verify_aud": False},
                leeway=30,
            )
        except jwt.PyJWTError as exc:
            raise AuthError(f"invalid token ({exc.__class__.__name__})") from exc
        return principal_from_claims(claims, self.client_id)


def bearer_token(authorization: str | None) -> str:
    if not authorization:
        raise AuthError("missing Authorization header")
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise AuthError("Authorization must be 'Bearer <access token>'")
    return token.strip()


def principal_from_claims(claims: dict[str, Any], client_id: str) -> Principal:
    """Cognito access tokens carry ``client_id`` instead of ``aud``; ID tokens are refused."""
    if claims.get("token_use") != "access":
        raise AuthError("an access token is required")
    if claims.get("client_id") != client_id:
        raise AuthError("token was issued to another app client")
    sub = claims.get("sub")
    if not isinstance(sub, str) or not sub:
        raise AuthError("token has no subject")
    return Principal(user_id=sub)
