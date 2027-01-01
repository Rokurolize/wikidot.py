"""HTTPユーティリティのユニットテスト

リトライ機構を持つHTTPリクエスト関数のテストを行う。
"""

import math
from email.utils import formatdate
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from wikidot.util.http import (
    _calculate_exponential_backoff,
    _is_retryable_status,
    _parse_retry_after,
    calculate_backoff,
    sync_get_with_retry,
    sync_post_with_retry,
)


class TestIsRetryableStatus:
    """_is_retryable_status関数のテスト"""

    def test_5xx_is_retryable(self):
        """5xxエラーはリトライ可能"""
        assert _is_retryable_status(500) is True
        assert _is_retryable_status(502) is True
        assert _is_retryable_status(503) is True
        assert _is_retryable_status(599) is True

    def test_429_is_retryable(self):
        assert _is_retryable_status(429) is True

    def test_4xx_is_not_retryable(self):
        """4xxエラーはリトライ不可"""
        assert _is_retryable_status(400) is False
        assert _is_retryable_status(401) is False
        assert _is_retryable_status(403) is False
        assert _is_retryable_status(404) is False
        assert _is_retryable_status(499) is False

    def test_2xx_is_not_retryable(self):
        """2xxはリトライ不可"""
        assert _is_retryable_status(200) is False
        assert _is_retryable_status(201) is False
        assert _is_retryable_status(204) is False

    def test_3xx_is_not_retryable(self):
        """3xxはリトライ不可"""
        assert _is_retryable_status(301) is False
        assert _is_retryable_status(302) is False
        assert _is_retryable_status(304) is False


class TestParseRetryAfter:
    def test_returns_none_for_missing_or_blank_value(self):
        assert _parse_retry_after(None) is None
        assert _parse_retry_after("") is None
        assert _parse_retry_after("   ") is None

    def test_parses_integer_seconds(self):
        assert _parse_retry_after("7") == 7.0
        assert _parse_retry_after(" 0 ") == 0.0

    def test_rejects_non_finite_integer_seconds(self):
        assert _parse_retry_after("9" * 400) is None

    def test_parses_http_date(self, monkeypatch):
        fake_time = SimpleNamespace(time=lambda: 1700000000.0)
        monkeypatch.setattr("wikidot.util.http.time", fake_time)

        assert _parse_retry_after(formatdate(1700000015, usegmt=True)) == 15.0
        assert _parse_retry_after("Tue, 14 Nov 2023 22:13:25") == 5.0
        assert _parse_retry_after(formatdate(1699999990, usegmt=True)) == 0.0

    def test_rejects_invalid_http_date(self):
        assert _parse_retry_after("not-a-date") is None


class TestCalculateBackoff:
    """calculate_backoff関数のテスト"""

    @pytest.mark.parametrize("retry_count", [None, True, "1", 0, -1, 1.5])
    def test_rejects_invalid_retry_count(self, retry_count: Any):
        """retry_countは1以上の整数として検証する"""
        with pytest.raises(ValueError, match="retry_count must be a positive integer"):
            calculate_backoff(retry_count, 1.0, 2.0, 60.0)

    @pytest.mark.parametrize("field", ["base_interval", "backoff_factor", "max_backoff"])
    @pytest.mark.parametrize("value", [None, True, "1", -0.1, float("nan"), float("inf"), -float("inf")])
    def test_rejects_invalid_numeric_backoff_options(self, field: str, value: Any):
        """backoffの数値オプションは非負数として検証する"""
        options = {
            "base_interval": 1.0,
            "backoff_factor": 2.0,
            "max_backoff": 60.0,
        }
        options[field] = value

        with pytest.raises(ValueError, match=f"{field} must be a non-negative number"):
            calculate_backoff(1, options["base_interval"], options["backoff_factor"], options["max_backoff"])

    def test_first_retry(self):
        """最初のリトライ（retry_count=1）"""
        result = calculate_backoff(1, 1.0, 2.0, 60.0)
        assert 1.0 <= result <= 1.1

    def test_second_retry(self):
        """2回目のリトライ（retry_count=2）"""
        result = calculate_backoff(2, 1.0, 2.0, 60.0)
        assert 2.0 <= result <= 2.2

    def test_third_retry(self):
        """3回目のリトライ（retry_count=3）"""
        result = calculate_backoff(3, 1.0, 2.0, 60.0)
        assert 4.0 <= result <= 4.4

    def test_respects_max_backoff(self):
        """max_backoffを超えない"""
        result = calculate_backoff(10, 1.0, 2.0, 60.0)
        assert result == 60.0

    def test_caps_large_exponential_backoff_before_overflow(self):
        """max_backoffを超える巨大な指数バックオフも上限で丸める"""
        result = calculate_backoff(1025, 1.0, 2.0, 60.0)
        assert result == 60.0

    def test_large_exponential_backoff_preserves_tiny_base_below_cap(self):
        """指数部だけが巨大な場合も上限未満なら有限のバックオフを返す"""
        expected_backoff = math.exp(math.log(1e-308) + 1024 * math.log(2.0))

        result = calculate_backoff(1025, 1e-308, 2.0, 60.0)

        assert expected_backoff <= result <= expected_backoff * 1.1

    def test_private_exponential_backoff_returns_zero_after_overflow_with_zero_base(self):
        assert _calculate_exponential_backoff(2000, 0.0, 2.0, 60.0) == 0.0

    def test_private_exponential_backoff_caps_invalid_log_fallback(self):
        assert _calculate_exponential_backoff(2000, 1.0, -2.0, 60.0) == 60.0

    def test_private_exponential_backoff_caps_exp_overflow(self):
        assert _calculate_exponential_backoff(2000, 1.0, 2.0, math.inf) == math.inf

    def test_calculate_backoff_caps_non_finite_private_result(self, monkeypatch):
        monkeypatch.setattr("wikidot.util.http._calculate_exponential_backoff", lambda *args: math.inf)

        assert calculate_backoff(1, 1.0, 2.0, 60.0) == 60.0


