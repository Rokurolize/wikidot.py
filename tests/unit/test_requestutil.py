"""RequestUtilのユニットテスト

リトライ機構を持つHTTPリクエスト関数のテストを行う。
"""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from wikidot.common.exceptions import WikidotTransportSecurityException
from wikidot.connector.ajax import AjaxModuleConnectorConfig, AjaxRequestHeader
from wikidot.module.client import Client
from wikidot.util.requestutil import RequestUtil, _is_wikidot_url


def _assert_response(result: httpx.Response | Exception) -> httpx.Response:
    assert isinstance(result, httpx.Response)
    return result


_DEFAULT_CONFIG = object()


def _mock_client(*, config: object = _DEFAULT_CONFIG, headers: dict[str, str] | None = None) -> Any:
    mock_client = object.__new__(Client)
    mock_client.amc_client = MagicMock()
    mock_client.amc_client.config = (
        AjaxModuleConnectorConfig(attempt_limit=3, retry_interval=0.01) if config is _DEFAULT_CONFIG else config
    )
    header: Any = AjaxRequestHeader()
    header.get_header = MagicMock(return_value={} if headers is None else headers)
    mock_client.amc_client.header = header
    return mock_client


class TestIsWikidotUrl:
    """_is_wikidot_url の境界ケース"""

    @pytest.mark.parametrize(
        "url",
        [
            "https://example.com:bad/path",
            "https://legacy-site.wikidot.com:notaport/test",
            "https://legacy-site.wikidot.com:8443/test",
            "https://www.wikidot.com:444/test",
        ],
    )
    def test_rejects_invalid_or_nonstandard_ports(self, url: str) -> None:
        assert _is_wikidot_url(url) is False


class TestRequestUtilEmpty:
    """空URL入力のテスト"""

    def test_empty_get_urls_returns_empty_without_client_config(self):
        """URLがないGETはクライアント設定なしで空結果を返す"""
        client_without_config: Any = object()

        result = RequestUtil.request(client_without_config, "GET", [])

        assert result == []

    def test_empty_post_urls_returns_empty_without_client_config(self):
        """URLがないPOSTはクライアント設定なしで空結果を返す"""
        client_without_config: Any = object()

        result = RequestUtil.request(client_without_config, "POST", [])

        assert result == []

    def test_empty_urls_still_validate_method(self):
        """URLがない場合も不正なHTTPメソッドは握りつぶさない"""
        client_without_config: Any = object()

        with pytest.raises(ValueError, match="Invalid method"):
            RequestUtil.request(client_without_config, "DELETE", [])

    @pytest.mark.parametrize("method", ["GET", "POST"])
    @pytest.mark.parametrize("return_exceptions", [None, "false", 0, 1])
    def test_empty_urls_reject_non_bool_return_exceptions_before_client_config(
        self, method: str, return_exceptions: Any
    ) -> None:
        """return_exceptionsは空URL短絡前に真偽値として検証する"""
        client_without_config: Any = object()

        with pytest.raises(ValueError, match="return_exceptions must be a boolean"):
            RequestUtil.request(client_without_config, method, [], return_exceptions=return_exceptions)


