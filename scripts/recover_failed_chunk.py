"""Gate a manual recovery to a recent, still-unrecovered transient API failure."""

from __future__ import annotations

import argparse
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from safety_zone_monitor.config import Settings
from safety_zone_monitor.db import Repository

RECOVERY_COOLDOWN = timedelta(minutes=15)
CHUNKS = tuple(f"{number:02d}" for number in range(1, 7))
RETRYABLE_CATEGORY = re.compile(r"^ApiError: \[(TIMEOUT|NETWORK_ERROR|SERVER_ERROR)\]")
RETRY_AFTER = re.compile(r"retry-after=([0-9]+(?:\.[0-9]+)?)s")
RATE_LIMIT_MARKERS = re.compile(r"\b429\b|rate.limit|quota|일일 호출|호출 한도", re.IGNORECASE)


def recovery_file(chunk: str) -> Path:
    if chunk not in CHUNKS:
        raise ValueError("Recovery chunk must be 01 through 06.")
    return Path(f"config/sgg_chunks/nationwide_chunk_{chunk}.txt")


def verify_recovery(runs: list[dict[str, Any]], codes: tuple[str, ...], *, now: datetime) -> str:
    """The newest overlapping DB run must be the requested failed chunk.

    Refuse stale or ambiguous recovery: no replay after a later overlapping run,
    no partial/whole-country selection, and no quota, auth, QC or DB failures.
    The history is fetched newest-first directly from the operational database,
    not from the potentially stale published website.
    """
    requested = set(codes)
    if not requested:
        raise ValueError("Empty recovery scope.")
    for run in runs:
        monitored = set(run.get("monitored_sgg_codes") or [])
        if not monitored.intersection(requested):
            continue
        if monitored != requested or run.get("status") != "FAILED":
            raise ValueError("Latest overlapping run is not this failed chunk; no replay.")
        error = run.get("error_message") or ""
        category = RETRYABLE_CATEGORY.match(error)
        if not category or RATE_LIMIT_MARKERS.search(error):
            raise ValueError(
                "Recovery requires a transient API failure, not quota or other errors."
            )
        finished = run.get("finished_at")
        if not finished:
            raise ValueError("Failed run has no completion time.")
        finished_at = datetime.fromisoformat(finished)
        retry_after = RETRY_AFTER.search(error)
        if finished_at.tzinfo is None or now - finished_at < RECOVERY_COOLDOWN:
            raise ValueError("Wait at least 15 minutes after the failed run before recovery.")
        if retry_after and (now - finished_at).total_seconds() < float(retry_after.group(1)):
            raise ValueError("The server's Retry-After interval has not yet elapsed.")
        return category.group(1)
    raise ValueError("No recent failed run found for the requested chunk.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chunk", required=True, choices=CHUNKS)
    args = parser.parse_args()
    expected = tuple(
        sorted(
            {
                line.strip()
                for line in recovery_file(args.chunk).read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.lstrip().startswith("#")
            }
        )
    )
    settings = Settings.from_env(require_pipeline=False)
    if not expected or settings.sgg_codes != expected:
        raise ValueError("Recovery scope differs from the configured chunk.")
    recent = Repository(settings.database_url).dashboard_overview(recent_run_limit=100)
    category = verify_recovery(recent["recent_runs"], expected, now=datetime.now(UTC))
    print(f"Recovery approved by gate: chunk {args.chunk}, {len(expected)} codes, {category}")


if __name__ == "__main__":
    main()
