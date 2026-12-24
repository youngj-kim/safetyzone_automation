"""Publish scheduled Actions outcomes independently of the operational database."""
import argparse
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

STAGES = {
    "Select operational database": "database_audit",
    "Verify operational database": "database_audit",
    "Guard database storage before collection": "storage_guard",
    "Check database storage after pruning": "storage_guard",
    "Prune cloud snapshot payloads": "snapshot_prune",
    "Run daily monitor": "collection",
    "Verify safety-zone data quality": "quality",
    "Export dashboard data": "dashboard_export",
    "Export monitoring history": "history_export",
    "Commit dashboard data": "dashboard_commit",
    "Commit monitoring history": "history_commit",
}
BAD_OUTCOMES = {"failure", "timed_out", "cancelled"}


def fetch_json(path):
    base = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    token = os.environ.get("GH_TOKEN")
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    with urlopen(Request(base + path, headers=headers), timeout=15) as response:
        return json.load(response)


def failed_stages(jobs):
    return list(dict.fromkeys(
        STAGES[step["name"]]
        for job in jobs
        for step in job.get("steps", [])
        if step.get("name") in STAGES and step.get("conclusion") in BAD_OUTCOMES
    ))


def export_attempts(repo, request=fetch_json, now=None):
    generated_at = (now or datetime.now(UTC)).isoformat()
    result = {"schema_version": 1, "generated_at": generated_at, "available": False, "runs": []}
    path = (
        f"/repos/{repo}/actions/workflows/daily-monitor.yml/runs"
        "?branch=main&event=schedule&per_page=12"
    )
    try:
        payload = request(path)
        # Avoid notification-only manual dispatches; never infer chunk identity from run order.
        runs = [
            run for run in payload["workflow_runs"]
            if run.get("event") == "schedule" and run.get("head_branch") == "main"
            and isinstance(run.get("id"), int) and isinstance(run.get("run_number"), int)
        ]
        runs.sort(key=lambda run: run["run_number"], reverse=True)
    except (OSError, URLError, ValueError, KeyError, TypeError):
        return result

    result["available"] = True
    for run in runs[:6]:
        item = {
            "id": run["id"], "run_number": run["run_number"],
            "status": run.get("status"), "conclusion": run.get("conclusion"),
            "created_at": run.get("created_at"), "started_at": run.get("run_started_at"),
            "updated_at": run.get("updated_at"),
            "url": f"https://github.com/{repo}/actions/runs/{run['id']}",
            "failed_stages": None,
        }
        if run.get("status") == "completed":
            try:
                jobs = request(f"/repos/{repo}/actions/runs/{run['id']}/jobs?filter=latest")
                item["failed_stages"] = failed_stages(jobs["jobs"])
            except (OSError, URLError, ValueError, KeyError, TypeError):
                # Preserve the workflow outcome even when step details are unavailable.
                pass
        result["runs"].append(item)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    report = export_attempts(os.environ["GITHUB_REPOSITORY"])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Scheduled monitor status: {len(report['runs'])} runs; available={report['available']}")