class TestRequestUtilClientReuse:
    """HTTPクライアント再利用のテスト"""

    @pytest.mark.parametrize("method", ["GET", "POST"])
    def test_batch_reuses_one_async_client(self, monkeypatch, method):
        """複数URLのバッチでAsyncClientをURLごとに作り直さない"""
        created_clients = []

        class FakeAsyncClient:
            def __init__(self, *, timeout, follow_redirects, trust_env):
                self.timeout = timeout
                self.follow_redirects = follow_redirects
                self.trust_env = trust_env
                created_clients.append(self)

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return None

            async def get(self, url, *, headers=None):
                return httpx.Response(200, request=httpx.Request("GET", url))

            async def post(self, url, *, headers=None):
                return httpx.Response(200, request=httpx.Request("POST", url))

        monkeypatch.setattr("wikidot.util.requestutil.httpx.AsyncClient", FakeAsyncClient)

        mock_client = _mock_client(
            config=AjaxModuleConnectorConfig(
                attempt_limit=1,
                retry_interval=0.01,
            )
        )

        results = RequestUtil.request(
            mock_client,
            method,
            ["https://example.com/test1", "https://example.com/test2"],
        )

        assert len(results) == 2
        assert len(created_clients) == 1
        assert created_clients[0].follow_redirects is False
        assert created_clients[0].trust_env is True

    def test_wikidot_http_request_disables_environment_proxy(self, monkeypatch):
        """Wikidotへの平文セッション送信は環境proxyを経由せずredirectも無効化する"""
        created_clients = []

        class FakeAsyncClient:
            def __init__(self, *, timeout, follow_redirects, trust_env):
                self.follow_redirects = follow_redirects
                self.trust_env = trust_env
                created_clients.append(self)

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return None

            async def get(self, url, *, headers=None):
                return httpx.Response(200, request=httpx.Request("GET", url))

        monkeypatch.setattr("wikidot.util.requestutil.httpx.AsyncClient", FakeAsyncClient)
        mock_client = _mock_client(
            headers={"Cookie": "WIKIDOT_SESSION_ID=abc;"},
        )

        RequestUtil.request(mock_client, "GET", ["http://legacy-site.wikidot.com/test"])

        assert len(created_clients) == 1
        assert created_clients[0].follow_redirects is False
        assert created_clients[0].trust_env is False

    def test_mixed_direct_and_normal_requests_keep_normal_proxy_policy(self, monkeypatch):
        """直接接続対象を含むバッチでも無関係URLは環境proxy設定を維持する"""
        requests = []

        class FakeAsyncClient:
            def __init__(self, *, timeout, follow_redirects, trust_env):
                self.follow_redirects = follow_redirects
                self.trust_env = trust_env

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return None

            async def get(self, url, *, headers=None):
                requests.append((url, self.trust_env, headers))
                return httpx.Response(200, request=httpx.Request("GET", url))

        monkeypatch.setattr("wikidot.util.requestutil.httpx.AsyncClient", FakeAsyncClient)
        mock_client = _mock_client(
            config=AjaxModuleConnectorConfig(local_base_url="http://127.0.0.1:4173"),
            headers={"Cookie": "WIKIDOT_SESSION_ID=abc;"},
        )

        RequestUtil.request(
            mock_client,
            "GET",
            ["http://127.0.0.1:4173/test", "https://example.com/test"],
        )

        assert requests == [
            ("http://127.0.0.1:4173/test", False, {"Cookie": "WIKIDOT_SESSION_ID=abc;"}),
            ("https://example.com/test", True, None),
        ]

    def test_mixed_http_wikidot_and_normal_requests_keep_normal_proxy_policy(self, monkeypatch):
        """HTTP Wikidot URLを含むバッチでも無関係URLは環境proxy設定を維持する"""
        requests = []

        class FakeAsyncClient:
            def __init__(self, *, timeout, follow_redirects, trust_env):
                self.follow_redirects = follow_redirects
                self.trust_env = trust_env

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return None

            async def get(self, url, *, headers=None):
                requests.append((url, self.trust_env, headers))
                return httpx.Response(200, request=httpx.Request("GET", url))

        monkeypatch.setattr("wikidot.util.requestutil.httpx.AsyncClient", FakeAsyncClient)
        mock_client = _mock_client(
            headers={"Cookie": "WIKIDOT_SESSION_ID=abc;"},
        )

        RequestUtil.request(
            mock_client,
            "GET",
            ["http://legacy-site.wikidot.com/test", "https://example.com/test"],
        )

        assert requests == [
            ("http://legacy-site.wikidot.com/test", False, {"Cookie": "WIKIDOT_SESSION_ID=abc;"}),
            ("https://example.com/test", True, None),
        ]


