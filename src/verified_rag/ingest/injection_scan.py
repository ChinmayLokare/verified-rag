"""Score passages with the injection classifier and flag the risky ones (M6, docs/adr/0014).

Runs after text ingestion, and on its own (``vrag scan-injection``) for chunks ingested before
M6. Flagged chunks drop out of ``v_chunks`` (migration 0005), so nothing downstream sees them.
"""

from collections.abc import Callable
from dataclasses import dataclass, field

import psycopg

from verified_rag.text.injection import InjectionScorer


@dataclass
class ScanReport:
    scanned: int = 0
    flagged: list[int] = field(default_factory=list[int])  # chunk IDs


def scan_chunks(
    conn: psycopg.Connection,
    scorer: InjectionScorer,
    *,
    model_name: str,
    threshold: float,
    rescan: bool = False,
    batch_size: int = 64,
    limit: int | None = None,
    progress: Callable[[ScanReport], None] | None = None,
) -> ScanReport:
    report = ScanReport()
    after = 0
    while limit is None or report.scanned < limit:
        size = batch_size if limit is None else min(batch_size, limit - report.scanned)
        rows = conn.execute(
            "SELECT chunk_id, text FROM chunks"
            " WHERE chunk_id > %s AND (%s OR injection_score IS NULL)"
            " ORDER BY chunk_id LIMIT %s",
            (after, rescan, size),
        ).fetchall()
        if not rows:
            break
        scores = scorer.scores([str(r[1]) for r in rows])
        updates = [
            (score, score >= threshold, model_name, int(r[0]))
            for r, score in zip(rows, scores, strict=True)
        ]
        with conn.transaction(), conn.cursor() as cur:
            cur.executemany(
                "UPDATE chunks SET injection_score = %s, injection_flagged = %s,"
                " injection_model = %s WHERE chunk_id = %s",
                updates,
            )
        report.scanned += len(rows)
        report.flagged += [u[3] for u in updates if u[1]]
        after = int(rows[-1][0])
        if progress is not None:
            progress(report)
    return report
