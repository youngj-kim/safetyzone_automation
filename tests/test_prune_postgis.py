"""Integration fixture: only a dedicated disposable loopback CI PostGIS database."""

import os
import uuid
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict

from safety_zone_monitor.db import Repository


@pytest.mark.skipif(
    not os.getenv("TEST_SAFETYZONE_PG_URL"), reason="Needs isolated PostGIS test DB"
)
def test_prune_keeps_event_geometry_and_current_representatives():
    url = os.environ["TEST_SAFETYZONE_PG_URL"]
    config = conninfo_to_dict(url)
    assert config["host"] in {"127.0.0.1", "localhost"}
    assert config["dbname"] == "safetyzone_test"
    repo = Repository(url)
    with psycopg.connect(url) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS postgis")
    repo.migrate(operational_only=True)
    ids = [uuid.uuid4() for _ in range(6)]
    timestamps = [
        datetime.now(UTC) - timedelta(days=10 - i) for i in range(len(ids))
    ]
    z, pt = "z" * 64, "p" * 64
    old, new, attr = "o" * 64, "n" * 64, "a" * 64
    polygon = "MULTIPOLYGON(((0 0,10 0,10 10,0 10,0 0)))"
    changed_polygon = "MULTIPOLYGON(((0 0,20 0,20 10,0 10,0 0)))"
    with psycopg.connect(url) as conn:
        for i, run_id in enumerate(ids):
            status = "FAILED" if i == 5 else "SUCCESS"
            conn.execute(
                "INSERT INTO ops.pipeline_run "
                "(pipeline_run_id,started_at,finished_at,status,monitored_sgg_codes) "
                "VALUES (%s,%s,%s,%s,ARRAY['11110'])",
                (run_id, timestamps[i], timestamps[i], status),
            )
            conn.execute(
                "INSERT INTO raw.police_zone_api_run "
                "(run_id,status,source_endpoint,monitored_sgg_codes) "
                "VALUES (%s,%s,'fixture',ARRAY['11110'])",
                (run_id, status),
            )
            conn.execute(
                "INSERT INTO raw.police_zone_item_snapshot "
                "(run_id,item_ordinal,raw_json,payload_hash) VALUES (%s,1,'{}',%s)",
                (run_id, attr),
            )
            # 0,1 old; 2 change event; 3 repeated unchanged; 4 deletion has no snapshot.
            if i != 4:
                geom_hash = old if i < 2 else new
                wkt = polygon if i < 2 else changed_polygon
                conn.execute(
                    "INSERT INTO analysis.zone_snapshot "
                    "(run_id,zone_id,attr_hash,geom_hash,data_hash,attrs,geometry_qc,"
                    "geom,zone_group_id,created_at) "
                    "VALUES (%s,%s,%s,%s,%s,'{}','{}',ST_GeomFromText(%s,5179),'group',%s)",
                    (run_id,z,attr,geom_hash,attr,wkt,timestamps[i]),
                )
                conn.execute(
                    "INSERT INTO analysis.zone_facility_point_snapshot "
                    "(run_id,facility_id,point_ordinal,zone_group_id,attr_hash,point_hash,"
                    "data_hash,sgg_code,geom,attrs,created_at) "
                    "VALUES (%s,%s,1,'group',%s,%s,%s,'11110',"
                    "ST_SetSRID(ST_Point(1,2),5179),'{}',%s)",
                    (run_id,pt,attr,attr,attr,timestamps[i]),
                )
        # A never-changed current geometry/point needs one snapshot so a future
        # geometry change or deletion can still render its prior geometry.
        z_current, p_current = "c" * 64, "q" * 64
        for i in (0, 1):
            conn.execute(
                "INSERT INTO analysis.zone_snapshot "
                "(run_id,zone_id,attr_hash,geom_hash,data_hash,attrs,geometry_qc,"
                "geom,zone_group_id,created_at) "
                "VALUES (%s,%s,%s,%s,%s,'{}','{}',ST_GeomFromText(%s,5179),'current',%s)",
                (ids[i],z_current,attr,old,attr,polygon,timestamps[i]),
            )
            conn.execute(
                "INSERT INTO analysis.zone_facility_point_snapshot "
                "(run_id,facility_id,point_ordinal,zone_group_id,attr_hash,point_hash,"
                "data_hash,sgg_code,geom,attrs,created_at) "
                "VALUES (%s,%s,1,'current',%s,%s,%s,'11110',"
                "ST_SetSRID(ST_Point(1,2),5179),'{}',%s)",
                (ids[i],p_current,attr,attr,attr,timestamps[i]),
            )
        conn.execute(
            "INSERT INTO analysis.zone_current "
            "(zone_id,attr_hash,geom_hash,data_hash,sgg_code,geom,attrs,geometry_qc,"
            "last_run_id,zone_group_id) "
            "VALUES (%s,%s,%s,%s,'11110',ST_GeomFromText(%s,5179),'{}','{}',%s,'current')",
            (z_current,attr,old,attr,polygon,ids[1]),
        )
        conn.execute(
            "INSERT INTO analysis.zone_facility_point_current "
            "(facility_id,point_ordinal,zone_group_id,attr_hash,point_hash,data_hash,"
            "sgg_code,geom,attrs,last_run_id) "
            "VALUES (%s,1,'current',%s,%s,%s,'11110',ST_SetSRID(ST_Point(1,2),5179),'{}',%s)",
            (p_current,attr,attr,attr,ids[1]),
        )
        conn.execute(
            "INSERT INTO analysis.zone_change_event "
            "(run_id,zone_id,change_type,old_geom_hash,new_geom_hash,detected_at) "
            "VALUES (%s,%s,'GEOMETRY_CHANGED',%s,%s,%s)",
            (ids[2],z,old,new,timestamps[2]),
        )
        conn.execute(
            "INSERT INTO analysis.zone_change_event "
            "(run_id,zone_id,change_type,old_geom_hash,detected_at) "
            "VALUES (%s,%s,'DELETED',%s,%s)",
            (ids[4],z,new,timestamps[4]),
        )
        conn.execute(
            "INSERT INTO analysis.zone_facility_point_change_event "
            "(run_id,facility_id,point_ordinal,zone_group_id,change_type,detected_at) "
            "VALUES (%s,%s,1,'group','DELETED',%s)",
            (ids[4],pt,timestamps[4]),
        )
    dry = repo.prune_snapshot_payloads(retention_days=0, baseline_date=None, dry_run=True)
    assert dry["zone_snapshots"] == 2  # first duplicate old geometry, not needed
    assert dry["facility_point_snapshots"] == 4  # latest pre-deletion and failed preserved
    with psycopg.connect(url) as conn:
        assert conn.execute("SELECT COUNT(*) FROM analysis.zone_snapshot").fetchone()[0] == 7
    real = repo.prune_snapshot_payloads(retention_days=0, baseline_date=None)
    assert real["deleted_zone_snapshots"] == dry["zone_snapshots"]
    assert real["deleted_facility_point_snapshots"] == dry["facility_point_snapshots"]
    with psycopg.connect(url) as conn:
        kept = conn.execute(
            "SELECT run_id FROM analysis.zone_snapshot WHERE zone_id=%s", (z,)
        ).fetchall()
        assert {r[0] for r in kept} == {ids[1],ids[2],ids[3],ids[5]}
        assert conn.execute(
            "SELECT run_id FROM analysis.zone_snapshot WHERE zone_id=%s", (z_current,)
        ).fetchall() == [(ids[1],)]
        assert conn.execute(
            "SELECT run_id FROM analysis.zone_facility_point_snapshot WHERE facility_id=%s",
            (p_current,),
        ).fetchall() == [(ids[1],)]
        assert conn.execute(
            "SELECT COUNT(*) FROM analysis.zone_change_event"
        ).fetchone()[0] == 2
        assert conn.execute(
            "SELECT COUNT(*) FROM ops.pipeline_run"
        ).fetchone()[0] == 6
    assert repo.operational_storage_report()["database_bytes"] > 0