class TestRequestUtilConfigValidation:
    """RequestUtil.requestの設定値検証テスト"""

    @pytest.mark.parametrize("client", [None, True, "test-client", {"username": "test-user"}, object()])
    def test_rejects_malformed_client_before_config(self, httpx_mock, client: object) -> None:
        """非空URLリクエストはclientをAMC設定アクセス前に型検証する"""
        bad_client: Any = client

        with pytest.raises(ValueError, match="client must be a Client"):
            RequestUtil.request(bad_client, "GET", ["https://example.com/test"])

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize("method", ["GET", "POST"])
    @pytest.mark.parametrize("header", [None, object(), {}, "header", True])
    def test_rejects_invalid_header_object_before_request(
        self,
        httpx_mock,
        method: str,
        header: Any,
    ) -> None:
        """直接URLリクエストもAMCヘッダオブジェクトをHTTP前に型検証する"""
        mock_client = _mock_client(config=AjaxModuleConnectorConfig(retry_interval=0))
        mock_client.amc_client.header = header

        with pytest.raises(ValueError, match="header must be AjaxRequestHeader"):
            RequestUtil.request(mock_client, method, ["https://test.wikidot.com/test"])

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize("method", ["GET", "POST"])
    @pytest.mark.parametrize("config", [None, object(), {}, "config", True])
    def test_rejects_invalid_config_object_before_request(
        self,
        httpx_mock,
        method: str,
        config: Any,
    ) -> None:
        """直接URLリクエストもAMC設定オブジェクトをHTTP前に型検証する"""
        mock_client = _mock_client(config=config)

        with pytest.raises(ValueError, match="config must be AjaxModuleConnectorConfig"):
            RequestUtil.request(mock_client, method, ["https://example.com/test"])

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize("method", ["GET", "POST"])
    @pytest.mark.parametrize("request_timeout", [None, True, "1", 0, -0.1, float("nan"), float("inf"), -float("inf")])
    def test_rejects_invalid_request_timeout_before_request(
        self,
        httpx_mock,
        method: str,
        request_timeout: Any,
    ) -> None:
        """request_timeoutはHTTPリクエスト前に正の数値として検証する"""
        config = AjaxModuleConnectorConfig(retry_interval=0)
        config.request_timeout = request_timeout
        mock_client = _mock_client(config=config)

        with pytest.raises(ValueError, match="request_timeout must be a positive number"):
            RequestUtil.request(mock_client, method, ["https://example.com/test"])

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize("method", ["GET", "POST"])
    @pytest.mark.parametrize("field", ["attempt_limit", "semaphore_limit"])
    @pytest.mark.parametrize("value", [None, True, "1", 0, -1, 1.5])
    def test_rejects_invalid_positive_integer_config_before_request(
        self,
        httpx_mock,
        method: str,
        field: str,
        value: Any,
    ) -> None:
        """attempt/semaphore設定はHTTPリクエスト前に正の整数として検証する"""
        config = AjaxModuleConnectorConfig(retry_interval=0)
        setattr(config, field, value)
        mock_client = _mock_client(config=config)

        with pytest.raises(ValueError, match=rf"{field} must be a positive integer"):
            RequestUtil.request(mock_client, method, ["https://example.com/test"])

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize("method", ["GET", "POST"])
    @pytest.mark.parametrize("field", ["retry_interval", "max_backoff", "backoff_factor"])
    @pytest.mark.parametrize("value", [None, True, "1", -0.1, float("nan"), float("inf"), -float("inf")])
    def test_rejects_invalid_retry_number_config_before_request(
        self,
        httpx_mock,
        method: str,
        field: str,
        value: Any,
    ) -> None:
        """retry/backoff設定はHTTPリクエスト前に非負の数値として検証する"""
        config = AjaxModuleConnectorConfig(retry_interval=0)
        setattr(config, field, value)
        mock_client = _mock_client(config=config)

        with pytest.raises(ValueError, match=rf"{field} must be a non-negative number"):
            RequestUtil.request(mock_client, method, ["https://example.com/test"])

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize("method", ["GET", "POST"])
    @pytest.mark.parametrize("field", ["before_request", "on_retry"])
    @pytest.mark.parametrize("value", [True, False, 0, "hook", object()])
    def test_rejects_invalid_hook_config_before_request(
        self,
        httpx_mock,
        method: str,
        field: str,
        value: Any,
    ) -> None:
        config = AjaxModuleConnectorConfig(retry_interval=0)
        setattr(config, field, value)
        mock_client = _mock_client(config=config)

        with pytest.raises(ValueError, match=rf"{field} must be callable or None"):
            RequestUtil.request(mock_client, method, ["https://example.com/test"])

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize("method", ["GET", "POST"])
    def test_accepts_zero_backoff_controls(self, httpx_mock, method: str) -> None:
        """backoff関連の0設定は既存の即時リトライ用途として許可する"""
        httpx_mock.add_response(url="https://example.com/test", status_code=200, method=method)

        mock_client = _mock_client(
            config=AjaxModuleConnectorConfig(
                retry_interval=0,
                max_backoff=0,
                backoff_factor=0,
            )
        )

        results = RequestUtil.request(mock_client, method, ["https://example.com/test"])

        assert len(results) == 1
        assert _assert_response(results[0]).status_code == 200


