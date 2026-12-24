from __future__ import annotations

import argparse
import json
import logging
import os
import uuid
from pathlib import Path

from safety_zone_monitor.config import Settings
from safety_zone_monitor.db import (
    DEFAULT_DASHBOARD_BASELINE_DATE,
    DEFAULT_WORK_EXTRACT_CHANGE_TYPES,
    OPERATIONAL_MIGRATION_NAMES,
    Repository,
)
from safety_zone_monitor.diff import ChangeType, PointChangeType
from safety_zone_monitor.notify import Notifier
from safety_zone_monitor.pipeline import run_pipeline
from safety_zone_monitor.sgg_codes import write_sgg_codes


def _comma_values(value: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in value.replace("\n", ",").split(",") if item.strip())


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Safety Zone Change Monitoring System")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser(
        "audit-db", help="Read-only check of the existing mobility_db integration contract"
    )
    subparsers.add_parser(
        "audit-ops-db", help="Read-only check of the cloud operational monitoring contract"
    )
    subparsers.add_parser(
        "init-db", help="Add raw/analysis/ops monitoring objects to the existing mobility_db"
    )
    subparsers.add_parser(
        "init-ops-db", help="Add only cloud operational monitoring objects to the target database"
    )
    copy_ops = subparsers.add_parser(
        "copy-ops-db",
        help="Copy only operational monitoring tables from another PostgreSQL database",
    )
    copy_ops.add_argument(
        "--source-database-url-env",
        default="SOURCE_DATABASE_URL",
        help="Environment variable containing the source database URL",
    )
    copy_ops.add_argument(
        "--replace-target",
        action="store_true",
        help="Truncate target operational tables before copying",
    )
    copy_ops.add_argument(
        "--dry-run",
        action="store_true",
        help="Print source/target row counts without copying data",
    )
    run_command = subparsers.add_parser(
        "run",
        help="Fetch, normalize, compare, store, and notify",
    )
    run_command.add_argument(
        "--baseline",
        action="store_true",
        help="Load data into current/snapshots without creating change events or notifications",
    )
    run_command.add_argument(
        "--summary-json",
        help="Optional path to write a machine-readable run summary JSON",
    )
    subparsers.add_parser(
        "quality-report", help="Read-only quality checks for current safety-zone data"
    )
    storage = subparsers.add_parser(
        "storage-report", help="Report database and operational table sizes"
    )
    storage.add_argument("--max-database-mb", type=int, help="Fail at or above this MiB limit")
    subparsers.add_parser(
        "compact-snapshots",
        help="Run VACUUM FULL on raw/snapshot payload tables after pruning",
    )
    prune = subparsers.add_parser(
        "prune-snapshots",
        help="Remove raw/snapshot payloads that are not needed for online operations",
    )
    prune.add_argument("--run-id", help="Specific successful run ID to prune")
    prune.add_argument(
        "--retention-days",
        type=int,
        default=35,
        help="Prune successful run payloads older than this many days when --run-id is omitted",
    )
    prune.add_argument(
        "--baseline-date",
        default=DEFAULT_DASHBOARD_BASELINE_DATE,
        help=(
            "Treat NEW events detected on or before this KST date as baseline events "
            "that do not require snapshot preservation; use an empty value to disable"
        ),
    )
    prune.add_argument(
        "--dry-run",
        action="store_true",
        help="Print candidate row counts without deleting payload rows",
    )
    dashboard = subparsers.add_parser(
        "export-dashboard",
        help="Export dashboard JSON and GeoJSON files from the monitoring database",
    )
    dashboard.add_argument("--output", default="dashboard/data", help="Dashboard data directory")
    dashboard.add_argument("--event-limit", type=int, default=500, help="Maximum events to export")
    dashboard.add_argument(
        "--baseline-date",
        default=DEFAULT_DASHBOARD_BASELINE_DATE,
        help=(
            "Exclude NEW dashboard events detected on or before this KST date; "
            "use an empty value to disable"
        ),
    )
    dashboard.add_argument(
        "--overview-only",
        action="store_true",
        help="Export only overview.json for lightweight monitoring history updates",
    )
    extract = subparsers.add_parser(
        "export-change-extracts",
        help="Export changed polygon/point GeoJSON files for downstream work",
    )
    extract.add_argument(
        "--output",
        default="exports/change_extracts",
        help="Directory for polygons.geojson, points.geojson, and summary.json",
    )
    extract.add_argument("--limit", type=int, default=10000, help="Maximum features per layer")
    extract.add_argument(
        "--baseline-date",
        default=DEFAULT_DASHBOARD_BASELINE_DATE,
        help=(
            "Exclude NEW events detected on or before this KST date; "
            "use an empty value to disable"
        ),
    )
    extract.add_argument(
        "--change-types",
        default=",".join(DEFAULT_WORK_EXTRACT_CHANGE_TYPES),
        help=(
            "Comma-separated change types to extract. Defaults to NEW, change, and DELETED; "
            "MISSING is excluded by default."
        ),
    )
    subparsers.add_parser(
        "test-notification", help="Send a test Slack/Telegram message without touching DB data"
    )
    link_candidates = subparsers.add_parser(
        "build-link-candidates",
        help="Build protection-zone to standard-link spatial match candidates",
    )
    link_candidates.add_argument("--near-distance-m", type=float, default=5.0)
    link_candidates.add_argument("--max-distance-m", type=float, default=20.0)
    link_candidates.add_argument("--strong-intersection-length-m", type=float, default=10.0)
    link_candidates.add_argument("--strong-intersection-ratio", type=float, default=0.3)
    link_candidates_v2 = subparsers.add_parser(
        "build-link-candidates-v2",
        help="Build stricter second-round protection-zone to standard-link candidates",
    )
    link_candidates_v2.add_argument("--near-distance-m", type=float, default=5.0)
    link_candidates_v2.add_argument("--max-distance-m", type=float, default=20.0)
    link_candidates_v2.add_argument("--strong-intersection-length-m", type=float, default=20.0)
    link_candidates_v2.add_argument("--strong-intersection-ratio", type=float, default=0.2)
    link_candidates_v2.add_argument("--weak-intersection-length-m", type=float, default=10.0)
    link_candidates_v2.add_argument("--weak-intersection-ratio", type=float, default=0.1)
    link_candidates_v2.add_argument("--short-link-length-m", type=float, default=20.0)
    link_candidates_v2.add_argument("--short-link-inside-ratio", type=float, default=0.5)
    link_candidates_v2.add_argument("--near-parallel-length-m", type=float, default=20.0)
    link_candidates_v2.add_argument("--near-parallel-ratio", type=float, default=0.2)
    link_candidates_v2.add_argument("--tiny-adjacency-length-m", type=float, default=10.0)
    link_candidates_v2.add_argument("--tiny-adjacency-ratio", type=float, default=0.1)
    link_candidates_v2.add_argument("--junction-link-length-m", type=float, default=35.0)
    build_codes = subparsers.add_parser(
        "build-sgg-codes", help="Build current SGG list from the official legal-code CSV"
    )
    build_codes.add_argument("--source", required=True, help="Official legal-code CSV path")
    build_codes.add_argument(
        "--output", default="config/sgg_codes_nationwide.txt", help="Output text path"
    )
    return parser