class TestSyncGetWithRetry:
    """sync_get_with_retry関数のテスト"""

    @pytest.mark.parametrize("timeout", [None, True, "1", 0, -0.1, float("nan"), float("inf"), -float("inf")])
    def test_rejects_invalid_timeout_before_request(self, httpx_mock, timeout: Any):
        """timeoutはHTTPリクエスト前に正の数値として検証する"""
        with pytest.raises(ValueError, match="timeout must be a positive number"):
            sync_get_with_retry("https://example.com/test", timeout=timeout)

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize("attempt_limit", [None, True, "3", 0, -1, 1.5])
    def test_rejects_invalid_attempt_limit_before_request(self, httpx_mock, attempt_limit: Any):
        """attempt_limitはHTTPリクエスト前に1以上の整数として検証する"""
        with pytest.raises(ValueError, match="attempt_limit must be a positive integer"):
            sync_get_with_retry("https://example.com/test", attempt_limit=attempt_limit)

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize("field", ["retry_interval", "max_backoff", "backoff_factor"])
    @pytest.mark.parametrize("value", [None, True, "1", -0.1, float("nan"), float("inf"), -float("inf")])
    def test_rejects_invalid_numeric_retry_options_before_request(self, httpx_mock, field: str, value: Any):
        """retry系の数値オプションはHTTPリクエスト前に非負数として検証する"""
        kwargs: dict[str, Any] = {field: value}

        with pytest.raises(ValueError, match=f"{field} must be a non-negative number"):
            sync_get_with_retry("https://example.com/test", **kwargs)

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize("follow_redirects", [None, "false", 0, 1])
    def test_rejects_non_bool_follow_redirects_before_request(self, httpx_mock, follow_redirects: Any):
        """follow_redirectsはHTTPリクエスト前に真偽値として検証する"""
        with pytest.raises(ValueError, match="follow_redirects must be a boolean"):
            sync_get_with_retry("https://example.com/test", follow_redirects=follow_redirects)

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize("raise_for_status", [None, "false", 0, 1])
    def test_rejects_non_bool_raise_for_status_before_request(self, httpx_mock, raise_for_status: Any):
        """raise_for_statusはHTTPリクエスト前に真偽値として検証する"""
        with pytest.raises(ValueError, match="raise_for_status must be a boolean"):
            sync_get_with_retry("https://example.com/test", raise_for_status=raise_for_status)

        assert httpx_mock.get_requests() == []

    def test_success_on_first_attempt(self, httpx_mock):
        """最初の試行で成功"""
        httpx_mock.add_response(url="https://example.com/test", status_code=200)

        response = sync_get_with_retry(
            "https://example.com/test",
            attempt_limit=3,
            retry_interval=0.01,
        )

        assert response.status_code == 200
        assert httpx_mock.get_requests()[0].content == b""

    def test_retry_on_5xx_then_success(self, httpx_mock):
        """5xxエラー後にリトライして成功"""
        httpx_mock.add_response(url="https://example.com/test", status_code=500)
        httpx_mock.add_response(url="https://example.com/test", status_code=200)

        response = sync_get_with_retry(
            "https://example.com/test",
            attempt_limit=3,
            retry_interval=0.01,
        )

        assert response.status_code == 200
        assert [request.content for request in httpx_mock.get_requests()] == [b"", b""]

    def test_no_retry_on_4xx(self, httpx_mock):
        """4xxエラーはリトライしない"""
        httpx_mock.add_response(url="https://example.com/test", status_code=404)

        with pytest.raises(httpx.HTTPStatusError) as exc_info:
            sync_get_with_retry(
                "https://example.com/test",
                attempt_limit=3,
                retry_interval=0.01,
            )

        assert exc_info.value.response.status_code == 404

    def test_non_429_4xx_ignores_retry_after_without_retry(self, httpx_mock, monkeypatch):
        sleep = MagicMock()
        monkeypatch.setattr("wikidot.util.http.time.sleep", sleep)
        httpx_mock.add_response(url="https://example.com/test", status_code=403, headers={"Retry-After": "5"})

        with pytest.raises(httpx.HTTPStatusError) as exc_info:
            sync_get_with_retry("https://example.com/test", attempt_limit=3, retry_interval=0.01)

        assert exc_info.value.response.status_code == 403
        assert len(httpx_mock.get_requests()) == 1
        sleep.assert_not_called()

    def test_retry_on_429_honors_integer_retry_after(self, httpx_mock, monkeypatch):
        sleep = MagicMock()
        monkeypatch.setattr("wikidot.util.http.time.sleep", sleep)
        httpx_mock.add_response(url="https://example.com/test", status_code=429, headers={"Retry-After": "3"})
        httpx_mock.add_response(url="https://example.com/test", status_code=200)

        response = sync_get_with_retry("https://example.com/test", attempt_limit=3, retry_interval=0.01)

        assert response.status_code == 200
        assert len(httpx_mock.get_requests()) == 2
        sleep.assert_called_once_with(3.0)

    def test_retry_on_503_honors_http_date_retry_after(self, httpx_mock, monkeypatch):
        sleep = MagicMock()
        fake_time = SimpleNamespace(sleep=sleep, time=lambda: 1700000000.0)
        monkeypatch.setattr("wikidot.util.http.time", fake_time)
        retry_after = formatdate(1700000012, usegmt=True)
        httpx_mock.add_response(url="https://example.com/test", status_code=503, headers={"Retry-After": retry_after})
        httpx_mock.add_response(url="https://example.com/test", status_code=200)

        response = sync_get_with_retry("https://example.com/test", attempt_limit=3, retry_interval=0.01)

        assert response.status_code == 200
        assert len(httpx_mock.get_requests()) == 2
        sleep.assert_called_once_with(12.0)

    def test_429_retry_cap_is_enforced(self, httpx_mock, monkeypatch):
        sleep = MagicMock()
        monkeypatch.setattr("wikidot.util.http.time.sleep", sleep)
        for _ in range(3):
            httpx_mock.add_response(url="https://example.com/test", status_code=429, headers={"Retry-After": "2"})

        with pytest.raises(httpx.HTTPStatusError) as exc_info:
            sync_get_with_retry("https://example.com/test", attempt_limit=3, retry_interval=0.01)

        assert exc_info.value.response.status_code == 429
        assert len(httpx_mock.get_requests()) == 3
        assert [call.args[0] for call in sleep.call_args_list] == [2.0, 2.0]

    def test_max_retries_exceeded_on_5xx(self, httpx_mock):
        """5xxでリトライ上限に達した場合"""
        httpx_mock.add_response(url="https://example.com/test", status_code=500)
        httpx_mock.add_response(url="https://example.com/test", status_code=500)
        httpx_mock.add_response(url="https://example.com/test", status_code=500)

        with pytest.raises(httpx.HTTPStatusError) as exc_info:
            sync_get_with_retry(
                "https://example.com/test",
                attempt_limit=3,
                retry_interval=0.01,
            )

        assert exc_info.value.response.status_code == 500

    def test_retry_on_timeout(self, httpx_mock):
        """タイムアウト後にリトライして成功"""
        httpx_mock.add_exception(httpx.TimeoutException("Timeout"))
        httpx_mock.add_response(url="https://example.com/test", status_code=200)

        response = sync_get_with_retry(
            "https://example.com/test",
            attempt_limit=3,
            retry_interval=0.01,
        )

        assert response.status_code == 200
        assert [request.content for request in httpx_mock.get_requests()] == [b"", b""]

    def test_max_retries_exceeded_on_timeout(self, httpx_mock):
        """タイムアウトでリトライ上限に達した場合"""
        httpx_mock.add_exception(httpx.TimeoutException("Timeout"))
        httpx_mock.add_exception(httpx.TimeoutException("Timeout"))
        httpx_mock.add_exception(httpx.TimeoutException("Timeout"))

        with pytest.raises(httpx.TimeoutException):
            sync_get_with_retry(
                "https://example.com/test",
                attempt_limit=3,
                retry_interval=0.01,
            )

    def test_max_retries_exceeded_on_network_error(self, httpx_mock):
        httpx_mock.add_exception(httpx.NetworkError("Connection failed"))
        httpx_mock.add_exception(httpx.NetworkError("Connection failed"))

        with pytest.raises(httpx.NetworkError):
            sync_get_with_retry(
                "https://example.com/test",
                attempt_limit=2,
                retry_interval=0.01,
            )

    def test_retry_on_network_error(self, httpx_mock):
        """ネットワークエラー後にリトライして成功"""
        httpx_mock.add_exception(httpx.NetworkError("Connection failed"))
        httpx_mock.add_response(url="https://example.com/test", status_code=200)

        response = sync_get_with_retry(
            "https://example.com/test",
            attempt_limit=3,
            retry_interval=0.01,
        )

        assert response.status_code == 200

    def test_raise_for_status_false(self, httpx_mock):
        """raise_for_status=Falseの場合はエラーでも返す"""
        httpx_mock.add_response(url="https://example.com/test", status_code=404)

        response = sync_get_with_retry(
            "https://example.com/test",
            attempt_limit=3,
            retry_interval=0.01,
            raise_for_status=False,
        )

        assert response.status_code == 404

    def test_raise_for_status_false_retries_5xx(self, httpx_mock):
        """raise_for_status=Falseでも5xxはリトライする"""
        httpx_mock.add_response(url="https://example.com/test", status_code=500)
        httpx_mock.add_response(url="https://example.com/test", status_code=200)

        response = sync_get_with_retry(
            "https://example.com/test",
            attempt_limit=3,
            retry_interval=0.01,
            raise_for_status=False,
        )

        assert response.status_code == 200
        assert len(httpx_mock.get_requests()) == 2

    @pytest.mark.parametrize("field", ["before_request", "on_retry"])
    @pytest.mark.parametrize("value", [True, False, 0, "hook", object()])
    def test_rejects_invalid_hooks_before_request(self, httpx_mock, field: str, value: Any):
        with pytest.raises(ValueError, match=rf"{field} must be callable or None"):
            sync_get_with_retry("https://example.com/test", **{field: value})

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize("failures", [0, 1, 2])
    def test_before_request_called_once_per_attempt(self, httpx_mock, failures: int):
        for _ in range(failures):
            httpx_mock.add_response(url="https://example.com/test", status_code=500)
        httpx_mock.add_response(url="https://example.com/test", status_code=200)
        calls: list[str] = []

        response = sync_get_with_retry(
            "https://example.com/test",
            attempt_limit=5,
            retry_interval=0,
            before_request=lambda: calls.append("before"),
        )

        assert response.status_code == 200
        assert len(calls) == failures + 1
        assert len(httpx_mock.get_requests()) == failures + 1

    def test_on_retry_reports_http_retries_before_sleep(self, httpx_mock, monkeypatch):
        sleep = MagicMock()
        monkeypatch.setattr("wikidot.util.http.time.sleep", sleep)
        httpx_mock.add_response(url="https://example.com/test", status_code=500)
        httpx_mock.add_response(
            url="https://example.com/test",
            status_code=429,
            headers={"Retry-After": "2"},
        )
        httpx_mock.add_response(url="https://example.com/test", status_code=200)
        events: list[tuple[Any, ...]] = []

        response = sync_get_with_retry(
            "https://example.com/test",
            attempt_limit=4,
            retry_interval=0,
            on_retry=lambda retry_count, status_code, delay: events.append(("retry", retry_count, status_code, delay)),
        )

        assert response.status_code == 200
        assert events == [("retry", 1, 500, 0.0), ("retry", 2, 429, 2.0)]
        assert [call.args[0] for call in sleep.call_args_list] == [0.0, 2.0]

    def test_on_retry_reports_raise_for_status_false_http_retry(self, httpx_mock, monkeypatch):
        sleep = MagicMock()
        monkeypatch.setattr("wikidot.util.http.time.sleep", sleep)
        httpx_mock.add_response(url="https://example.com/test", status_code=503)
        httpx_mock.add_response(url="https://example.com/test", status_code=200)
        calls: list[tuple[int, int | None, float]] = []

        response = sync_get_with_retry(
            "https://example.com/test",
            attempt_limit=3,
            retry_interval=0,
            raise_for_status=False,
            on_retry=lambda retry_count, status_code, delay: calls.append((retry_count, status_code, delay)),
        )

        assert response.status_code == 200
        assert calls == [(1, 503, 0.0)]
        sleep.assert_called_once_with(0.0)

    @pytest.mark.parametrize(
        "exception",
        [httpx.TimeoutException("Timeout"), httpx.NetworkError("Network error")],
    )
    def test_on_retry_reports_network_retry_with_none_status(self, httpx_mock, monkeypatch, exception):
        sleep = MagicMock()
        monkeypatch.setattr("wikidot.util.http.time.sleep", sleep)
        httpx_mock.add_exception(exception)
        httpx_mock.add_response(url="https://example.com/test", status_code=200)
        calls: list[tuple[int, int | None, float]] = []

        response = sync_get_with_retry(
            "https://example.com/test",
            attempt_limit=3,
            retry_interval=0,
            on_retry=lambda retry_count, status_code, delay: calls.append((retry_count, status_code, delay)),
        )

        assert response.status_code == 200
        assert calls == [(1, None, 0.0)]
        sleep.assert_called_once_with(0.0)

    @pytest.mark.parametrize("status_code", [429, 503])
    @pytest.mark.parametrize("attempt_limit", [1, 2])
    @pytest.mark.parametrize("raise_for_status", [True, False])
    def test_on_retry_reports_terminal_429_503_cooldown_without_sleep(
        self,
        httpx_mock,
        monkeypatch,
        status_code: int,
        attempt_limit: int,
        raise_for_status: bool,
    ):
        for _ in range(attempt_limit):
            httpx_mock.add_response(
                url="https://example.com/test",
                status_code=status_code,
                headers={"Retry-After": "30"},
            )
        events: list[tuple[Any, ...]] = []
        sleep = MagicMock(side_effect=lambda delay: events.append(("sleep", delay)))
        monkeypatch.setattr("wikidot.util.http.time.sleep", sleep)

        def on_retry(retry_count: int, code: int | None, delay: float) -> None:
            events.append(("retry", retry_count, code, delay))

        kwargs: dict[str, Any] = {
            "attempt_limit": attempt_limit,
            "retry_interval": 0.01,
            "max_backoff": 1.0,
            "raise_for_status": raise_for_status,
            "on_retry": on_retry,
        }
        if raise_for_status:
            with pytest.raises(httpx.HTTPStatusError) as exc_info:
                sync_get_with_retry("https://example.com/test", **kwargs)
            assert exc_info.value.response.status_code == status_code
        else:
            response = sync_get_with_retry("https://example.com/test", **kwargs)
            assert response.status_code == status_code

        assert len(httpx_mock.get_requests()) == attempt_limit
        assert len(events) == 2 * attempt_limit - 1
        for index in range(1, attempt_limit):
            assert events[2 * (index - 1)] == ("retry", index, status_code, 30.0)
            assert events[2 * (index - 1) + 1] == ("sleep", 30.0)
        terminal = events[-1]
        assert terminal[0] == "retry"
        assert terminal[1] == attempt_limit
        assert terminal[2] == status_code
        assert terminal[3] >= 30.0

    @pytest.mark.parametrize("raise_for_status", [True, False])
    def test_on_retry_does_not_report_terminal_non_429_503_cooldown(
        self,
        httpx_mock,
        monkeypatch,
        raise_for_status: bool,
    ):
        for _ in range(2):
            httpx_mock.add_response(
                url="https://example.com/test",
                status_code=500,
                headers={"Retry-After": "30"},
            )
        events: list[tuple[Any, ...]] = []
        sleep = MagicMock(side_effect=lambda delay: events.append(("sleep", delay)))
        monkeypatch.setattr("wikidot.util.http.time.sleep", sleep)

        def on_retry(retry_count: int, code: int | None, delay: float) -> None:
            events.append(("retry", retry_count, code, delay))

        kwargs: dict[str, Any] = {
            "attempt_limit": 2,
            "retry_interval": 0,
            "raise_for_status": raise_for_status,
            "on_retry": on_retry,
        }
        if raise_for_status:
            with pytest.raises(httpx.HTTPStatusError) as exc_info:
                sync_get_with_retry("https://example.com/test", **kwargs)
            assert exc_info.value.response.status_code == 500
        else:
            response = sync_get_with_retry("https://example.com/test", **kwargs)
            assert response.status_code == 500

        assert events == [("retry", 1, 500, 30.0), ("sleep", 30.0)]


