"""Choose the approved backend without ever falling back to another database."""

import os
from pathlib import Path

from scripts.neon_preflight import validate_staging_url


def select_database(provider, legacy_url, neon_url):
    if provider == "supabase":
        if not legacy_url:
            raise ValueError("Legacy operational database secret is not configured.")
        return {"DATABASE_URL": legacy_url}
    if provider == "neon":
        validate_staging_url(neon_url)
        return {
            "DATABASE_URL": neon_url,
            "MAX_DATABASE_MIB": "750",
            "SNAPSHOT_RETENTION_DAYS": "0",
            "SGG_CODES_FILE_DEFAULT": "config/sgg_codes_nationwide.txt",
        }
    raise ValueError("Invalid operational database provider.")


def main():
    provider = os.environ["MONITOR_DB_PROVIDER"]
    config = select_database(
        provider,
        os.getenv("LEGACY_DATABASE_URL", ""),
        os.getenv("NEON_PRODUCTION_DATABASE_URL", ""),
    )
    if any("\n" in value or "\r" in value for value in config.values()):
        raise ValueError("Invalid environment variable value.")
    with Path(os.environ["GITHUB_ENV"]).open("a", encoding="utf-8") as stream:
        for key, value in config.items():
            stream.write(f"{key}={value}\n")
    print(f"Operational database provider: {provider}")


if __name__ == "__main__":
    main()