class TestRequestUtilHooks:
    @pytest.mark.parametrize("method", ["GET", "POST"])
    @pytest.mark.parametrize("failures", [0, 1, 2])
    def test_before_request_called_once_per_attempt(
        self,
        httpx_mock,
        method: str,
        failures: int,
    ) -> None:
        for _ in range(failures):
            httpx_mock.add_response(url="https://example.com/test", status_code=500, method=method)
        httpx_mock.add_response(url="https://example.com/test", status_code=200, method=method)
        calls: list[str] = []
        mock_client = _mock_client(
            config=AjaxModuleConnectorConfig(
                attempt_limit=5,
                retry_interval=0,
                before_request=lambda: calls.append("before"),
            )
        )

        results = RequestUtil.request(mock_client, method, ["https://example.com/test"])

        assert len(results) == 1
        assert len(calls) == failures + 1
        assert len(httpx_mock.get_requests()) == failures + 1

    @pytest.mark.parametrize("method", ["GET", "POST"])
    def test_on_retry_reports_http_retry_before_sleep(self, httpx_mock, method: str) -> None:
        httpx_mock.add_response(
            url="https://example.com/test",
            status_code=429,
            headers={"Retry-After": "3"},
            method=method,
        )
        httpx_mock.add_response(url="https://example.com/test", status_code=200, method=method)
        events: list[tuple[Any, ...]] = []
        mock_client = _mock_client(
            config=AjaxModuleConnectorConfig(
                attempt_limit=3,
                retry_interval=0,
                on_retry=lambda retry_count, status_code, delay: events.append(
                    ("retry", retry_count, status_code, delay)
                ),
            )
        )

        async def record_sleep(delay: float) -> None:
            events.append(("sleep", delay))

        with patch("wikidot.util.requestutil.asyncio.sleep", new_callable=AsyncMock, side_effect=record_sleep):
            results = RequestUtil.request(mock_client, method, ["https://example.com/test"])

        assert len(results) == 1
        assert events == [("retry", 1, 429, 3.0), ("sleep", 3.0)]

    @pytest.mark.parametrize("method", ["GET", "POST"])
    @pytest.mark.parametrize(
        "exception",
        [httpx.TimeoutException("Timeout"), httpx.NetworkError("Network error")],
    )
    def test_on_retry_reports_network_retry_with_none_status(
        self,
        httpx_mock,
        method: str,
        exception: Exception,
    ) -> None:
        httpx_mock.add_exception(exception, method=method)
        httpx_mock.add_response(url="https://example.com/test", status_code=200, method=method)
        calls: list[tuple[int, int | None, float]] = []
        mock_client = _mock_client(
            config=AjaxModuleConnectorConfig(
                attempt_limit=3,
                retry_interval=0,
                on_retry=lambda retry_count, status_code, delay: calls.append((retry_count, status_code, delay)),
            )
        )

        with patch("wikidot.util.requestutil.asyncio.sleep", new_callable=AsyncMock):
            results = RequestUtil.request(mock_client, method, ["https://example.com/test"])

        assert len(results) == 1
        assert calls == [(1, None, 0.0)]

    @pytest.mark.parametrize("method", ["GET", "POST"])
    def test_on_retry_increments_retry_count(self, httpx_mock, method: str) -> None:
        httpx_mock.add_response(url="https://example.com/test", status_code=500, method=method)
        httpx_mock.add_response(url="https://example.com/test", status_code=503, method=method)
        httpx_mock.add_response(url="https://example.com/test", status_code=200, method=method)
        calls: list[tuple[int, int | None, float]] = []
        mock_client = _mock_client(
            config=AjaxModuleConnectorConfig(
                attempt_limit=4,
                retry_interval=0,
                on_retry=lambda retry_count, status_code, delay: calls.append((retry_count, status_code, delay)),
            )
        )

        with patch("wikidot.util.requestutil.asyncio.sleep", new_callable=AsyncMock):
            results = RequestUtil.request(mock_client, method, ["https://example.com/test"])

        assert len(results) == 1
        assert calls == [(1, 500, 0.0), (2, 503, 0.0)]

    @pytest.mark.parametrize("method", ["GET", "POST"])
    @pytest.mark.parametrize("status_code", [429, 503])
    def test_on_retry_reports_terminal_429_503_cooldown_without_sleep(
        self,
        httpx_mock,
        method: str,
        status_code: int,
    ) -> None:
        for _ in range(2):
            httpx_mock.add_response(
                url="https://example.com/test",
                status_code=status_code,
                headers={"Retry-After": "30"},
                method=method,
            )
        events: list[tuple[Any, ...]] = []
        mock_client = _mock_client(
            config=AjaxModuleConnectorConfig(
                attempt_limit=2,
                retry_interval=0.01,
                max_backoff=1.0,
                on_retry=lambda retry_count, code, delay: events.append(("retry", retry_count, code, delay)),
            )
        )

        async def record_sleep(delay: float) -> None:
            events.append(("sleep", delay))

        with (
            patch("wikidot.util.requestutil.asyncio.sleep", new_callable=AsyncMock, side_effect=record_sleep),
            pytest.raises(httpx.HTTPStatusError) as exc_info,
        ):
            RequestUtil.request(mock_client, method, ["https://example.com/test"])

        assert exc_info.value.response.status_code == status_code
        assert len(events) == 3
        assert events[0] == ("retry", 1, status_code, 30.0)
        assert events[1] == ("sleep", 30.0)
        assert events[2][0] == "retry"
        assert events[2][1] == 2
        assert events[2][2] == status_code
        assert events[2][3] >= 30.0

    @pytest.mark.parametrize("method", ["GET", "POST"])
    def test_on_retry_does_not_report_terminal_non_429_503_cooldown(
        self,
        httpx_mock,
        method: str,
    ) -> None:
        for _ in range(2):
            httpx_mock.add_response(
                url="https://example.com/test",
                status_code=500,
                headers={"Retry-After": "30"},
                method=method,
            )
        events: list[tuple[Any, ...]] = []
        mock_client = _mock_client(
            config=AjaxModuleConnectorConfig(
                attempt_limit=2,
                retry_interval=0.01,
                max_backoff=1.0,
                on_retry=lambda retry_count, code, delay: events.append(("retry", retry_count, code, delay)),
            )
        )

        async def record_sleep(delay: float) -> None:
            events.append(("sleep", delay))

        with (
            patch("wikidot.util.requestutil.asyncio.sleep", new_callable=AsyncMock, side_effect=record_sleep),
            pytest.raises(httpx.HTTPStatusError) as exc_info,
        ):
            RequestUtil.request(mock_client, method, ["https://example.com/test"])

        assert exc_info.value.response.status_code == 500
        assert len(events) == 2
        assert events[0] == ("retry", 1, 500, 30.0)
        assert events[1] == ("sleep", 30.0)