def main() -> None:
    args = _parser().parse_args()
    if args.command == "build-sgg-codes":
        codes = write_sgg_codes(args.source, args.output)
        print(f"Wrote {len(codes)} current SGG codes to {args.output}.")
        return
    settings = Settings.from_env(require_pipeline=args.command == "run")
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s - %(message)s",
    )
    repository = Repository(settings.database_url)
    if args.command == "audit-db":
        print(
            json.dumps(
                repository.audit_host_contract(include_counts=True),
                ensure_ascii=False,
                indent=2,
            )
        )
        return
    if args.command == "audit-ops-db":
        report = repository.audit_operational_contract()
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if report["status"] != "PASS":
            raise SystemExit(1)
        return
    if args.command == "init-db":
        audit = repository.audit_host_contract()
        missing = [name for name, exists in audit["required_objects"].items() if not exists]
        if missing:
            raise RuntimeError("Required mobility objects are missing: " + ", ".join(missing))
        repository.migrate()
        print("Monitoring schemas are ready in the existing mobility_db.")
        return
    if args.command == "init-ops-db":
        repository.migrate(operational_only=True)
        print(
            "Cloud operational monitoring schemas are ready. Applied migrations: "
            + ", ".join(OPERATIONAL_MIGRATION_NAMES)
        )
        return
    if args.command == "copy-ops-db":
        source_database_url = os.getenv(args.source_database_url_env, "").strip()
        if not source_database_url:
            raise RuntimeError(
                f"Missing source database URL environment variable: "
                f"{args.source_database_url_env}"
            )
        repository.migrate(operational_only=True)
        summary = repository.copy_operational_data_from(
            source_database_url,
            replace_target=args.replace_target,
            dry_run=args.dry_run,
        )
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return
    if args.command == "quality-report":
        report = repository.quality_report(settings.sgg_codes)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if report["status"] != "PASS":
            raise SystemExit(1)
        return
    if args.command == "storage-report":
        report = repository.operational_storage_report()
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if args.max_database_mb is not None:
            if args.max_database_mb <= 0:
                raise ValueError("Maximum database size must be positive")
            if report["database_bytes"] >= args.max_database_mb * 1024 * 1024:
                raise SystemExit("Database storage guard reached; stop and review capacity.")
        return
    if args.command == "compact-snapshots":
        print(json.dumps(repository.compact_snapshot_storage(), ensure_ascii=False, indent=2))
        return
    if args.command == "prune-snapshots":
        run_id = uuid.UUID(args.run_id) if args.run_id else None
        baseline_date = args.baseline_date.strip() or None
        summary = repository.prune_snapshot_payloads(
            run_id=run_id,
            retention_days=args.retention_days,
            baseline_date=baseline_date,
            dry_run=args.dry_run,
        )
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return
    if args.command == "export-dashboard":
        output = Path(args.output)
        baseline_date = args.baseline_date.strip() or None
        repository.export_dashboard_data(
            output,
            event_limit=args.event_limit,
            baseline_date=baseline_date,
            overview_only=args.overview_only,
        )
        print(f"Dashboard data exported to {output}.")
        return
    if args.command == "export-change-extracts":
        output = Path(args.output)
        baseline_date = args.baseline_date.strip() or None
        change_types = _comma_values(args.change_types)
        if not change_types:
            raise ValueError("At least one change type is required")
        summary = repository.export_change_extracts(
            output,
            limit=args.limit,
            baseline_date=baseline_date,
            change_types=change_types,
        )
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return
    if args.command == "build-link-candidates":
        if not settings.sgg_codes:
            raise RuntimeError("SGG_CODES or SGG_CODES_FILE is required")
        repository.migrate()
        report = repository.build_link_match_candidates(
            settings.sgg_codes,
            near_distance_m=args.near_distance_m,
            max_distance_m=args.max_distance_m,
            strong_intersection_length_m=args.strong_intersection_length_m,
            strong_intersection_ratio=args.strong_intersection_ratio,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    if args.command == "build-link-candidates-v2":
        if not settings.sgg_codes:
            raise RuntimeError("SGG_CODES or SGG_CODES_FILE is required")
        repository.migrate()
        report = repository.build_link_match_candidates_v2(
            settings.sgg_codes,
            near_distance_m=args.near_distance_m,
            max_distance_m=args.max_distance_m,
            strong_intersection_length_m=args.strong_intersection_length_m,
            strong_intersection_ratio=args.strong_intersection_ratio,
            weak_intersection_length_m=args.weak_intersection_length_m,
            weak_intersection_ratio=args.weak_intersection_ratio,
            short_link_length_m=args.short_link_length_m,
            short_link_inside_ratio=args.short_link_inside_ratio,
            near_parallel_length_m=args.near_parallel_length_m,
            near_parallel_ratio=args.near_parallel_ratio,
            tiny_adjacency_length_m=args.tiny_adjacency_length_m,
            tiny_adjacency_ratio=args.tiny_adjacency_ratio,
            junction_link_length_m=args.junction_link_length_m,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    if args.command == "test-notification":
        notifier = Notifier(
            slack_webhook_url=settings.slack_webhook_url,
            telegram_bot_token=settings.telegram_bot_token,
            telegram_chat_id=settings.telegram_chat_id,
            timeout_seconds=settings.timeout_seconds,
        )
        if not notifier.configured:
            raise RuntimeError("No notification channel is configured")
        sent = notifier.send_text(
            "[보호구역 모니터링 테스트]\n"
            "Telegram/Slack 알림 연결이 정상입니다.\n"
            "이 메시지는 운영 데이터를 변경하지 않는 테스트 발송입니다."
        )
        print("Notification test sent: " + ", ".join(sent))
        return

    summary = run_pipeline(settings, record_events=not args.baseline)
    summary_payload = {
        "run_id": str(summary.run_id),
        "fetched_count": summary.fetched_count,
        "polygon_count": summary.polygon_count,
        "facility_point_count": summary.facility_point_count,
        "polygon_change_count": len(summary.diff.changes),
        "point_change_count": summary.point_change_count,
        "change_count": summary.change_count,
        "has_changes": summary.has_changes,
        "polygon_changes": {
            "new": summary.diff.count(ChangeType.NEW),
            "geometry_changed": summary.diff.count(ChangeType.GEOMETRY_CHANGED),
            "attribute_changed": summary.diff.count(ChangeType.ATTRIBUTE_CHANGED),
            "geometry_attribute_changed": summary.diff.count(ChangeType.GEOMETRY_ATTRIBUTE_CHANGED),
            "unchanged": summary.diff.count(ChangeType.UNCHANGED),
            "deleted": summary.diff.count(ChangeType.DELETED),
        },
        "point_changes": {
            "new": summary.point_diff.count(PointChangeType.NEW),
            "point_changed": summary.point_diff.count(PointChangeType.POINT_CHANGED),
            "attribute_changed": summary.point_diff.count(PointChangeType.ATTRIBUTE_CHANGED),
            "point_attribute_changed": summary.point_diff.count(
                PointChangeType.POINT_ATTRIBUTE_CHANGED
            ),
            "unchanged": summary.point_diff.count(PointChangeType.UNCHANGED),
            "deleted": summary.point_diff.count(PointChangeType.DELETED),
            "missing": summary.point_diff.count(PointChangeType.MISSING),
        },
    }
    if args.summary_json:
        Path(args.summary_json).write_text(
            json.dumps(summary_payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    print(
        "Run complete: "
        f"NEW={summary.diff.count(ChangeType.NEW)} "
        f"GEOMETRY_CHANGED={summary.diff.count(ChangeType.GEOMETRY_CHANGED)} "
        f"ATTRIBUTE_CHANGED={summary.diff.count(ChangeType.ATTRIBUTE_CHANGED)} "
        f"GEOMETRY_ATTRIBUTE_CHANGED="
        f"{summary.diff.count(ChangeType.GEOMETRY_ATTRIBUTE_CHANGED)} "
        f"UNCHANGED={summary.diff.count(ChangeType.UNCHANGED)} "
        f"DELETED={summary.diff.count(ChangeType.DELETED)} | "
        f"POINT_NEW={summary.point_diff.count(PointChangeType.NEW)} "
        f"POINT_CHANGED={summary.point_diff.count(PointChangeType.POINT_CHANGED)} "
        f"POINT_ATTRIBUTE_CHANGED={summary.point_diff.count(PointChangeType.ATTRIBUTE_CHANGED)} "
        f"POINT_BOTH_CHANGED="
        f"{summary.point_diff.count(PointChangeType.POINT_ATTRIBUTE_CHANGED)} "
        f"POINT_UNCHANGED={summary.point_diff.count(PointChangeType.UNCHANGED)} "
        f"POINT_DELETED={summary.point_diff.count(PointChangeType.DELETED)} "
        f"POINT_MISSING={summary.point_diff.count(PointChangeType.MISSING)}"
    )
