from pathlib import Path


def test_daily_workflow_uses_dispatch_and_quality_gate() -> None:
    workflow = Path(".github/workflows/daily-monitor.yml").read_text(encoding="utf-8")

    assert "workflow_dispatch:" in workflow
    assert "schedule:" in workflow
    assert 'cron: "0 0 * * *"' in workflow
    assert 'cron: "20 0 * * *"' in workflow
    assert 'cron: "40 0 * * *"' in workflow
    assert 'cron: "0 1 * * *"' in workflow
    assert 'cron: "20 1 * * *"' in workflow
    assert 'cron: "40 1 * * *"' in workflow
    assert "runs-on: ubuntu-latest" in workflow
    assert "runs-on: [self-hosted, windows, x64]" not in workflow
    assert "shell: cmd" not in workflow
    assert "contents: write" in workflow
    assert "SAFETYZONE_DB_MODE: cloud" in workflow
    assert "actions/setup-python@v5" in workflow
    assert 'python-version: "3.11"' in workflow
    assert "prepare_db:" in workflow
    assert "inputs.prepare_db == 'true'" in workflow
    assert "python -m safety_zone_monitor init-ops-db" in workflow
    assert "python -m safety_zone_monitor audit-ops-db" in workflow
    assert "python -m safety_zone_monitor audit-db" not in workflow
    assert (
        "python -m safety_zone_monitor run $baseline_arg --summary-json run_summary.json"
        in workflow
    )
    assert "python -m safety_zone_monitor quality-report" in workflow
    assert "steps.detected_changes.outputs.full_dashboard_export == 'true'" in workflow
    assert "Check detected changes" in workflow
    assert "run_summary.json" in workflow
    assert "baseline_load:" in workflow
    assert 'baseline_arg="--baseline"' in workflow
    assert "full_dashboard_export=true" in workflow
    assert "python -m safety_zone_monitor export-dashboard" in workflow
    assert "Update dashboard data after safety-zone changes" in workflow
    assert "Export monitoring history" in workflow
    assert "export-dashboard --output /tmp/monitor-history --overview-only" in workflow
    assert "dashboard/data/overview.json" in workflow
    assert "Update dashboard monitoring history" in workflow
    assert "git add dashboard/data" in workflow
    assert "Prune cloud snapshot payloads" in workflow
    assert "SNAPSHOT_RETENTION_DAYS:" in workflow
    assert 'prune-snapshots --run-id "$run_id"' in workflow
    assert 'prune-snapshots --retention-days "$SNAPSHOT_RETENTION_DAYS"' in workflow
    assert "sgg_codes_file:" in workflow
    assert "Resolve SGG codes file" in workflow
    assert "SGG_CODES_FILE_DEFAULT:" in workflow
    assert "config/sgg_chunks/nationwide_chunk_01.txt" in workflow
    assert "config/sgg_chunks/nationwide_chunk_06.txt" in workflow
    assert 'echo "SGG_CODES_FILE=$selected_file" >> "$GITHUB_ENV"' in workflow


def test_monitor_has_single_api_retry_owner_and_manual_recovery_gate() -> None:
    workflow = Path(".github/workflows/daily-monitor.yml").read_text(encoding="utf-8")
    collect = workflow.split("- name: Run daily monitor", 1)[1].split(
        "- name: Verify safety-zone data quality", 1
    )[0]
    assert "uses: nick-fields/retry" not in collect
    assert "max_attempts:" not in collect
    # Only DB audit retains its separate retry, not whole collection.
    assert workflow.count("uses: nick-fields/retry@v3") == 1
    assert "recovery_chunk:" in workflow
    assert "recovery_publish:" in workflow
    assert (
        workflow.index("- name: Verify operational database")
        < workflow.index("- name: Verify failed chunk is recoverable")
        < workflow.index("- name: Run daily monitor")
    )
    assert 'python -m scripts.recover_failed_chunk --chunk "$RECOVERY_CHUNK"' in workflow
    assert "steps.recovery_gate.outcome != 'failure'" in workflow
    assert "full_dashboard_export=${{ inputs.recovery_publish" in workflow


def test_recovery_workflow_shell_gates_and_scope(tmp_path) -> None:
    import os
    import subprocess
    import textwrap

    workflow = Path(".github/workflows/daily-monitor.yml").read_text(encoding="utf-8")

    def shell_step(name):
        step = workflow.split(f"- name: {name}\n", 1)[1].split("\n      - name:", 1)[0]
        return textwrap.dedent(step.split("        run: |\n", 1)[1])

    validate = shell_step("Validate recovery inputs")
    resolve = shell_step("Resolve SGG codes file")
    env_file = tmp_path / "github-env"
    env = {
        **os.environ,
        "MONITOR_DB_PROVIDER": "neon",
        "RECOVERY_CHUNK": "06",
        "MANUAL_FILE": "",
        "NOTIFICATION_TEST": "false",
        "BASELINE_LOAD": "false",
        "PREPARE_DB": "false",
        "RECOVERY_PUBLISH": "false",
        "EVENT_SCHEDULE": "",
        "GITHUB_ENV": str(env_file),
        "SGG_CODES_FILE_DEFAULT": "config/sgg_codes_nationwide.txt",
    }
    subprocess.run(["bash", "-e", "-c", validate], env=env, check=True)
    subprocess.run(["bash", "-e", "-c", resolve], env=env, check=True)
    assert env_file.read_text().splitlines() == [
        "SGG_CODES=",
        "SGG_CODES_FILE=config/sgg_chunks/nationwide_chunk_06.txt",
    ]

    for override in [
        {"RECOVERY_CHUNK": "bad"},
        {"MANUAL_FILE": "config/sgg_codes_nationwide.txt"},
        {"NOTIFICATION_TEST": "true"},
        {"BASELINE_LOAD": "true"},
        {"PREPARE_DB": "true"},
        {"MONITOR_DB_PROVIDER": "supabase"},
        {"RECOVERY_CHUNK": "none", "RECOVERY_PUBLISH": "true"},
    ]:
        rejected = subprocess.run(
            ["bash", "-e", "-c", validate],
            env={**env, **override},
            capture_output=True,
            check=False,
        )
        assert rejected.returncode != 0

    env_file.unlink()
    subprocess.run(
        ["bash", "-e", "-c", resolve],
        env={**env, "RECOVERY_CHUNK": "none", "EVENT_SCHEDULE": "20 1 * * *"},
        check=True,
    )
    assert env_file.read_text().splitlines()[-1] == (
        "SGG_CODES_FILE=config/sgg_chunks/nationwide_chunk_05.txt"
    )
