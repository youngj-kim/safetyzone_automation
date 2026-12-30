from datetime import UTC, datetime, timedelta

import pytest

from scripts.recover_failed_chunk import recovery_file, verify_recovery

NOW = datetime(2026, 12, 30, 10, tzinfo=UTC)
SCOPE = ("11110", "11140")
TIMEOUT = "ApiError: [TIMEOUT][sgg=11110, page=1] ConnectTimeout"


def failed(codes=SCOPE, error=TIMEOUT, *, status="FAILED", minutes=30):
    return {
        "status": status,
        "monitored_sgg_codes": list(codes),
        "error_message": error,
        "finished_at": (NOW - timedelta(minutes=minutes)).isoformat(),
    }


def test_recover_exact_failed_chunk_ignores_unrelated_success():
    runs = [failed(("47760",), status="SUCCESS"), failed()]
    assert verify_recovery(runs, SCOPE, now=NOW) == "TIMEOUT"


@pytest.mark.parametrize(
    "runs",
    [
        [],
        [failed(status="SUCCESS"), failed()],
        [failed(status="RUNNING"), failed()],
        [failed(("11110",), status="SUCCESS"), failed()],
        [failed(("11110", "11140", "11170")), failed()],
        [failed(("11110",)), failed()],
    ],
)
def test_no_replay_if_scope_is_ambiguous_or_already_recovered(runs):
    with pytest.raises(ValueError):
        verify_recovery(runs, SCOPE, now=NOW)


@pytest.mark.parametrize(
    "error",
    [
        "ApiError: [RATE_LIMIT][sgg=11110, page=1] HTTP 429",
        "ApiError: [QUOTA_EXHAUSTED] daily limit",
        "ApiError: [NETWORK_ERROR] too many 429 error responses",
        "ApiError: [AUTH_ERROR] invalid key",
        "ApiError: [MALFORMED_RESPONSE] JSON error",
        "ConnectionTimeout: Neon unavailable",
    ],
)
def test_recovery_does_not_retry_quota_auth_data_or_db_failures(error):
    with pytest.raises(ValueError, match="transient API"):
        verify_recovery([failed(error=error)], SCOPE, now=NOW)


def test_recovery_waits_for_cooldown():
    with pytest.raises(ValueError, match="15 minutes"):
        verify_recovery([failed(minutes=14)], SCOPE, now=NOW)


def test_recovery_waits_for_server_retry_after():
    error = "ApiError: [SERVER_ERROR] HTTP 503; retry-after=3600.0s"
    with pytest.raises(ValueError, match="Retry-After"):
        verify_recovery([failed(error=error, minutes=30)], SCOPE, now=NOW)
    assert verify_recovery([failed(error=error, minutes=60)], SCOPE, now=NOW) == "SERVER_ERROR"


def test_only_six_named_chunks_are_allowed():
    assert recovery_file("06").name == "nationwide_chunk_06.txt"
    with pytest.raises(ValueError):
        recovery_file("../other")


def test_recovery_entry_point_checks_database_history_and_configured_scope(monkeypatch, capsys):
    from types import SimpleNamespace

    from scripts import recover_failed_chunk

    expected = tuple(
        sorted(
            line.strip()
            for line in recovery_file("06").read_text().splitlines()
            if line.strip() and not line.startswith("#")
        )
    )
    settings = SimpleNamespace(sgg_codes=expected, database_url="postgresql://fake")
    monkeypatch.setattr(recover_failed_chunk.Settings, "from_env", lambda **kwargs: settings)
    monkeypatch.setattr("sys.argv", ["recover_failed_chunk", "--chunk", "06"])
    calls = []

    class FakeRepo:
        def __init__(self, database_url):
            assert database_url == "postgresql://fake"

        def dashboard_overview(self, *, recent_run_limit):
            calls.append(recent_run_limit)
            run = failed(expected)
            run["finished_at"] = (datetime.now(UTC) - timedelta(minutes=20)).isoformat()
            return {"recent_runs": [run]}

    monkeypatch.setattr(recover_failed_chunk, "Repository", FakeRepo)
    recover_failed_chunk.main()
    assert calls == [100]
    assert "chunk 06, 19 codes, TIMEOUT" in capsys.readouterr().out

    # A stale/misconfigured list is rejected before any DB read or API call.
    settings.sgg_codes = ("11110",)
    with pytest.raises(ValueError, match="scope differs"):
        recover_failed_chunk.main()
    assert calls == [100]