class TestRequestUtilGet:
    """RequestUtil.request GETメソッドのテスト"""

    def test_get_success(self, httpx_mock):
        """GET成功"""
        httpx_mock.add_response(url="https://example.com/test1", status_code=200)
        httpx_mock.add_response(url="https://example.com/test2", status_code=200)

        mock_client = _mock_client()

        results = RequestUtil.request(
            mock_client,
            "GET",
            ["https://example.com/test1", "https://example.com/test2"],
        )

        assert len(results) == 2
        responses = [_assert_response(result) for result in results]
        assert all(response.status_code == 200 for response in responses)

    def test_get_sends_client_headers(self, httpx_mock):
        """Wikidot宛てGET時にクライアントのCookieヘッダを送る"""
        httpx_mock.add_response(url="https://test.wikidot.com/test", status_code=200)

        mock_client = _mock_client(headers={"Cookie": "WIKIDOT_SESSION_ID=abc;"})

        RequestUtil.request(mock_client, "GET", ["https://test.wikidot.com/test"])

        assert httpx_mock.get_requests()[0].headers["Cookie"] == "WIKIDOT_SESSION_ID=abc;"

    def test_get_sends_client_headers_to_root_wikidot_host_with_trailing_dot(self, httpx_mock):
        url = "https://wikidot.com./test"
        httpx_mock.add_response(url=url, status_code=200)
        mock_client = _mock_client(headers={"Cookie": "WIKIDOT_SESSION_ID=abc;"})

        RequestUtil.request(mock_client, "GET", [url])

        assert httpx_mock.get_requests()[0].headers["Cookie"] == "WIKIDOT_SESSION_ID=abc;"

    def test_get_does_not_send_client_headers_to_non_wikidot(self, httpx_mock):
        """非Wikidot宛てGETではセッションCookieを送らない"""
        httpx_mock.add_response(url="https://example.com/test", status_code=200)

        mock_client = _mock_client(headers={"Cookie": "WIKIDOT_SESSION_ID=abc;"})

        RequestUtil.request(mock_client, "GET", ["https://example.com/test"])

        assert "Cookie" not in httpx_mock.get_requests()[0].headers

    def test_get_sends_client_headers_to_explicit_local_base_url(self, httpx_mock):
        """明示されたローカルベースURL宛てGETにはCookieヘッダを送る"""
        httpx_mock.add_response(url="http://127.0.0.1:4173/test", status_code=200)

        mock_client = _mock_client(
            config=AjaxModuleConnectorConfig(local_base_url="http://127.0.0.1:4173"),
            headers={"Cookie": "WIKIDOT_SESSION_ID=abc;"},
        )

        RequestUtil.request(mock_client, "GET", ["http://127.0.0.1:4173/test"])

        assert httpx_mock.get_requests()[0].headers["Cookie"] == "WIKIDOT_SESSION_ID=abc;"

    def test_get_does_not_send_client_headers_to_different_local_origin(self, httpx_mock):
        """local_base_urlと異なるoriginにはCookieヘッダを送らない"""
        httpx_mock.add_response(url="http://127.0.0.1:4174/test", status_code=200)

        mock_client = _mock_client(
            config=AjaxModuleConnectorConfig(local_base_url="http://127.0.0.1:4173"),
            headers={"Cookie": "WIKIDOT_SESSION_ID=abc;"},
        )

        RequestUtil.request(mock_client, "GET", ["http://127.0.0.1:4174/test"])

        assert "Cookie" not in httpx_mock.get_requests()[0].headers

    def test_get_sends_client_headers_to_http_wikidot_site(self, httpx_mock):
        """HTTP専用Wikidotサイトの直接GETにセッションCookieを送る"""
        url = "http://legacy-site.wikidot.com/test"
        httpx_mock.add_response(url=url, status_code=200)
        mock_client = _mock_client(
            headers={"Cookie": "WIKIDOT_SESSION_ID=abc;"},
        )

        RequestUtil.request(mock_client, "GET", [url])

        assert httpx_mock.get_requests()[0].headers["Cookie"] == "WIKIDOT_SESSION_ID=abc;"

    @pytest.mark.parametrize(
        "url",
        [
            "http://legacy-site.wikidot.com.evil.test/test",
            "http://legacy-site.wikidot.com:8080/test",
            "https://legacy-site.wikidot.com:8443/test",
        ],
    )
    def test_get_does_not_send_headers_outside_wikidot_http_origin(self, httpx_mock, url: str):
        """平文セッション送信は見せかけホストや非標準portへ拡張しない"""
        httpx_mock.add_response(url=url, status_code=200)
        mock_client = _mock_client(
            headers={"Cookie": "WIKIDOT_SESSION_ID=abc;"},
        )

        RequestUtil.request(mock_client, "GET", [url])

        assert "Cookie" not in httpx_mock.get_requests()[0].headers

    def test_get_rejects_redirect_from_credential_bearing_http_request_without_retry(self, httpx_mock):
        """平文Cookie付きGETのredirectは追従も成功扱いも再試行もしない"""
        url = "http://legacy-site.wikidot.com/test"
        httpx_mock.add_response(url=url, status_code=302, headers={"Location": "http://other.test/"})
        mock_client = _mock_client(
            config=AjaxModuleConnectorConfig(
                attempt_limit=3,
                retry_interval=0,
            ),
            headers={"Cookie": "WIKIDOT_SESSION_ID=abc;"},
        )

        with pytest.raises(WikidotTransportSecurityException, match="Redirect refused"):
            RequestUtil.request(mock_client, "GET", [url])

        assert len(httpx_mock.get_requests()) == 1

    def test_post_rejects_redirect_from_credential_bearing_http_request_without_retry(self, httpx_mock):
        """平文Cookie付きPOSTのredirectは追従も成功扱いも再試行もしない"""
        url = "http://legacy-site.wikidot.com/test"
        httpx_mock.add_response(url=url, method="POST", status_code=302, headers={"Location": "http://other.test/"})
        mock_client = _mock_client(
            config=AjaxModuleConnectorConfig(
                attempt_limit=3,
                retry_interval=0,
            ),
            headers={"Cookie": "WIKIDOT_SESSION_ID=abc;"},
        )

        with pytest.raises(WikidotTransportSecurityException, match="Redirect refused"):
            RequestUtil.request(mock_client, "POST", [url])

        assert len(httpx_mock.get_requests()) == 1

    @pytest.mark.parametrize(
        "url",
        [
            "https://test.wikidot.com.evil.test/test",
            "https://evilwikidot.com/test",
            "https://wikidot.com.evil.test/test",
        ],
    )
    def test_get_does_not_send_client_headers_to_lookalike_hosts(self, httpx_mock, url: str):
        """Wikidot風の別ホストにはCookieを送らない"""
        httpx_mock.add_response(url=url, status_code=200)
        mock_client = _mock_client(headers={"Cookie": "WIKIDOT_SESSION_ID=abc;"})

        RequestUtil.request(mock_client, "GET", [url])

        assert "Cookie" not in httpx_mock.get_requests()[0].headers

    def test_get_retry_on_5xx(self, httpx_mock):
        """GET 5xxエラー後リトライ成功"""
        httpx_mock.add_response(url="https://example.com/test", status_code=500)
        httpx_mock.add_response(url="https://example.com/test", status_code=200)

        mock_client = _mock_client()

        results = RequestUtil.request(
            mock_client,
            "GET",
            ["https://example.com/test"],
        )

        assert len(results) == 1
        assert _assert_response(results[0]).status_code == 200

    def test_get_retry_on_429_honors_retry_after(self, httpx_mock, monkeypatch):
        sleeps = []

        async def fake_sleep(delay):
            sleeps.append(delay)

        monkeypatch.setattr("wikidot.util.requestutil.asyncio.sleep", fake_sleep)
        httpx_mock.add_response(url="https://example.com/test", status_code=429, headers={"Retry-After": "3"})
        httpx_mock.add_response(url="https://example.com/test", status_code=200)
        mock_client = _mock_client()

        results = RequestUtil.request(mock_client, "GET", ["https://example.com/test"])

        assert len(results) == 1
        assert _assert_response(results[0]).status_code == 200
        assert sleeps == [3.0]

    def test_get_no_retry_on_4xx(self, httpx_mock):
        """GET 4xxエラーはリトライしない"""
        httpx_mock.add_response(url="https://example.com/test", status_code=404)

        mock_client = _mock_client()

        with pytest.raises(httpx.HTTPStatusError) as exc_info:
            RequestUtil.request(
                mock_client,
                "GET",
                ["https://example.com/test"],
            )

        assert exc_info.value.response.status_code == 404

    def test_get_return_exceptions(self, httpx_mock):
        """return_exceptions=Trueで例外を返す"""
        httpx_mock.add_response(url="https://example.com/test", status_code=404)

        mock_client = _mock_client()

        results = RequestUtil.request(
            mock_client,
            "GET",
            ["https://example.com/test"],
            return_exceptions=True,
        )

        assert len(results) == 1
        assert isinstance(results[0], httpx.HTTPStatusError)

    def test_get_retry_on_timeout(self, httpx_mock):
        """GETタイムアウト後リトライ成功"""
        httpx_mock.add_exception(httpx.TimeoutException("Timeout"))
        httpx_mock.add_response(url="https://example.com/test", status_code=200)

        mock_client = _mock_client()

        results = RequestUtil.request(
            mock_client,
            "GET",
            ["https://example.com/test"],
        )

        assert len(results) == 1
        assert _assert_response(results[0]).status_code == 200

    def test_get_max_retries_exceeded_on_5xx(self, httpx_mock):
        httpx_mock.add_response(url="https://example.com/test", status_code=500)
        httpx_mock.add_response(url="https://example.com/test", status_code=500)
        mock_client = _mock_client(config=AjaxModuleConnectorConfig(attempt_limit=2, retry_interval=0.01))

        with pytest.raises(httpx.HTTPStatusError) as exc_info:
            RequestUtil.request(mock_client, "GET", ["https://example.com/test"])

        assert exc_info.value.response.status_code == 500

    def test_get_max_retries_exceeded_on_timeout(self, httpx_mock):
        httpx_mock.add_exception(httpx.TimeoutException("Timeout"))
        httpx_mock.add_exception(httpx.TimeoutException("Timeout"))
        mock_client = _mock_client(config=AjaxModuleConnectorConfig(attempt_limit=2, retry_interval=0.01))

        with pytest.raises(httpx.TimeoutException):
            RequestUtil.request(mock_client, "GET", ["https://example.com/test"])

    def test_get_return_exceptions_normalizes_base_exception(self, monkeypatch):
        class NonExceptionFailure(BaseException):
            pass

        class FakeAsyncClient:
            def __init__(self, *, timeout, follow_redirects, trust_env):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return None

            async def get(self, url, *, headers=None):
                raise NonExceptionFailure("stop")

        monkeypatch.setattr("wikidot.util.requestutil.httpx.AsyncClient", FakeAsyncClient)
        mock_client = _mock_client(config=AjaxModuleConnectorConfig(attempt_limit=1, retry_interval=0.01))

        results = RequestUtil.request(mock_client, "GET", ["https://example.com/test"], return_exceptions=True)

        assert len(results) == 1
        assert isinstance(results[0], Exception)
        assert str(results[0]) == "stop"


