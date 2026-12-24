"""Keep published map counts and dates truthful during history-only refreshes."""

import argparse
import json
import os
from datetime import UTC, datetime
from pathlib import Path


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def latest_success(data):
    return next((
        run.get("finished_at") or run.get("started_at")
        for run in data.get("recent_runs", [])
        if run.get("status") == "SUCCESS"
    ), None)


def update_publication(data_dir, fresh_overview=None, *, provider="supabase", now=None):
    target = data_dir / "overview.json"
    old = read_json(target)
    totals = read_json(data_dir / "current_index.json")["totals"]
    fresh = read_json(fresh_overview) if fresh_overview is not None else old
    fresh["current_counts"] = {
        "polygons": totals["zones"],
        "facility_points": totals["points"],
        "sgg_codes": totals["sgg_codes"],
    }
    if fresh_overview is None:
        fresh["map_data_as_of"] = latest_success(fresh)
        fresh["map_published_at"] = (now or datetime.now(UTC)).isoformat()
        fresh["map_provider"] = provider
    else:
        fresh["map_data_as_of"] = old.get("map_data_as_of", latest_success(old))
        fresh["map_published_at"] = old.get("map_published_at")
        fresh["map_provider"] = old.get("map_provider", "legacy")
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(fresh, ensure_ascii=False) + "\n", encoding="utf-8")
    temp.replace(target)
    return fresh


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--full", action="store_true")
    group.add_argument("--fresh-overview", type=Path)
    parser.add_argument("--data-dir", type=Path, default=Path("dashboard/data"))
    args = parser.parse_args()
    update_publication(
        args.data_dir, args.fresh_overview,
        provider=os.getenv("MONITOR_DB_PROVIDER", "supabase"),
    )


if __name__ == "__main__":
    main()