class TestSyncPostWithRetry:
    """sync_post_with_retry関数のテスト"""

    @pytest.mark.parametrize("timeout", [None, True, "1", 0, -0.1, float("nan"), float("inf"), -float("inf")])
    def test_rejects_invalid_timeout_before_request(self, httpx_mock, timeout: Any):
        """timeoutはHTTPリクエスト前に正の数値として検証する"""
        with pytest.raises(ValueError, match="timeout must be a positive number"):
            sync_post_with_retry("https://example.com/test", timeout=timeout)

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize("attempt_limit", [None, True, "3", 0, -1, 1.5])
    def test_rejects_invalid_attempt_limit_before_request(self, httpx_mock, attempt_limit: Any):
        """attempt_limitはHTTPリクエスト前に1以上の整数として検証する"""
        with pytest.raises(ValueError, match="attempt_limit must be a positive integer"):
            sync_post_with_retry("https://example.com/test", attempt_limit=attempt_limit)

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize("field", ["retry_interval", "max_backoff", "backoff_factor"])
    @pytest.mark.parametrize("value", [None, True, "1", -0.1, float("nan"), float("inf"), -float("inf")])
    def test_rejects_invalid_numeric_retry_options_before_request(self, httpx_mock, field: str, value: Any):
        """retry系の数値オプションはHTTPリクエスト前に非負数として検証する"""
        kwargs: dict[str, Any] = {field: value}

        with pytest.raises(ValueError, match=f"{field} must be a non-negative number"):
            sync_post_with_retry("https://example.com/test", **kwargs)

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize("raise_for_status", [None, "false", 0, 1])
    def test_rejects_non_bool_raise_for_status_before_request(self, httpx_mock, raise_for_status: Any):
        """raise_for_statusはHTTPリクエスト前に真偽値として検証する"""
        with pytest.raises(ValueError, match="raise_for_status must be a boolean"):
            sync_post_with_retry("https://example.com/test", raise_for_status=raise_for_status)

        assert httpx_mock.get_requests() == []

    def test_success_on_first_attempt(self, httpx_mock):
        """最初の試行で成功"""
        httpx_mock.add_response(
            url="https://example.com/test",
            status_code=200,
            method="POST",
            match_content=b"key=value",
        )

        response = sync_post_with_retry(
            "https://example.com/test",
            data={"key": "value"},
            attempt_limit=3,
            retry_interval=0.01,
        )

        assert response.status_code == 200
        assert httpx_mock.get_requests()[0].content == b"key=value"

    def test_retry_on_5xx_then_success(self, httpx_mock):
        """5xxエラー後にリトライして成功"""
        httpx_mock.add_response(
            url="https://example.com/test",
            status_code=500,
            method="POST",
            match_content=b"key=value",
        )
        httpx_mock.add_response(
            url="https://example.com/test",
            status_code=200,
            method="POST",
            match_content=b"key=value",
        )

        response = sync_post_with_retry(
            "https://example.com/test",
            data={"key": "value"},
            attempt_limit=3,
            retry_interval=0.01,
        )

        assert response.status_code == 200
        assert [request.content for request in httpx_mock.get_requests()] == [b"key=value", b"key=value"]

    def test_no_retry_on_4xx(self, httpx_mock):
        """4xxエラーはリトライしない"""
        httpx_mock.add_response(url="https://example.com/test", status_code=400, method="POST")

        with pytest.raises(httpx.HTTPStatusError) as exc_info:
            sync_post_with_retry(
                "https://example.com/test",
                data={"key": "value"},
                attempt_limit=3,
                retry_interval=0.01,
            )

        assert exc_info.value.response.status_code == 400

    def test_retry_on_429_honors_http_date_retry_after(self, httpx_mock, monkeypatch):
        sleep = MagicMock()
        fake_time = SimpleNamespace(sleep=sleep, time=lambda: 1700000000.0)
        monkeypatch.setattr("wikidot.util.http.time", fake_time)
        retry_after = formatdate(1700000008, usegmt=True)
        httpx_mock.add_response(
            url="https://example.com/test",
            status_code=429,
            method="POST",
            headers={"Retry-After": retry_after},
        )
        httpx_mock.add_response(url="https://example.com/test", status_code=200, method="POST")

        response = sync_post_with_retry(
            "https://example.com/test",
            data={"key": "value"},
            attempt_limit=3,
            retry_interval=0.01,
        )

        assert response.status_code == 200
        assert len(httpx_mock.get_requests()) == 2
        sleep.assert_called_once_with(8.0)

    def test_retry_on_timeout(self, httpx_mock):
        """タイムアウト後にリトライして成功"""
        httpx_mock.add_exception(httpx.TimeoutException("Timeout"), method="POST")
        httpx_mock.add_response(
            url="https://example.com/test",
            status_code=200,
            method="POST",
            match_content=b"key=value",
        )

        response = sync_post_with_retry(
            "https://example.com/test",
            data={"key": "value"},
            attempt_limit=3,
            retry_interval=0.01,
        )

        assert response.status_code == 200
        assert [request.content for request in httpx_mock.get_requests()] == [b"key=value", b"key=value"]

    def test_max_retries_exceeded_on_5xx(self, httpx_mock):
        httpx_mock.add_response(url="https://example.com/test", status_code=500, method="POST")
        httpx_mock.add_response(url="https://example.com/test", status_code=500, method="POST")

        with pytest.raises(httpx.HTTPStatusError) as exc_info:
            sync_post_with_retry(
                "https://example.com/test",
                data={"key": "value"},
                attempt_limit=2,
                retry_interval=0.01,
            )

        assert exc_info.value.response.status_code == 500

    def test_max_retries_exceeded_on_timeout(self, httpx_mock):
        httpx_mock.add_exception(httpx.TimeoutException("Timeout"), method="POST")
        httpx_mock.add_exception(httpx.TimeoutException("Timeout"), method="POST")

        with pytest.raises(httpx.TimeoutException):
            sync_post_with_retry(
                "https://example.com/test",
                data={"key": "value"},
                attempt_limit=2,
                retry_interval=0.01,
            )

    def test_retry_on_network_error(self, httpx_mock):
        httpx_mock.add_exception(httpx.NetworkError("Connection failed"), method="POST")
        httpx_mock.add_response(url="https://example.com/test", status_code=200, method="POST")

        response = sync_post_with_retry(
            "https://example.com/test",
            data={"key": "value"},
            attempt_limit=2,
            retry_interval=0.01,
        )

        assert response.status_code == 200

    def test_max_retries_exceeded_on_network_error(self, httpx_mock):
        httpx_mock.add_exception(httpx.NetworkError("Connection failed"), method="POST")
        httpx_mock.add_exception(httpx.NetworkError("Connection failed"), method="POST")

        with pytest.raises(httpx.NetworkError):
            sync_post_with_retry(
                "https://example.com/test",
                data={"key": "value"},
                attempt_limit=2,
                retry_interval=0.01,
            )

    def test_raise_for_status_false(self, httpx_mock):
        """raise_for_status=Falseの場合はエラーでも返す"""
        httpx_mock.add_response(url="https://example.com/test", status_code=400, method="POST")

        response = sync_post_with_retry(
            "https://example.com/test",
            data={"key": "value"},
            attempt_limit=3,
            retry_interval=0.01,
            raise_for_status=False,
        )

        assert response.status_code == 400

    def test_raise_for_status_false_retries_5xx(self, httpx_mock):
        """raise_for_status=Falseでも5xxはリトライする"""
        httpx_mock.add_response(url="https://example.com/test", status_code=500, method="POST")
        httpx_mock.add_response(url="https://example.com/test", status_code=200, method="POST")

        response = sync_post_with_retry(
            "https://example.com/test",
            data={"key": "value"},
            attempt_limit=3,
            retry_interval=0.01,
            raise_for_status=False,
        )

        assert response.status_code == 200
        assert len(httpx_mock.get_requests()) == 2