class TestRequestUtilPost:
    """RequestUtil.request POSTメソッドのテスト"""

    def test_post_success(self, httpx_mock):
        """POST成功"""
        httpx_mock.add_response(url="https://example.com/test", status_code=200, method="POST")

        mock_client = _mock_client()

        results = RequestUtil.request(
            mock_client,
            "POST",
            ["https://example.com/test"],
        )

        assert len(results) == 1
        assert _assert_response(results[0]).status_code == 200

    def test_post_sends_client_headers(self, httpx_mock):
        """Wikidot宛てPOST時にクライアントのCookieヘッダを送る"""
        httpx_mock.add_response(url="https://test.wikidot.com/test", status_code=200, method="POST")

        mock_client = _mock_client(headers={"Cookie": "WIKIDOT_SESSION_ID=abc;"})

        RequestUtil.request(mock_client, "POST", ["https://test.wikidot.com/test"])

        assert httpx_mock.get_requests()[0].headers["Cookie"] == "WIKIDOT_SESSION_ID=abc;"

    def test_post_sends_client_headers_to_root_wikidot_host_with_trailing_dot(self, httpx_mock):
        url = "https://wikidot.com./test"
        httpx_mock.add_response(url=url, status_code=200, method="POST")
        mock_client = _mock_client(headers={"Cookie": "WIKIDOT_SESSION_ID=abc;"})

        RequestUtil.request(mock_client, "POST", [url])

        assert httpx_mock.get_requests()[0].headers["Cookie"] == "WIKIDOT_SESSION_ID=abc;"

    def test_post_does_not_send_client_headers_to_non_wikidot(self, httpx_mock):
        """非Wikidot宛てPOSTではセッションCookieを送らない"""
        httpx_mock.add_response(url="https://example.com/test", status_code=200, method="POST")

        mock_client = _mock_client(headers={"Cookie": "WIKIDOT_SESSION_ID=abc;"})

        RequestUtil.request(mock_client, "POST", ["https://example.com/test"])

        assert "Cookie" not in httpx_mock.get_requests()[0].headers

    def test_post_sends_client_headers_to_http_wikidot_site(self, httpx_mock):
        """HTTP専用Wikidotサイトの直接POSTにセッションCookieを送る"""
        url = "http://legacy-site.wikidot.com/test"
        httpx_mock.add_response(url=url, status_code=200, method="POST")
        mock_client = _mock_client(
            headers={"Cookie": "WIKIDOT_SESSION_ID=abc;"},
        )

        RequestUtil.request(mock_client, "POST", [url])

        assert httpx_mock.get_requests()[0].headers["Cookie"] == "WIKIDOT_SESSION_ID=abc;"

    @pytest.mark.parametrize(
        "url",
        [
            "https://test.wikidot.com.evil.test/test",
            "https://evilwikidot.com/test",
            "https://wikidot.com.evil.test/test",
        ],
    )
    def test_post_does_not_send_client_headers_to_lookalike_hosts(self, httpx_mock, url: str):
        """Wikidot風の別ホストにはCookieを送らない"""
        httpx_mock.add_response(url=url, status_code=200, method="POST")
        mock_client = _mock_client(headers={"Cookie": "WIKIDOT_SESSION_ID=abc;"})

        RequestUtil.request(mock_client, "POST", [url])

        assert "Cookie" not in httpx_mock.get_requests()[0].headers

    def test_post_retry_on_5xx(self, httpx_mock):
        """POST 5xxエラー後リトライ成功"""
        httpx_mock.add_response(url="https://example.com/test", status_code=500, method="POST")
        httpx_mock.add_response(url="https://example.com/test", status_code=200, method="POST")

        mock_client = _mock_client()

        results = RequestUtil.request(
            mock_client,
            "POST",
            ["https://example.com/test"],
        )

        assert len(results) == 1
        assert _assert_response(results[0]).status_code == 200

    def test_post_no_retry_on_4xx(self, httpx_mock):
        """POST 4xxエラーはリトライしない"""
        httpx_mock.add_response(url="https://example.com/test", status_code=400, method="POST")

        mock_client = _mock_client()

        with pytest.raises(httpx.HTTPStatusError) as exc_info:
            RequestUtil.request(
                mock_client,
                "POST",
                ["https://example.com/test"],
            )

        assert exc_info.value.response.status_code == 400

    def test_post_retry_on_timeout(self, httpx_mock):
        """POSTタイムアウト後リトライ成功"""
        httpx_mock.add_exception(httpx.TimeoutException("Timeout"), method="POST")
        httpx_mock.add_response(url="https://example.com/test", status_code=200, method="POST")

        mock_client = _mock_client()

        results = RequestUtil.request(
            mock_client,
            "POST",
            ["https://example.com/test"],
        )

        assert len(results) == 1
        assert _assert_response(results[0]).status_code == 200

    def test_post_max_retries_exceeded_on_5xx(self, httpx_mock):
        httpx_mock.add_response(url="https://example.com/test", status_code=500, method="POST")
        httpx_mock.add_response(url="https://example.com/test", status_code=500, method="POST")
        mock_client = _mock_client(config=AjaxModuleConnectorConfig(attempt_limit=2, retry_interval=0.01))

        with pytest.raises(httpx.HTTPStatusError) as exc_info:
            RequestUtil.request(mock_client, "POST", ["https://example.com/test"])

        assert exc_info.value.response.status_code == 500

    def test_post_max_retries_exceeded_on_timeout(self, httpx_mock):
        httpx_mock.add_exception(httpx.TimeoutException("Timeout"), method="POST")
        httpx_mock.add_exception(httpx.TimeoutException("Timeout"), method="POST")
        mock_client = _mock_client(config=AjaxModuleConnectorConfig(attempt_limit=2, retry_interval=0.01))

        with pytest.raises(httpx.TimeoutException):
            RequestUtil.request(mock_client, "POST", ["https://example.com/test"])

    def test_post_return_exceptions_normalizes_base_exception(self, monkeypatch):
        class NonExceptionFailure(BaseException):
            pass

        class FakeAsyncClient:
            def __init__(self, *, timeout, follow_redirects, trust_env):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return None

            async def post(self, url, *, headers=None):
                raise NonExceptionFailure("stop")

        monkeypatch.setattr("wikidot.util.requestutil.httpx.AsyncClient", FakeAsyncClient)
        mock_client = _mock_client(config=AjaxModuleConnectorConfig(attempt_limit=1, retry_interval=0.01))

        results = RequestUtil.request(mock_client, "POST", ["https://example.com/test"], return_exceptions=True)

        assert len(results) == 1
        assert isinstance(results[0], Exception)
        assert str(results[0]) == "stop"


