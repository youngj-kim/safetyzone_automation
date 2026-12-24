"""Validate an isolated Neon staging database, without touching production secrets or Pages."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import psycopg
from psycopg.conninfo import conninfo_to_dict

from safety_zone_monitor.db import Repository

STAGING_ENV = "NEON_STAGING_DATABASE_URL"
STOP_MIB = 750


def validate_staging_url(url: str) -> None:
    """Require an explicit TLS Neon direct endpoint, never the production DATABASE_URL."""
    if not url or not url.startswith(("postgresql://", "postgres://")):
        raise ValueError("Set an explicit Neon staging PostgreSQL URL.")
    try:
        config = conninfo_to_dict(url)
    except psycopg.Error:
        raise ValueError("Invalid staging PostgreSQL URL.") from None
    host = config.get("host", "")
    if (
        not host.endswith(".neon.tech")
        or not host.startswith("ep-")
        or "," in host
        or "-pooler" in host.split(".")[0]
        or config.get("hostaddr")
    ):
        raise ValueError("Staging must use a direct Neon endpoint.")
    if config.get("sslmode") not in {"require", "verify-ca", "verify-full"}:
        raise ValueError("Staging must require TLS.")
    if not config.get("dbname") or not config.get("user"):
        raise ValueError("Staging must identify the database and user.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--initialize", action="store_true", help="Install PostGIS and ops schemas")
    parser.add_argument("--report", type=Path, help="Write nonsecret verification JSON locally")
    args = parser.parse_args()
    url = os.getenv(STAGING_ENV, "")
    validate_staging_url(url)
    production = os.getenv("DATABASE_URL", "")
    if production and production == url:
        raise SystemExit("Staging and production must remain separate.")
    if args.initialize:
        # The separate Neon endpoint is the only permitted write target.
        with psycopg.connect(url, connect_timeout=15) as conn:
            conn.execute("CREATE EXTENSION IF NOT EXISTS postgis")
        Repository(url).migrate(operational_only=True)
    repo = Repository(url)
    audit = repo.audit_operational_contract()
    report = {
        "audit": audit,
        "storage": repo.operational_storage_report(),
        "table_counts": repo.operational_table_counts() if audit["status"] == "PASS" else {},
        "stop_mib": STOP_MIB,
    }
    report["ready"] = (
        audit["status"] == "PASS"
        and report["storage"]["database_bytes"] < STOP_MIB * 1024 * 1024
    )
    result = json.dumps(report, ensure_ascii=False, indent=2)
    print(result)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(result + "\n", encoding="utf-8")
    if not report["ready"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
