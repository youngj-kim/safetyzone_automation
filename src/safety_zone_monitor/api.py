from __future__ import annotations

import logging
import math
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import requests
from requests.adapters import HTTPAdapter

logger = logging.getLogger(__name__)

# One retry owner: each page has a shared, bounded budget for all retryable failures.
# Never shorten a server-requested Retry-After just to fit our runner's budget.
MAX_PAGE_ATTEMPTS = 4
MAX_RATE_LIMIT_WAIT_SECONDS = 120.0


def _retry_after_seconds(value: str | None) -> float | None:
    if not value:
        return None
    try:
        seconds = float(value)
        if math.isfinite(seconds) and seconds >= 0:
            return seconds
        return None
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(value)
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=UTC)
            return max(0.0, (retry_at - datetime.now(UTC)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            return None


class ApiError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        category: str = "UNKNOWN",
        sgg_code: str | None = None,
        page_no: int | None = None,
        retry_after_seconds: float | None = None,
    ) -> None:
        self.message = message
        self.category = category
        self.sgg_code = sgg_code
        self.page_no = page_no
        self.retry_after_seconds = retry_after_seconds
        context = []
        if sgg_code:
            context.append(f"sgg={sgg_code}")
        if page_no is not None:
            context.append(f"page={page_no}")
        if retry_after_seconds is not None:
            message = f"{message}; retry-after={retry_after_seconds:.1f}s"
        prefix = f"[{category}]"
        if context:
            prefix += f"[{', '.join(context)}]"
        super().__init__(f"{prefix} {message}")


def _classify_open_api_error(result_code: str, result_message: str) -> str:
    upper = f"{result_code} {result_message}".upper()
    if "ERR_03" in upper or "NO DATA" in upper or "조회된 데이터가 없습니다" in result_message:
        return "EMPTY_RESULT"
    if any(token in upper for token in ("SERVICE_KEY", "AUTH", "KEY", "인증", "SERVICEKEY")):
        return "AUTH_ERROR"
    if (
        result_code in {"22", "ERR_22"}
        or "LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR" in upper
        or "DAILY LIMIT" in upper
        or "일일 호출" in result_message
    ):
        return "QUOTA_EXHAUSTED"
    if any(token in upper for token in ("LIMIT", "LIMITED", "429", "초과", "제한")):
        return "RATE_LIMIT"
    return "OPEN_API_ERROR"


def _classify_request_exception(exc: requests.RequestException) -> str:
    response = getattr(exc, "response", None)
    status_code = getattr(response, "status_code", None)
    if status_code == 429:
        return "RATE_LIMIT"
    if status_code in {401, 403}:
        return "AUTH_ERROR"
    if isinstance(exc, requests.Timeout):
        return "TIMEOUT"
    if isinstance(exc, requests.ConnectionError):
        return "NETWORK_ERROR"
    if status_code and 500 <= status_code <= 599:
        return "SERVER_ERROR"
    if status_code and 400 <= status_code <= 499:
        return "HTTP_CLIENT_ERROR"
    return "NETWORK_ERROR"


def response_body(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    response = payload.get("response")
    if not isinstance(response, Mapping):
        raise ApiError(
            "Open API response does not contain a response object",
            category="MALFORMED_RESPONSE",
        )
    header = response.get("header", {})
    if isinstance(header, Mapping):
        result_code = str(header.get("resultCode", "00"))
        if result_code not in {"00", "0"}:
            result_message = str(header.get("resultMsg", "unknown"))
            raise ApiError(
                f"Open API error {result_code}: {result_message}",
                category=_classify_open_api_error(result_code, result_message),
            )
    body = response.get("body")
    if not isinstance(body, Mapping):
        raise ApiError(
            "Open API response does not contain a body object",
            category="MALFORMED_RESPONSE",
        )
    return body


def extract_items(body: Mapping[str, Any]) -> list[dict[str, Any]]:
    items_container = body.get("items", {})
    if not isinstance(items_container, Mapping):
        return []
    items = items_container.get("item", [])
    if isinstance(items, Mapping):
        return [dict(items)]
    if isinstance(items, list):
        return [dict(item) for item in items if isinstance(item, Mapping)]
    return []


class SafetyZoneApiClient:
    def __init__(
        self,
        *,
        base_url: str,
        service_key: str,
        num_rows: int = 200,
        connect_timeout_seconds: float = 10.0,
        read_timeout_seconds: float = 60.0,
        timeout_seconds: float | None = None,
        delay_seconds: float = 0.5,
        rate_limit_max_retries: int = 2,
        rate_limit_retry_seconds: float = 60.0,
        transient_max_retries: int = 3,
        allow_empty_result: bool = False,
        session: requests.Session | None = None,
    ) -> None:
        self.base_url = base_url
        self.service_key = service_key
        self.num_rows = num_rows

        # Keep legacy timeout_seconds behavior.
        if timeout_seconds is not None:
            self.connect_timeout_seconds = min(10.0, timeout_seconds)
            self.read_timeout_seconds = max(timeout_seconds, 60.0)
        else:
            self.connect_timeout_seconds = connect_timeout_seconds
            self.read_timeout_seconds = read_timeout_seconds

        self.delay_seconds = delay_seconds
        self.rate_limit_max_retries = max(0, min(rate_limit_max_retries, 2))
        if not math.isfinite(rate_limit_retry_seconds) or rate_limit_retry_seconds < 0:
            raise ValueError("Invalid rate-limit retry delay")
        self.rate_limit_retry_seconds = max(60.0, rate_limit_retry_seconds)
        self.transient_max_retries = max(0, min(transient_max_retries, MAX_PAGE_ATTEMPTS - 1))
        self.allow_empty_result = allow_empty_result
        self.empty_result_sgg_codes: set[str] = set()

        self.session = session or requests.Session()
        # Disable urllib3 retries explicitly, including 429/5xx status retries.
        # Application-level handling sees the actual HTTP response and Retry-After.
        self.session.mount("https://", HTTPAdapter(max_retries=0))
        self.session.mount("http://", HTTPAdapter(max_retries=0))
        self.session.headers.update({"User-Agent": "safety-zone-monitor/0.1"})

    def _request_page(self, params: dict[str, object]) -> requests.Response:
        return self.session.get(
            self.base_url,
            params=params,
            timeout=(self.connect_timeout_seconds, self.read_timeout_seconds),
            allow_redirects=False,
        )

    def _fetch_page_once(self, sgg_code: str, page_no: int) -> Mapping[str, Any]:
        params = {
            "serviceKey": self.service_key,
            "numOfRows": self.num_rows,
            "pageNo": page_no,
            "sggCd": sgg_code,
        }
        try:
            response = self._request_page(params)
            response.raise_for_status()
        except requests.RequestException as exc:
            response = getattr(exc, "response", None)
            status = getattr(response, "status_code", None)
            headers = getattr(response, "headers", {}) or {}
            detail = f"HTTP {status}" if status is not None else type(exc).__name__
            if isinstance(exc, requests.ConnectTimeout):
                detail += f" (connect timeout={self.connect_timeout_seconds}s)"
            elif isinstance(exc, requests.ReadTimeout):
                detail += f" (read timeout={self.read_timeout_seconds}s)"
            # Requests exceptions may contain the service key in the request URL.
            raise ApiError(
                f"Failed to fetch {sgg_code} page {page_no}: {detail}",
                category=_classify_request_exception(exc),
                sgg_code=sgg_code,
                page_no=page_no,
                retry_after_seconds=_retry_after_seconds(headers.get("Retry-After")),
            ) from None
        if 300 <= response.status_code < 400:
            raise ApiError(
                f"Unexpected redirect (HTTP {response.status_code})",
                category="HTTP_CLIENT_ERROR",
                sgg_code=sgg_code,
                page_no=page_no,
            )
        try:
            payload = response.json()
        except ValueError:
            raise ApiError(
                f"Failed to parse JSON for {sgg_code} page {page_no}",
                category="MALFORMED_RESPONSE",
                sgg_code=sgg_code,
                page_no=page_no,
            ) from None
        if not isinstance(payload, Mapping):
            raise ApiError(
                f"Unexpected response type for {sgg_code} page {page_no}",
                category="MALFORMED_RESPONSE",
                sgg_code=sgg_code,
                page_no=page_no,
            )
        try:
            return response_body(payload)
        except ApiError as exc:
            if self.allow_empty_result and exc.category == "EMPTY_RESULT":
                self.empty_result_sgg_codes.add(sgg_code)
                logger.info("Fetched district=%s page=%s/0 items=0", sgg_code, page_no)
                return {
                    "totalCount": 0,
                    "numOfRows": self.num_rows,
                    "items": {"item": []},
                }
            raise ApiError(
                exc.message,
                category=exc.category,
                sgg_code=sgg_code,
                page_no=page_no,
                retry_after_seconds=_retry_after_seconds(response.headers.get("Retry-After")),
            ) from None

    def _fetch_page(self, sgg_code: str, page_no: int) -> Mapping[str, Any]:
        rate_limit_attempt = 0
        transient_attempt = 0
        for attempt in range(1, MAX_PAGE_ATTEMPTS + 1):
            try:
                return self._fetch_page_once(sgg_code, page_no)
            except ApiError as exc:
                if attempt >= MAX_PAGE_ATTEMPTS:
                    raise

                if exc.category == "RATE_LIMIT":
                    if rate_limit_attempt >= self.rate_limit_max_retries:
                        raise
                    rate_limit_attempt += 1
                    wait_seconds = max(
                        self.rate_limit_retry_seconds * rate_limit_attempt,
                        exc.retry_after_seconds or 0.0,
                    )
                    if wait_seconds > MAX_RATE_LIMIT_WAIT_SECONDS:
                        logger.warning(
                            "Rate limited district=%s page=%s: requested wait %.1fs "
                            "exceeds retry budget; defer collection",
                            sgg_code,
                            page_no,
                            wait_seconds,
                        )
                        raise
                elif exc.category in {"TIMEOUT", "NETWORK_ERROR", "SERVER_ERROR"}:
                    if transient_attempt >= self.transient_max_retries:
                        raise
                    wait_seconds = max(3.0 * (2**transient_attempt), exc.retry_after_seconds or 0.0)
                    if wait_seconds > MAX_RATE_LIMIT_WAIT_SECONDS:
                        raise
                    transient_attempt += 1
                else:
                    # Invalid data, authentication, explicit daily quota and all other
                    # non-transient errors are never retried.
                    raise

                logger.warning(
                    "API %s district=%s page=%s: retrying in %.1fs (attempt %s/%s)",
                    exc.category,
                    sgg_code,
                    page_no,
                    wait_seconds,
                    attempt + 1,
                    MAX_PAGE_ATTEMPTS,
                )
                time.sleep(wait_seconds)
        raise AssertionError("unreachable retry budget")

    def fetch_district(self, sgg_code: str) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        page_no = 1
        total_pages: int | None = None
        while total_pages is None or page_no <= total_pages:
            body = self._fetch_page(sgg_code, page_no)
            items = extract_items(body)
            records.extend(items)
            if "totalCount" not in body:
                raise ApiError(
                    f"Response for {sgg_code} is missing totalCount",
                    category="MALFORMED_RESPONSE",
                    sgg_code=sgg_code,
                    page_no=page_no,
                )
            try:
                total_count = int(body["totalCount"])
                actual_page_size = int(body.get("numOfRows") or self.num_rows)
            except (TypeError, ValueError) as exc:
                raise ApiError(
                    f"Response for {sgg_code} has invalid pagination values",
                    category="MALFORMED_RESPONSE",
                    sgg_code=sgg_code,
                    page_no=page_no,
                ) from exc
            total_pages = max(1, math.ceil(total_count / max(actual_page_size, 1)))
            logger.info(
                "Fetched district=%s page=%s/%s items=%s",
                sgg_code,
                page_no,
                total_pages,
                len(items),
            )
            if not items and len(records) < total_count:
                raise ApiError(
                    f"Incomplete response for {sgg_code}: expected {total_count}, "
                    f"received {len(records)}",
                    category="INCOMPLETE_PAGE",
                    sgg_code=sgg_code,
                    page_no=page_no,
                )
            if len(records) >= total_count:
                break
            page_no += 1
            if page_no <= total_pages and self.delay_seconds:
                time.sleep(self.delay_seconds)
        if total_pages is not None and len(records) < total_count:
            raise ApiError(
                f"Incomplete response for {sgg_code}: expected {total_count}, "
                f"received {len(records)}",
                category="INCOMPLETE_PAGE",
                sgg_code=sgg_code,
            )
        return records

    def fetch_all(self, sgg_codes: tuple[str, ...]) -> list[dict[str, Any]]:
        all_records: list[dict[str, Any]] = []
        for index, sgg_code in enumerate(sgg_codes):
            all_records.extend(self.fetch_district(sgg_code))
            if index < len(sgg_codes) - 1 and self.delay_seconds:
                time.sleep(self.delay_seconds)
        return all_records