class TestRequestUtilInvalidMethod:
    """無効なメソッドのテスト"""

    @pytest.mark.parametrize("method", [None, True, 1, object()])
    def test_rejects_non_string_method_before_url_handling(self, method: Any) -> None:
        """methodは大文字化する前に文字列として検証する"""
        client_without_config: Any = object()

        with pytest.raises(ValueError, match="method must be a string"):
            RequestUtil.request(client_without_config, method, [])

    def test_invalid_method_raises(self):
        """無効なメソッドでValueError"""
        mock_client = _mock_client()

        with pytest.raises(ValueError) as exc_info:
            RequestUtil.request(
                mock_client,
                "DELETE",
                ["https://example.com/test"],
            )

        assert "Invalid method" in str(exc_info.value)


class TestRequestUtilUrlValidation:
    """RequestUtil.requestのURL入力検証テスト"""

    @pytest.mark.parametrize("urls", [(), "https://example.com/test", {"url": "https://example.com/test"}, object()])
    def test_rejects_non_list_urls_before_client_config(self, urls: Any) -> None:
        """urlsは空判定やclient設定アクセスより前にlistとして検証する"""
        client_without_config: Any = object()

        with pytest.raises(ValueError, match="urls must be a list of strings"):
            RequestUtil.request(client_without_config, "GET", urls)

    @pytest.mark.parametrize("urls", [[123], [None], [True], [object()]])
    def test_rejects_non_string_url_entries_before_client_config(self, urls: Any) -> None:
        """urlsの各要素はclient設定アクセスより前に文字列として検証する"""
        client_without_config: Any = object()

        with pytest.raises(ValueError, match="urls must be a list of strings"):
            RequestUtil.request(client_without_config, "GET", urls)

    @pytest.mark.parametrize("url", ["", "not-a-url", "/relative/path", "ftp://example.com/test", "https://"])
    def test_rejects_malformed_url_strings_before_client_validation(self, url: str) -> None:
        """URL文字列はclient検証より前に絶対HTTP(S) URLとして検証する"""
        client_without_config: Any = object()

        with pytest.raises(ValueError, match=r"urls must be absolute HTTP\(S\) URLs"):
            RequestUtil.request(client_without_config, "GET", [url])
