import json
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from unittest.mock import Mock

import pytest
import requests

from safety_zone_monitor.api import (
    ApiError,
    SafetyZoneApiClient,
    _retry_after_seconds,
)


def response(status=200, body=None, retry_after=None):
    result = requests.Response()
    result.status_code = status
    result.url = "https://example.invalid/?serviceKey=secret-value"
    result._content = json.dumps(body if body is not None else payload(1, [1])).encode()
    if retry_after is not None:
        result.headers["Retry-After"] = str(retry_after)
    return result


def payload(total, items):
    return {
        "response": {
            "header": {"resultCode": "00"},
            "body": {
                "totalCount": total,
                "numOfRows": 1,
                "items": {"item": [{"id": i, "sggCd": "11110"} for i in items]},
            },
        }
    }


@pytest.fixture
def stub_client(monkeypatch):
    session = requests.Session()
    client = SafetyZoneApiClient(
        base_url="https://example.invalid/api",
        service_key="secret-value",
        delay_seconds=0,
        num_rows=1,
        session=session,
        allow_empty_result=True,
    )
    session.get = Mock()
    sleep = Mock()
    monkeypatch.setattr("safety_zone_monitor.api.time.sleep", sleep)
    return client, session.get, sleep


def test_connect_timeout_has_one_bounded_retry_layer(stub_client):
    client, get, sleep = stub_client
    get.side_effect = requests.ConnectTimeout("URL contains secret-value")
    with pytest.raises(ApiError) as caught:
        client.fetch_all(("11110", "11140"))
    assert caught.value.category == "TIMEOUT"
    assert "ConnectTimeout (connect timeout=10.0s)" in str(caught.value)
    assert "secret-value" not in str(caught.value)
    assert get.call_count == 4
    assert [c.kwargs["params"]["sggCd"] for c in get.call_args_list] == ["11110"] * 4
    assert [c.args[0] for c in sleep.call_args_list] == [3, 6, 12]
    assert client.session.get_adapter("https://example.invalid").max_retries.total == 0
    assert client.session.get_adapter("http://example.invalid").max_retries.total == 0


def test_timeout_then_success_does_not_restart_completed_pages(stub_client):
    client, get, sleep = stub_client
    get.side_effect = [
        response(body=payload(2, [1])),
        requests.ReadTimeout("sensitive URL"),
        response(body=payload(2, [2])),
    ]
    assert client.fetch_district("11110") == [
        {"id": 1, "sggCd": "11110"},
        {"id": 2, "sggCd": "11110"},
    ]
    assert [c.kwargs["params"]["pageNo"] for c in get.call_args_list] == [1, 2, 2]
    sleep.assert_called_once_with(3.0)


def test_later_page_failure_never_returns_partial_district(stub_client):
    client, get, _ = stub_client
    get.side_effect = [response(body=payload(2, [1]))] + [requests.ConnectTimeout()] * 4
    with pytest.raises(ApiError, match=r"\[TIMEOUT\]\[sgg=11110, page=2\]"):
        client.fetch_district("11110")
    assert [c.kwargs["params"]["pageNo"] for c in get.call_args_list] == [1, 2, 2, 2, 2]


def test_http_429_preserves_category_and_honors_retry_after(stub_client):
    client, get, sleep = stub_client
    get.side_effect = [response(429, retry_after=90), response()]
    assert len(client.fetch_district("11110")) == 1
    assert get.call_count == 2
    sleep.assert_called_once_with(90.0)


def test_http_429_stops_instead_of_retrying_before_long_retry_after(stub_client):
    client, get, sleep = stub_client
    get.return_value = response(429, retry_after=600)
    with pytest.raises(ApiError) as caught:
        client.fetch_district("11110")
    assert caught.value.category == "RATE_LIMIT"
    assert caught.value.retry_after_seconds == 600
    assert "HTTP 429" in str(caught.value)
    assert "secret-value" not in str(caught.value)
    get.assert_called_once()
    sleep.assert_not_called()


def test_http_429_bounded_even_when_old_variable_requests_more(stub_client):
    client, get, sleep = stub_client
    assert client.rate_limit_max_retries == 2
    old_config = SafetyZoneApiClient(
        base_url="https://example.invalid",
        service_key="test",
        rate_limit_max_retries=5,
        rate_limit_retry_seconds=0,
    )
    assert old_config.rate_limit_max_retries == 2
    assert old_config.rate_limit_retry_seconds == 60
    get.return_value = response(429)
    with pytest.raises(ApiError, match=r"\[RATE_LIMIT\]"):
        client.fetch_district("11110")
    assert get.call_count == 3
    assert [c.args[0] for c in sleep.call_args_list] == [60, 120]


def test_mixed_errors_share_four_attempt_budget(stub_client):
    client, get, sleep = stub_client
    get.side_effect = [
        requests.ConnectTimeout(),
        response(429),
        response(503),
        response(429),
    ]
    with pytest.raises(ApiError) as caught:
        client.fetch_district("11110")
    assert caught.value.category == "RATE_LIMIT"
    assert get.call_count == 4
    assert [c.args[0] for c in sleep.call_args_list] == [3, 60, 6]


@pytest.mark.parametrize(
    "code,message",
    [
        ("22", "LIMITED NUMBER OF SERVICE REQUESTS EXCEEDS ERROR"),
        ("ERR_22", "일일 호출 한도 초과"),
    ],
)
def test_explicit_daily_quota_never_retried(stub_client, code, message):
    client, get, sleep = stub_client
    get.return_value = response(
        body={"response": {"header": {"resultCode": code, "resultMsg": message}}}
    )
    with pytest.raises(ApiError, match=r"\[QUOTA_EXHAUSTED\]"):
        client.fetch_district("11110")
    get.assert_called_once()
    sleep.assert_not_called()


def test_auth_and_invalid_json_are_not_retried(stub_client):
    client, get, sleep = stub_client
    get.return_value = response(403)
    with pytest.raises(ApiError, match=r"\[AUTH_ERROR\]"):
        client.fetch_district("11110")
    invalid = response()
    invalid._content = b"not-json"
    get.return_value = invalid
    with pytest.raises(ApiError, match=r"\[MALFORMED_RESPONSE\]"):
        client.fetch_district("11110")
    assert get.call_count == 2
    sleep.assert_not_called()


def test_zero_result_is_not_retried_or_interpreted_as_deletion(stub_client):
    client, get, sleep = stub_client
    get.return_value = response(
        body={
            "response": {
                "header": {"resultCode": "ERR_03", "resultMsg": "조회된 데이터가 없습니다."}
            }
        }
    )
    assert client.fetch_district("11110") == []
    assert client.empty_result_sgg_codes == {"11110"}
    get.assert_called_once()
    sleep.assert_not_called()


def test_retry_after_http_date():
    value = format_datetime(datetime.now(UTC) + timedelta(seconds=90), usegmt=True)
    assert 88 <= _retry_after_seconds(value) <= 90
    assert _retry_after_seconds("invalid-date") is None
    assert _retry_after_seconds("-1") is None


def test_redirect_is_not_followed_or_retried(stub_client):
    client, get, sleep = stub_client
    get.return_value = response(302)
    with pytest.raises(ApiError, match="Unexpected redirect"):
        client.fetch_district("11110")
    assert get.call_args.kwargs["allow_redirects"] is False
    get.assert_called_once()
    sleep.assert_not_called()
