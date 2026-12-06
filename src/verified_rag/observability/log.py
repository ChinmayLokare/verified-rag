"""One structured log line per API request (design.md 12, docs/adr/0014).

The line is JSON with a CloudWatch Embedded Metric Format block, so CloudWatch turns it into
metrics without an extra API call or agent. Five metrics, one dimension: inside the free tier's
ten custom metrics. Per-request detail (request ID, user hash, refusal reason) stays in the log.
Locally the same line goes to stderr.
"""

import hashlib
import json
import sys
import time
from typing import Any, TextIO

NAMESPACE = "VerifiedRAG"


def user_hash(user_id: str) -> str:
    """Logs carry a short hash, not the Cognito subject itself."""
    return hashlib.sha256(user_id.encode()).hexdigest()[:12]


def request_record(
    *,
    request_id: str,
    user_id: str,
    endpoint: str,
    status: str,
    latency_ms: int,
    cost_usd: float = 0.0,
    model_calls: int = 0,
    confidence: float | None = None,
    detail: str | None = None,
    service: str = "api",
) -> dict[str, Any]:
    refused = 1 if status == "refused" else 0
    error = 1 if status == "error" else 0
    return {
        "_aws": {
            "Timestamp": int(time.time() * 1000),
            "CloudWatchMetrics": [
                {
                    "Namespace": NAMESPACE,
                    "Dimensions": [["Service"]],
                    "Metrics": [
                        {"Name": "Requests", "Unit": "Count"},
                        {"Name": "Refusals", "Unit": "Count"},
                        {"Name": "Errors", "Unit": "Count"},
                        {"Name": "LatencyMs", "Unit": "Milliseconds"},
                        {"Name": "CostUSD", "Unit": "None"},
                    ],
                }
            ],
        },
        "Service": service,
        "Requests": 1,
        "Refusals": refused,
        "Errors": error,
        "LatencyMs": latency_ms,
        "CostUSD": round(cost_usd, 6),
        "request_id": request_id,
        "user": user_hash(user_id),
        "endpoint": endpoint,
        "status": status,
        "model_calls": model_calls,
        "confidence": confidence,
        "detail": None if detail is None else detail[:300],
    }


def emit(record: dict[str, Any], stream: TextIO | None = None) -> None:
    print(json.dumps(record, default=str), file=stream or sys.stdout, flush=True)
