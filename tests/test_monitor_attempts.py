import importlib.util
from datetime import UTC, datetime
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/export_monitor_attempts.py"
spec = importlib.util.spec_from_file_location("export_monitor_attempts", SCRIPT)
assert spec is not None and spec.loader is not None
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
NOW = datetime(2026, 12, 22, tzinfo=UTC)


def run(number, conclusion, *, event="schedule", status="completed"):
    return {
        "id": number, "run_number": number, "event": event, "head_branch": "main",
        "status": status, "conclusion": conclusion, "created_at": NOW.isoformat(),
        "run_started_at": NOW.isoformat(), "updated_at": NOW.isoformat(),
        "html_url": "https://untrusted.invalid/", "error": "db password should not be output",
    }


def test_export_scheduled_failures_without_database():
    def request(path):
        if "/jobs?" not in path:
            return {"workflow_runs": [
                run(12, "success", event="workflow_dispatch"),
                run(9, "success"), run(11, "failure"), run(10, None, status="queued"),
            ]}
        return {"jobs": [{"steps": [
            {"name": "Verify operational database", "conclusion": "failure", "error": "private"},
            {"name": "Run daily monitor", "conclusion": "skipped"},
            {"name": "Export monitoring history", "conclusion": "failure"},
        ]}]}

    report = mod.export_attempts("youngj-kim/safetyzone_automation", request, NOW)
    assert report["available"]
    assert [r["id"] for r in report["runs"]] == [11, 10, 9]
    assert report["runs"][0]["failed_stages"] == ["database_audit", "history_export"]
    assert report["runs"][1]["failed_stages"] is None
    assert report["runs"][0]["url"].endswith("/11")
    assert "private" not in str(report) and "password" not in str(report)
    assert "untrusted.invalid" not in str(report)


def test_lookup_failure_is_unknown_and_job_failure_preserves_result():
    def broken(_path):
        raise OSError("secret")

    report = mod.export_attempts("owner/repo", broken, NOW)
    assert report["available"] is False and report["runs"] == []
    assert "secret" not in str(report)

    def partial(path):
        if "/jobs?" in path:
            raise OSError("private")
        return {"workflow_runs": [run(12, "failure")]}

    report = mod.export_attempts("owner/repo", partial, NOW)
    assert report["available"] is True
    assert report["runs"][0]["conclusion"] == "failure"
    assert report["runs"][0]["failed_stages"] is None


def test_limit_six_and_pending_missing_not_counted():
    def request(path):
        assert "/jobs?" not in path
        return {"workflow_runs": [run(i, None, status="queued") for i in range(1, 12)]}

    report = mod.export_attempts("owner/repo", request, NOW)
    assert [item["id"] for item in report["runs"]] == [11, 10, 9, 8, 7, 6]


def test_pages_workflow_exports_without_db():
    root = SCRIPT.parents[1]
    pages = (root / ".github/workflows/pages.yml").read_text()
    assert "actions: read" in pages
    assert "scripts/export_monitor_attempts.py" in pages
    assert pages.index("Export scheduled monitor status") < pages.index("Upload dashboard artifact")
    assert "DATABASE_URL" not in pages


def test_storage_guard_and_prune_stages_are_visible():
    jobs = [{"steps": [
        {"name": "Guard database storage before collection", "conclusion": "failure"},
        {"name": "Check database storage after pruning", "conclusion": "failure"},
        {"name": "Prune cloud snapshot payloads", "conclusion": "failure"},
    ]}]
    assert mod.failed_stages(jobs) == ["storage_guard", "snapshot_prune"]
