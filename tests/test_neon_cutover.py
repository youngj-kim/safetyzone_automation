import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from scripts.select_monitor_database import select_database
from scripts.update_dashboard_publication import update_publication

NEON = "postgresql://user:dummy@ep-example.neon.tech/neondb?sslmode=require"
OLD = "postgresql://user:dummy@example.supabase.co/postgres"


def test_backend_selection_never_falls_back():
    assert select_database("supabase", OLD, NEON) == {"DATABASE_URL": OLD}
    assert select_database("neon", OLD, NEON) == {
        "DATABASE_URL": NEON,
        "MAX_DATABASE_MIB": "750",
        "SNAPSHOT_RETENTION_DAYS": "0",
        "SGG_CODES_FILE_DEFAULT": "config/sgg_codes_nationwide.txt",
    }
    for provider, legacy, neon in (
        ("neon", OLD, ""), ("neon", OLD, OLD),
        ("supabase", "", NEON), ("paused", OLD, NEON),
    ):
        with pytest.raises(ValueError):
            select_database(provider, legacy, neon)


def test_history_update_keeps_published_map_counts_and_date(tmp_path):
    def write(name, value):
        (tmp_path / name).write_text(json.dumps(value), encoding="utf-8")

    write("current_index.json", {"totals": {"zones": 10, "points": 12, "sgg_codes": 3}})
    write("overview.json", {
        "current_counts": {"polygons": 10, "facility_points": 12, "sgg_codes": 3},
        "recent_runs": [{"status": "SUCCESS", "finished_at": "2026-12-24T06:12:00+00:00"}],
    })
    generated = datetime(2026, 12, 24, 6, 13, tzinfo=UTC)
    full = update_publication(tmp_path, provider="neon", now=generated)
    assert full["map_provider"] == "neon"
    assert full["map_published_at"] == generated.isoformat()
    write("new-overview.json", {
        "current_counts": {"polygons": 11, "facility_points": 15, "sgg_codes": 4},
        "recent_runs": [{"status": "SUCCESS", "finished_at": "2026-12-25T00:00:00+00:00"}],
    })
    partial = update_publication(tmp_path, tmp_path / "new-overview.json")
    assert partial["current_counts"] == full["current_counts"]
    assert partial["map_data_as_of"] == full["map_data_as_of"]
    assert partial["map_published_at"] == full["map_published_at"]
    assert partial["map_provider"] == "neon"
    assert partial["recent_runs"][0]["finished_at"] == "2026-12-25T00:00:00+00:00"


def test_frozen_archive_matches_manifest():
    archive = Path("dashboard/archive/pre-neon")
    manifest = json.loads((archive / "manifest.json").read_text())
    data_files = {
        path.relative_to(archive).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (archive / "data").rglob("*") if path.is_file()
    }
    assert data_files == manifest["data_files"]
    assert len(data_files) == 63
    assert manifest["kind"] == "public_dashboard_export_not_database_backup"


def test_neon_workflow_requires_explicit_scheduled_activation():
    workflow = Path(".github/workflows/daily-monitor.yml").read_text()
    assert "vars.NEON_SCHEDULE_ENABLED == 'true'" in workflow
    assert "vars.MONITOR_DB_PROVIDER != 'paused'" in workflow
    assert "github.ref == 'refs/heads/main'" in workflow
    assert "NEON_PRODUCTION_DATABASE_URL" in workflow
    assert "NEON_STAGING_DATABASE_URL" not in workflow
    assert (
        "update_dashboard_publication.py --fresh-overview /tmp/monitor-history/overview.json"
        in workflow
    )
