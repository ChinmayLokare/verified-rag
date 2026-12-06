"""Request log, rate limits and spend caps for the API (M6, docs/adr/0014). No frameworks.

``start_request`` checks the limits and records the request in one transaction, under an
advisory lock, so two concurrent requests can't both slip under a cap. An ``ask`` reserves its
worst-case cost; ``finish_request`` replaces the reservation with the real cost.
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import LiteralString
from uuid import UUID, uuid4

import psycopg

# pg_advisory_xact_lock key for the limit check; any constant unique to this app.
_LOCK_KEY = 0x76726167  # "vrag"

# Spend today (UTC). A running request counts its reservation until it finishes or 15 minutes
# have passed (a Lambda that was killed never finishes; it must not block the rest of the day).
_USAGE_SQL: LiteralString = (
    "SELECT count(*) FILTER (WHERE user_id = %(user)s AND endpoint = 'ask'),"
    " COALESCE(SUM(spend) FILTER (WHERE user_id = %(user)s), 0),"
    " COALESCE(SUM(spend), 0)"
    " FROM (SELECT user_id, endpoint,"
    "   CASE WHEN finished_at IS NULL AND created_at > now() - interval '15 minutes'"
    "     THEN reserved_usd ELSE COALESCE(cost_usd, 0) END AS spend"
    "   FROM requests"
    "   WHERE created_at >= (date_trunc('day', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC')"
    " ) AS today"
)


@dataclass(frozen=True)
class UsageLimits:
    requests_per_minute: int  # every endpoint, per user
    asks_per_day: int  # per user
    user_daily_usd: Decimal
    global_daily_usd: Decimal  # all users together: the hard daily spend cap


@dataclass(frozen=True)
class Usage:
    asks_today: int
    user_spend_today: Decimal
    global_spend_today: Decimal


class LimitExceeded(Exception):
    def __init__(self, reason: str, retry_after_s: int) -> None:
        super().__init__(reason)
        self.reason = reason
        self.retry_after_s = retry_after_s


def usage_today(conn: psycopg.Connection, user_id: str) -> Usage:
    row = conn.execute(_USAGE_SQL, {"user": user_id}).fetchone()
    if row is None:
        return Usage(0, Decimal(0), Decimal(0))
    return Usage(int(row[0]), Decimal(row[1]), Decimal(row[2]))


def start_request(
    conn: psycopg.Connection,
    *,
    user_id: str,
    endpoint: str,
    question: str,
    pack_id: str | None,
    reserve_usd: Decimal,
    limits: UsageLimits,
    model: str | None = None,
) -> UUID:
    """Check the limits, then record the request. Raises ``LimitExceeded``."""
    if not conn.autocommit:
        raise RuntimeError("start_request() needs an autocommit connection")
    request_id = uuid4()
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK_KEY,))
        recent = conn.execute(
            "SELECT count(*) FROM requests"
            " WHERE user_id = %s AND created_at > now() - interval '1 minute'",
            (user_id,),
        ).fetchone()
        if recent is not None and int(recent[0]) >= limits.requests_per_minute:
            raise LimitExceeded(
                f"rate limit: {limits.requests_per_minute} requests a minute", retry_after_s=60
            )
        if endpoint == "ask":
            usage = usage_today(conn, user_id)
            if usage.asks_today >= limits.asks_per_day:
                raise LimitExceeded(
                    f"daily limit: {limits.asks_per_day} questions a day",
                    _seconds_to_midnight(conn),
                )
            if usage.user_spend_today + reserve_usd > limits.user_daily_usd:
                raise LimitExceeded("your daily spend limit is reached", _seconds_to_midnight(conn))
            if usage.global_spend_today + reserve_usd > limits.global_daily_usd:
                raise LimitExceeded(
                    "the service's daily spend cap is reached; try again tomorrow",
                    _seconds_to_midnight(conn),
                )
        conn.execute(
            "INSERT INTO requests (request_id, user_id, question, status, endpoint, pack_id,"
            " reserved_usd, model) VALUES (%s, %s, %s, 'running', %s, %s, %s, %s)",
            (request_id, user_id, question[:2000], endpoint, pack_id, reserve_usd, model),
        )
    return request_id


def finish_request(
    conn: psycopg.Connection,
    request_id: UUID,
    *,
    status: str,
    cost_usd: float = 0.0,
    latency_ms: int | None = None,
    confidence: float | None = None,
    model_calls: int | None = None,
    detail: str | None = None,
) -> None:
    conn.execute(
        "UPDATE requests SET status = %s, cost_usd = %s, latency_ms = %s, confidence = %s,"
        " model_calls = %s, detail = %s, finished_at = now() WHERE request_id = %s",
        (
            status,
            Decimal(str(cost_usd)),
            latency_ms,
            confidence,
            model_calls,
            None if detail is None else detail[:300],
            request_id,
        ),
    )


def _seconds_to_midnight(conn: psycopg.Connection) -> int:
    row = conn.execute(
        "SELECT extract(epoch FROM (date_trunc('day', now() AT TIME ZONE 'UTC')"
        " + interval '1 day') - now() AT TIME ZONE 'UTC')::int"
    ).fetchone()
    return int(row[0]) if row else 3600