class TestAsyncGetWithRetry:
    """async_get_with_retry関数のテスト"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("timeout", [None, True, "1", 0, -0.1, float("nan"), float("inf"), -float("inf")])
    async def test_rejects_invalid_timeout_before_request(self, httpx_mock, timeout: Any):
        """timeoutはHTTPリクエスト前に正の数値として検証する"""
        from wikidot.util.http import async_get_with_retry

        with pytest.raises(ValueError, match="timeout must be a positive number"):
            await async_get_with_retry("https://example.com/test", timeout=timeout)

        assert httpx_mock.get_requests() == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("attempt_limit", [None, True, "3", 0, -1, 1.5])
    async def test_rejects_invalid_attempt_limit_before_request(self, httpx_mock, attempt_limit: Any):
        """attempt_limitはHTTPリクエスト前に1以上の整数として検証する"""
        from wikidot.util.http import async_get_with_retry

        with pytest.raises(ValueError, match="attempt_limit must be a positive integer"):
            await async_get_with_retry("https://example.com/test", attempt_limit=attempt_limit)

        assert httpx_mock.get_requests() == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("field", ["retry_interval", "max_backoff", "backoff_factor"])
    @pytest.mark.parametrize("value", [None, True, "1", -0.1, float("nan"), float("inf"), -float("inf")])
    async def test_rejects_invalid_numeric_retry_options_before_request(self, httpx_mock, field: str, value: Any):
        """retry系の数値オプションはHTTPリクエスト前に非負数として検証する"""
        from wikidot.util.http import async_get_with_retry

        kwargs: dict[str, Any] = {field: value}

        with pytest.raises(ValueError, match=f"{field} must be a non-negative number"):
            await async_get_with_retry("https://example.com/test", **kwargs)

        assert httpx_mock.get_requests() == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("follow_redirects", [None, "false", 0, 1])
    async def test_rejects_non_bool_follow_redirects_before_request(self, httpx_mock, follow_redirects: Any):
        """follow_redirectsはHTTPリクエスト前に真偽値として検証する"""
        from wikidot.util.http import async_get_with_retry

        with pytest.raises(ValueError, match="follow_redirects must be a boolean"):
            await async_get_with_retry("https://example.com/test", follow_redirects=follow_redirects)

        assert httpx_mock.get_requests() == []

    @pytest.mark.asyncio
    async def test_success_on_first_attempt(self, httpx_mock):
        """最初の試行で成功"""
        from wikidot.util.http import async_get_with_retry

        httpx_mock.add_response(url="https://example.com/test", status_code=200)

        response = await async_get_with_retry(
            "https://example.com/test",
            attempt_limit=3,
            retry_interval=0.01,
        )

        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_retry_on_5xx_then_success(self, httpx_mock):
        """5xxエラー後にリトライして成功"""
        from wikidot.util.http import async_get_with_retry

        httpx_mock.add_response(url="https://example.com/test", status_code=500)
        httpx_mock.add_response(url="https://example.com/test", status_code=200)

        response = await async_get_with_retry(
            "https://example.com/test",
            attempt_limit=3,
            retry_interval=0.01,
        )

        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_no_retry_on_4xx(self, httpx_mock):
        """4xxエラーはリトライしない"""
        from wikidot.util.http import async_get_with_retry

        httpx_mock.add_response(url="https://example.com/test", status_code=404)

        with pytest.raises(httpx.HTTPStatusError) as exc_info:
            await async_get_with_retry(
                "https://example.com/test",
                attempt_limit=3,
                retry_interval=0.01,
            )

        assert exc_info.value.response.status_code == 404

    @pytest.mark.asyncio
    async def test_retry_on_429_honors_retry_after(self, httpx_mock, monkeypatch):
        from wikidot.util.http import async_get_with_retry

        sleep = AsyncMock()
        monkeypatch.setattr("wikidot.util.http.asyncio.sleep", sleep)
        httpx_mock.add_response(url="https://example.com/test", status_code=429, headers={"Retry-After": "4"})
        httpx_mock.add_response(url="https://example.com/test", status_code=200)

        response = await async_get_with_retry(
            "https://example.com/test",
            attempt_limit=3,
            retry_interval=0.01,
        )

        assert response.status_code == 200
        assert len(httpx_mock.get_requests()) == 2
        sleep.assert_awaited_once_with(4.0)

    @pytest.mark.asyncio
    async def test_retry_on_timeout(self, httpx_mock):
        """タイムアウト後にリトライして成功"""
        from wikidot.util.http import async_get_with_retry

        httpx_mock.add_exception(httpx.TimeoutException("Timeout"))
        httpx_mock.add_response(url="https://example.com/test", status_code=200)

        response = await async_get_with_retry(
            "https://example.com/test",
            attempt_limit=3,
            retry_interval=0.01,
        )

        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_max_retries_exceeded_on_5xx(self, httpx_mock):
        from wikidot.util.http import async_get_with_retry

        httpx_mock.add_response(url="https://example.com/test", status_code=500)
        httpx_mock.add_response(url="https://example.com/test", status_code=500)

        with pytest.raises(httpx.HTTPStatusError) as exc_info:
            await async_get_with_retry(
                "https://example.com/test",
                attempt_limit=2,
                retry_interval=0.01,
            )

        assert exc_info.value.response.status_code == 500

    @pytest.mark.asyncio
    async def test_max_retries_exceeded_on_timeout(self, httpx_mock):
        from wikidot.util.http import async_get_with_retry

        httpx_mock.add_exception(httpx.TimeoutException("Timeout"))
        httpx_mock.add_exception(httpx.TimeoutException("Timeout"))

        with pytest.raises(httpx.TimeoutException):
            await async_get_with_retry(
                "https://example.com/test",
                attempt_limit=2,
                retry_interval=0.01,
            )

    @pytest.mark.asyncio
    async def test_retry_on_network_error(self, httpx_mock):
        from wikidot.util.http import async_get_with_retry

        httpx_mock.add_exception(httpx.NetworkError("Connection failed"))
        httpx_mock.add_response(url="https://example.com/test", status_code=200)

        response = await async_get_with_retry(
            "https://example.com/test",
            attempt_limit=2,
            retry_interval=0.01,
        )

        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_max_retries_exceeded_on_network_error(self, httpx_mock):
        from wikidot.util.http import async_get_with_retry

        httpx_mock.add_exception(httpx.NetworkError("Connection failed"))
        httpx_mock.add_exception(httpx.NetworkError("Connection failed"))

        with pytest.raises(httpx.NetworkError):
            await async_get_with_retry(
                "https://example.com/test",
                attempt_limit=2,
                retry_interval=0.01,
            )
