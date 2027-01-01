"""AMCクライアントのユニットテスト"""

import copy
from email.utils import formatdate
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from pytest_httpx import HTTPXMock

from wikidot.common.exceptions import (
    AMCHttpStatusCodeException,
    ForbiddenException,
    FormErrorsException,
    NotFoundException,
    ResponseDataException,
    WikidotStatusCodeException,
    WikidotTransportSecurityException,
)
from wikidot.connector.ajax import (
    AjaxModuleConnectorClient,
    AjaxModuleConnectorConfig,
    AjaxRequestHeader,
)


class TestAjaxRequestHeader:
    """AjaxRequestHeaderのテスト"""

    def test_default_values(self) -> None:
        """デフォルト値が正しく設定される"""
        header = AjaxRequestHeader()

        assert header.content_type == "application/x-www-form-urlencoded; charset=UTF-8"
        assert header.user_agent == "WikidotPy"
        assert header.referer == "https://www.wikidot.com/"
        assert header.cookie == {"wikidot_token7": "123456"}
        assert isinstance(header.cookie["wikidot_token7"], str)

    def test_custom_values(self) -> None:
        """カスタム値が正しく設定される"""
        header = AjaxRequestHeader(
            content_type="text/plain; charset=UTF-8",
            user_agent="Custom Agent/1.0",
            referer="https://example.com/",
            cookie={"session": "abc123"},
        )

        assert header.content_type == "text/plain; charset=UTF-8"
        assert header.user_agent == "Custom Agent/1.0"
        assert header.referer == "https://example.com/"
        assert "session" in header.cookie
        assert "wikidot_token7" in header.cookie

    @pytest.mark.parametrize("field", ["content_type", "user_agent", "referer"])
    @pytest.mark.parametrize("value", ["bad\nvalue", "bad\rvalue"])
    def test_custom_header_values_reject_line_breaks(self, field: str, value: str) -> None:
        """通常ヘッダ値に改行が含まれる場合は拒否される"""
        kwargs: dict[str, Any] = {field: value}

        with pytest.raises(ValueError, match=f"{field} must not contain line breaks"):
            AjaxRequestHeader(**kwargs)

    @pytest.mark.parametrize("field", ["content_type", "user_agent", "referer"])
    def test_custom_header_values_reject_non_strings(self, field: str) -> None:
        """通常ヘッダ値は文字列だけを受け付ける"""
        kwargs: dict[str, Any] = {field: 123}

        with pytest.raises(TypeError, match=f"{field} must be str"):
            AjaxRequestHeader(**kwargs)

    @pytest.mark.parametrize("name", ["", " ", "bad name", "bad=name", "bad;name", "bad\nname"])
    def test_custom_cookie_rejects_invalid_cookie_names(self, name: str) -> None:
        """初期Cookie名が不正な場合は拒否される"""
        with pytest.raises(ValueError, match="cookie name must be a non-empty string without whitespace, '=' or ';'"):
            AjaxRequestHeader(cookie={name: "value"})

    @pytest.mark.parametrize("value", ["bad value", "bad;value", "bad\nvalue", "bad\rvalue", "bad\tvalue"])
    def test_custom_cookie_rejects_invalid_cookie_values(self, value: str) -> None:
        """初期Cookie値がヘッダ構文を壊す場合は拒否される"""
        with pytest.raises(ValueError, match="cookie value must serialize without whitespace or ';'"):
            AjaxRequestHeader(cookie={"session": value})

    @pytest.mark.parametrize("cookie", [[], "cookie", True, object()])
    def test_custom_cookie_rejects_non_dict_cookie_container(self, cookie: Any) -> None:
        """初期Cookieコンテナは辞書だけを受け付ける"""
        with pytest.raises(ValueError, match="cookie must be a dictionary"):
            AjaxRequestHeader(cookie=cookie)

    def test_set_cookie(self) -> None:
        """Cookieを追加できる"""
        header = AjaxRequestHeader()
        header.set_cookie("new_cookie", "value")

        assert header.cookie["new_cookie"] == "value"

    def test_set_cookie_coerces_integer_and_preserves_equals_values(self) -> None:
        """数値トークン値は文字列へ正規化され、=を含む不透明な値は保持される"""
        header = AjaxRequestHeader()

        header.set_cookie("wikidot_token7", 987654)
        header.set_cookie("session", "abc=def")

        assert header.cookie["wikidot_token7"] == "987654"
        assert header.cookie["session"] == "abc=def"
        assert "wikidot_token7=987654" in header.get_header()["Cookie"]
        assert "session=abc=def" in header.get_header()["Cookie"]

    def test_cookie_dict_is_directly_accepted_by_httpx(self) -> None:
        """header.cookieはそのままhttpxのcookies引数へ渡せる文字列辞書である"""
        header = AjaxRequestHeader(cookie={"session": "abc123", "numeric": 42})

        cookies = httpx.Cookies(header.cookie)
        request = httpx.Request("GET", "https://www.wikidot.com/", cookies=header.cookie)

        assert cookies.get("wikidot_token7") == "123456"
        assert cookies.get("session") == "abc123"
        assert cookies.get("numeric") == "42"
        assert "wikidot_token7=123456" in request.headers["cookie"]

    @pytest.mark.parametrize("name", ["", " ", "bad name", "bad=name", "bad;name", "bad\nname"])
    def test_set_cookie_rejects_invalid_cookie_names_without_mutating_header(self, name: str) -> None:
        """不正なCookie名はヘッダ状態を変更する前に拒否される"""
        header = AjaxRequestHeader()
        before = copy.deepcopy(header.cookie)

        with pytest.raises(ValueError, match="cookie name must be a non-empty string without whitespace, '=' or ';'"):
            header.set_cookie(name, "value")

        assert header.cookie == before

    @pytest.mark.parametrize("value", ["bad value", "bad;value", "bad\nvalue", "bad\rvalue", "bad\tvalue"])
    def test_set_cookie_rejects_invalid_cookie_values_without_mutating_header(self, value: str) -> None:
        """不正なCookie値はヘッダ状態を変更する前に拒否される"""
        header = AjaxRequestHeader()
        before = copy.deepcopy(header.cookie)

        with pytest.raises(ValueError, match="cookie value must serialize without whitespace or ';'"):
            header.set_cookie("session", value)

        assert header.cookie == before

    def test_set_cookie_rejects_non_string_cookie_name(self) -> None:
        """Cookie名は文字列だけを受け付ける"""
        header = AjaxRequestHeader()
        invalid_name: Any = 123

        with pytest.raises(TypeError, match="cookie name must be str"):
            header.set_cookie(invalid_name, "value")

    def test_delete_cookie(self) -> None:
        """Cookieを削除できる"""
        header = AjaxRequestHeader(cookie={"to_delete": "value"})
        header.delete_cookie("to_delete")

        assert "to_delete" not in header.cookie

    @pytest.mark.parametrize("name", ["", "bad\nname"])
    def test_delete_cookie_rejects_invalid_cookie_names(self, name: str) -> None:
        """不正なCookie名は削除操作でも拒否される"""
        header = AjaxRequestHeader()

        with pytest.raises(ValueError, match="cookie name must be a non-empty string without whitespace, '=' or ';'"):
            header.delete_cookie(name)

    def test_delete_missing_cookie_is_noop(self) -> None:
        """存在しないCookie削除は例外にしない"""
        header = AjaxRequestHeader()

        header.delete_cookie("missing")

        assert header.cookie == {"wikidot_token7": "123456"}

    def test_get_header(self) -> None:
        """HTTPヘッダ辞書を取得できる"""
        header = AjaxRequestHeader()
        result = header.get_header()

        assert "Content-Type" in result
        assert "User-Agent" in result
        assert "Referer" in result
        assert "Cookie" in result
        assert "wikidot_token7=123456" in result["Cookie"]

    @pytest.mark.parametrize("field", ["content_type", "user_agent", "referer"])
    @pytest.mark.parametrize("value", ["bad\nvalue", "bad\rvalue"])
    def test_get_header_rejects_mutated_header_line_breaks(self, field: str, value: str) -> None:
        """直接変更された通常ヘッダ値もシリアライズ前に検証する"""
        header = AjaxRequestHeader()
        setattr(header, field, value)

        with pytest.raises(ValueError, match=f"{field} must not contain line breaks"):
            header.get_header()

    @pytest.mark.parametrize("field", ["content_type", "user_agent", "referer"])
    def test_get_header_rejects_mutated_non_string_header_values(self, field: str) -> None:
        """直接変更された通常ヘッダ値も文字列だけを受け付ける"""
        header = AjaxRequestHeader()
        setattr(header, field, 123)

        with pytest.raises(TypeError, match=f"{field} must be str"):
            header.get_header()

    @pytest.mark.parametrize("cookie", [None, [], "cookie", True, object()])
    def test_get_header_rejects_mutated_non_dict_cookie_state(self, cookie: Any) -> None:
        """直接変更されたCookie状態も辞書だけを受け付ける"""
        header = AjaxRequestHeader()
        header.cookie = cookie

        with pytest.raises(ValueError, match="cookie must be a dictionary"):
            header.get_header()

    @pytest.mark.parametrize("name", ["", " ", "bad name", "bad=name", "bad;name", "bad\nname"])
    def test_get_header_rejects_mutated_cookie_names(self, name: str) -> None:
        """直接変更されたCookie名もシリアライズ前に検証する"""
        header = AjaxRequestHeader()
        header.cookie[name] = "value"

        with pytest.raises(ValueError, match="cookie name must be a non-empty string without whitespace, '=' or ';'"):
            header.get_header()

    def test_get_header_rejects_mutated_non_string_cookie_name(self) -> None:
        """直接変更されたCookie名も文字列だけを受け付ける"""
        header = AjaxRequestHeader()
        invalid_name: Any = 123
        header.cookie[invalid_name] = "value"

        with pytest.raises(TypeError, match="cookie name must be str"):
            header.get_header()

    @pytest.mark.parametrize("value", ["bad value", "bad;value", "bad\nvalue", "bad\rvalue", "bad\tvalue"])
    def test_get_header_rejects_mutated_cookie_values(self, value: str) -> None:
        """直接変更されたCookie値もシリアライズ前に検証する"""
        header = AjaxRequestHeader()
        header.cookie["session"] = value

        with pytest.raises(ValueError, match="cookie value must serialize without whitespace or ';'"):
            header.get_header()


class TestAjaxModuleConnectorConfig:
    """AjaxModuleConnectorConfigのテスト"""

    def test_default_values(self) -> None:
        """デフォルト値が正しく設定される"""
        config = AjaxModuleConnectorConfig()

        assert config.request_timeout == 20
        assert config.attempt_limit == 5
        assert config.retry_interval == 1.0
        assert config.max_backoff == 60.0
        assert config.backoff_factor == 2.0
        assert config.semaphore_limit == 10
        assert config.retry_batch_size == 50
        assert config.retry_max_retries == 3
        assert config.allow_insecure_session_transport_for is None

    def test_custom_values(self) -> None:
        """カスタム値が正しく設定される"""
        config = AjaxModuleConnectorConfig(
            request_timeout=30,
            attempt_limit=5,
            retry_interval=2.0,
            max_backoff=120.0,
            backoff_factor=3.0,
            semaphore_limit=20,
            retry_batch_size=25,
            retry_max_retries=7,
            allow_insecure_session_transport_for="legacy-site",
        )

        assert config.request_timeout == 30
        assert config.attempt_limit == 5
        assert config.retry_interval == 2.0
        assert config.max_backoff == 120.0
        assert config.backoff_factor == 3.0
        assert config.semaphore_limit == 20
        assert config.retry_batch_size == 25
        assert config.retry_max_retries == 7
        assert config.allow_insecure_session_transport_for == "legacy-site"

    def test_custom_local_base_url_is_normalized(self) -> None:
        """明示されたローカルベースURLは末尾スラッシュなしで保持される"""
        config = AjaxModuleConnectorConfig(local_base_url="http://127.0.0.1:4173/")

        assert config.local_base_url == "http://127.0.0.1:4173"

    @pytest.mark.parametrize(
        "request_timeout", [None, True, False, "1", 0, -0.1, float("nan"), float("inf"), -float("inf")]
    )
    def test_rejects_invalid_request_timeout(self, request_timeout: Any) -> None:
        """request_timeoutは構築時に正の数値として検証する"""
        with pytest.raises(ValueError, match="request_timeout must be a positive number"):
            AjaxModuleConnectorConfig(request_timeout=request_timeout)

    @pytest.mark.parametrize("field", ["attempt_limit", "semaphore_limit", "retry_batch_size"])
    @pytest.mark.parametrize("value", [None, True, False, "1", 0, -1, 1.5])
    def test_rejects_invalid_positive_integer_fields(self, field: str, value: Any) -> None:
        """正の整数設定は構築時に検証する"""
        with pytest.raises(ValueError, match=rf"{field} must be a positive integer"):
            AjaxModuleConnectorConfig(**{field: value})

    @pytest.mark.parametrize("field", ["retry_interval", "max_backoff", "backoff_factor"])
    @pytest.mark.parametrize("value", [None, True, False, "1", -0.1, float("nan"), float("inf"), -float("inf")])
    def test_rejects_invalid_non_negative_number_fields(self, field: str, value: Any) -> None:
        """非負の数値設定は構築時に検証する"""
        with pytest.raises(ValueError, match=rf"{field} must be a non-negative number"):
            AjaxModuleConnectorConfig(**{field: value})

    @pytest.mark.parametrize("retry_max_retries", [None, True, False, "1", -1, 1.5])
    def test_rejects_invalid_retry_max_retries(self, retry_max_retries: Any) -> None:
        """retry_max_retriesは構築時に非負の整数として検証する"""
        with pytest.raises(ValueError, match="retry_max_retries must be a non-negative integer"):
            AjaxModuleConnectorConfig(retry_max_retries=retry_max_retries)

    @pytest.mark.parametrize("value", [False, True, 0, 1, "", "UPPERCASE", "other.wikidot.com", object()])
    def test_rejects_invalid_allow_insecure_session_transport_site(self, value: Any) -> None:
        """平文セッション許可は有効な単一サイトUNIX名だけを受け付ける"""
        with pytest.raises(ValueError, match="allow_insecure_session_transport_for must be"):
            AjaxModuleConnectorConfig(allow_insecure_session_transport_for=value)

    def test_accepts_callable_hooks(self) -> None:
        before_request = lambda: None  # noqa: E731
        on_retry = lambda retry_count, status_code, delay: None  # noqa: E731

        config = AjaxModuleConnectorConfig(before_request=before_request, on_retry=on_retry)

        assert config.before_request is before_request
        assert config.on_retry is on_retry

    @pytest.mark.parametrize("field", ["before_request", "on_retry"])
    @pytest.mark.parametrize("value", [True, False, 0, 1, "hook", object()])
    def test_rejects_non_callable_hooks(self, field: str, value: Any) -> None:
        with pytest.raises(ValueError, match=rf"{field} must be callable or None"):
            AjaxModuleConnectorConfig(**{field: value})


class TestAjaxModuleConnectorClientInit:
    """AjaxModuleConnectorClient初期化のテスト"""

    def test_www_is_always_ssl(self, httpx_mock: HTTPXMock) -> None:
        """wwwサイトは常にSSL対応"""
        client = AjaxModuleConnectorClient(site_name="www")

        assert client.ssl_supported is True
        assert client.site_name == "www"

    def test_non_www_site_uses_https_probe(self, httpx_mock: HTTPXMock) -> None:
        """non-wwwサイトはHTTPSだけで存在確認する"""
        httpx_mock.add_response(
            url="https://test-site.wikidot.com",
            status_code=200,
        )

        client = AjaxModuleConnectorClient(site_name="test-site")

        assert client.ssl_supported is True
        assert str(httpx_mock.get_requests()[0].url) == "https://test-site.wikidot.com"

    def test_non_www_site_does_not_downgrade_without_redirect(self, httpx_mock: HTTPXMock) -> None:
        """HTTPSリダイレクトがないレスポンスでもHTTPへ降格しない"""
        httpx_mock.add_response(
            url="https://test-site.wikidot.com",
            status_code=200,
        )

        client = AjaxModuleConnectorClient(site_name="test-site")

        assert client.ssl_supported is True

    def test_non_www_site_records_same_site_http_redirect(self, httpx_mock: HTTPXMock) -> None:
        """HTTPSから同一WikidotサイトのHTTPへ戻る場合はSSL非対応として記録する"""
        httpx_mock.add_response(
            url="https://test-site.wikidot.com",
            status_code=301,
            headers={"Location": "http://test-site.wikidot.com/"},
        )

        client = AjaxModuleConnectorClient(site_name="test-site")

        assert client.ssl_supported is False

    @pytest.mark.parametrize("location", ["https://test-site.wikidot.com/", "/canonical-path"])
    def test_non_www_site_accepts_same_site_https_redirect(
        self,
        httpx_mock: HTTPXMock,
        location: str,
    ) -> None:
        """同一ホストのHTTPSリダイレクトはSSL対応として記録する"""
        httpx_mock.add_response(
            url="https://test-site.wikidot.com",
            status_code=301,
            headers={"Location": location},
        )

        client = AjaxModuleConnectorClient(site_name="test-site")

        assert client.ssl_supported is True

    @pytest.mark.parametrize(
        "location",
        [
            "http://other-site.wikidot.com/",
            "https://test-site.wikidot.com:444/",
            "https://test-site.wikidot.com:bad/",
            "ftp://test-site.wikidot.com/",
        ],
    )
    def test_non_www_site_rejects_ambiguous_or_cross_host_redirect(
        self,
        httpx_mock: HTTPXMock,
        location: str,
    ) -> None:
        """異なるホスト、ポート、方式へのリダイレクトは安全側に失敗する"""
        httpx_mock.add_response(
            url="https://test-site.wikidot.com",
            status_code=301,
            headers={"Location": location},
        )
        config = AjaxModuleConnectorConfig(attempt_limit=1, retry_interval=0)

        with pytest.raises(WikidotTransportSecurityException, match="safe transport"):
            AjaxModuleConnectorClient(site_name="test-site", config=config)

    @pytest.mark.parametrize("status_code", [300, 304, 403, 500])
    def test_non_www_site_fails_closed_when_transport_capability_is_unknown(
        self,
        httpx_mock: HTTPXMock,
        status_code: int,
    ) -> None:
        """分類不能な応答をHTTPS対応と推測しない"""
        httpx_mock.add_response(url="https://test-site.wikidot.com", status_code=status_code)
        config = AjaxModuleConnectorConfig(attempt_limit=1, retry_interval=0)

        with pytest.raises(WikidotTransportSecurityException, match="safe transport"):
            AjaxModuleConnectorClient(site_name="test-site", config=config)

    def test_non_www_site_wraps_malformed_redirect_location(self, httpx_mock: HTTPXMock) -> None:
        """HTTP層を越えた不正Locationも安定したtransport policy例外に変換する"""
        response = httpx.Response(
            301,
            headers={"Location": "https://test-site.wikidot.com:bad/"},
            request=httpx.Request("GET", "https://test-site.wikidot.com"),
        )

        with (
            patch("wikidot.connector.ajax.sync_get_with_retry", return_value=response),
            pytest.raises(WikidotTransportSecurityException, match="safe transport"),
        ):
            AjaxModuleConnectorClient(site_name="test-site")

        assert httpx_mock.get_requests() == []

    def test_site_with_308_ssl_redirect(self, httpx_mock: HTTPXMock) -> None:
        """308リダイレクト(https)があるサイトはSSL対応"""
        httpx_mock.add_response(
            url="https://test-site.wikidot.com",
            status_code=308,
            headers={"Location": "https://test-site.wikidot.com"},
        )

        client = AjaxModuleConnectorClient(site_name="test-site")

        assert client.ssl_supported is True

    def test_site_with_308_http_redirect(self, httpx_mock: HTTPXMock) -> None:
        """308リダイレクトでもLocationがhttpsでなければSSL非対応"""
        httpx_mock.add_response(
            url="https://test-site.wikidot.com",
            status_code=308,
            headers={"Location": "http://test-site.wikidot.com"},
        )

        client = AjaxModuleConnectorClient(site_name="test-site")

        assert client.ssl_supported is False

    def test_connector_probe_passes_config_hooks_to_sync_get(self, httpx_mock: HTTPXMock) -> None:
        httpx_mock.add_response(url="https://test-site.wikidot.com", status_code=500)
        httpx_mock.add_response(url="https://test-site.wikidot.com", status_code=200)
        before_calls: list[str] = []
        retry_calls: list[tuple[int, int | None, float]] = []
        config = AjaxModuleConnectorConfig(
            attempt_limit=3,
            retry_interval=0,
            before_request=lambda: before_calls.append("before"),
            on_retry=lambda retry_count, status_code, delay: retry_calls.append((retry_count, status_code, delay)),
        )

        with patch("wikidot.util.http.time.sleep") as mock_sleep:
            client = AjaxModuleConnectorClient(site_name="test-site", config=config)

        assert client.ssl_supported is True
        assert before_calls == ["before", "before"]
        assert retry_calls == [(1, 500, 0.0)]
        mock_sleep.assert_called_once_with(0.0)

    def test_site_not_found(self, httpx_mock: HTTPXMock) -> None:
        """存在しないサイトはNotFoundException"""
        httpx_mock.add_response(
            url="https://nonexistent.wikidot.com",
            status_code=404,
        )

        with pytest.raises(NotFoundException):
            AjaxModuleConnectorClient(site_name="nonexistent")

    def test_private_site_404_with_matching_identity_is_recognized(self, httpx_mock: HTTPXMock) -> None:
        """Privateサイトの404応答でも一致するWIKIREQUEST情報があれば存在かつSSL対応と判定する"""
        html = """
        <html>
        <head><title>Private Site</title></head>
        <body>
        <script>
            WIKIREQUEST.info.siteId = 5301522;
            WIKIREQUEST.info.siteUnixName = "private-site";
            WIKIREQUEST.info.domain = "private-site.wikidot.com";
            WIKIREQUEST.info.requestPageName = "system:join";
        </script>
        </body>
        </html>
        """
        httpx_mock.add_response(
            url="https://private-site.wikidot.com",
            status_code=404,
            text=html,
        )

        client = AjaxModuleConnectorClient(site_name="private-site")

        assert client.ssl_supported is True

    def test_404_with_different_site_identity_raises_not_found(self, httpx_mock: HTTPXMock) -> None:
        """別サイトの識別情報を含む404はNotFoundException"""
        html = """
        <html>
        <head><title>Different Site</title></head>
        <body>
        <script>
            WIKIREQUEST.info.siteId = 123456;
            WIKIREQUEST.info.siteUnixName = "different-site";
        </script>
        </body>
        </html>
        """
        httpx_mock.add_response(
            url="https://requested-site.wikidot.com",
            status_code=404,
            text=html,
        )

        with pytest.raises(NotFoundException):
            AjaxModuleConnectorClient(site_name="requested-site")

    def test_404_with_malformed_site_id_raises_not_found(self, httpx_mock: HTTPXMock) -> None:
        """siteIdが数値でない404はNotFoundException"""
        html = """
        <html>
        <head><title>Broken Site</title></head>
        <body>
        <script>
            WIKIREQUEST.info.siteId = invalid;
            WIKIREQUEST.info.siteUnixName = "private-site";
        </script>
        </body>
        </html>
        """
        httpx_mock.add_response(
            url="https://private-site.wikidot.com",
            status_code=404,
            text=html,
        )

        with pytest.raises(NotFoundException):
            AjaxModuleConnectorClient(site_name="private-site")

    def test_invalid_site_name_rejected_before_request(self, httpx_mock: HTTPXMock) -> None:
        """ホストを逸脱し得るsite_nameはリクエスト前に拒否する"""
        with pytest.raises(ValueError, match="Invalid Wikidot site UNIX name"):
            AjaxModuleConnectorClient(site_name="127.0.0.1:8000#")

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize("config", [object(), {}, "config", True])
    def test_invalid_config_object_rejected_before_header_setup(
        self,
        httpx_mock: HTTPXMock,
        config: Any,
    ) -> None:
        """AMC設定オブジェクトは初期化副作用の前に型検証する"""
        with (
            patch("wikidot.connector.ajax.AjaxRequestHeader") as mock_header,
            pytest.raises(ValueError, match="config must be AjaxModuleConnectorConfig"),
        ):
            AjaxModuleConnectorClient(site_name="www", config=config)

        mock_header.assert_not_called()
        assert httpx_mock.get_requests() == []


class TestAjaxModuleConnectorClientRequest:
    """AjaxModuleConnectorClient.requestのテスト"""

    def test_successful_request(self, httpx_mock: HTTPXMock) -> None:
        """成功するAMCリクエスト"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": "<div>test</div>", "CURRENT_TIMESTAMP": 1234567890},
        )

        client = AjaxModuleConnectorClient(site_name="www")
        responses = client.request([{"moduleName": "TestModule"}])

        assert len(responses) == 1
        assert responses[0].json()["status"] == "ok"

    def test_request_invalid_override_site_name_rejected(self, httpx_mock: HTTPXMock) -> None:
        """request時のsite_name上書きもリクエスト前に検証する"""
        client = AjaxModuleConnectorClient(site_name="www")

        with pytest.raises(ValueError, match="Invalid Wikidot site UNIX name"):
            client.request([{"moduleName": "TestModule"}], site_name="127.0.0.1:8000#")

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize(
        ("site_ssl_supported", "request_url"),
        [
            ("true", "https://www.wikidot.com/ajax-module-connector.php"),
            ("false", "https://www.wikidot.com/ajax-module-connector.php"),
            (1, "https://www.wikidot.com/ajax-module-connector.php"),
            (0, "http://www.wikidot.com/ajax-module-connector.php"),
            (object(), "https://www.wikidot.com/ajax-module-connector.php"),
        ],
    )
    def test_request_rejects_non_bool_site_ssl_supported_before_request(
        self,
        httpx_mock: HTTPXMock,
        site_ssl_supported: Any,
        request_url: str,
    ) -> None:
        """site_ssl_supported上書きは真偽値だけを受け付ける"""
        httpx_mock.add_response(
            url=request_url,
            json={"status": "ok", "body": ""},
            is_optional=True,
        )
        client = AjaxModuleConnectorClient(site_name="www")

        with pytest.raises(ValueError, match="site_ssl_supported must be a boolean"):
            client.request(
                [{"moduleName": "TestModule"}],
                site_ssl_supported=site_ssl_supported,
            )

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize(
        ("site_ssl_supported", "request_url"),
        [
            (True, "https://www.wikidot.com/ajax-module-connector.php"),
            (False, "http://www.wikidot.com/ajax-module-connector.php"),
        ],
    )
    def test_request_accepts_bool_site_ssl_supported_override(
        self,
        httpx_mock: HTTPXMock,
        site_ssl_supported: bool,
        request_url: str,
    ) -> None:
        """真偽値のsite_ssl_supported上書きはURLスキームとして使われる"""
        httpx_mock.add_response(
            url=request_url,
            json={"status": "ok", "body": ""},
        )
        client = AjaxModuleConnectorClient(site_name="www")

        responses = client.request(
            [{"moduleName": "TestModule"}],
            site_ssl_supported=site_ssl_supported,
        )

        assert len(responses) == 1
        assert str(httpx_mock.get_requests()[0].url) == request_url

    def test_authenticated_request_rejects_http_without_explicit_opt_in(
        self,
        httpx_mock: HTTPXMock,
    ) -> None:
        """セッションCookieを平文送信する要求は通信前に拒否する"""
        client = AjaxModuleConnectorClient(site_name="www")
        client.header.set_cookie("WIKIDOT_SESSION_ID", "secret-session")

        with pytest.raises(WikidotTransportSecurityException, match="allow_insecure_session_transport_for"):
            client.request(
                [{"moduleName": "TestModule"}],
                site_ssl_supported=False,
            )

        assert httpx_mock.get_requests() == []

    def test_authenticated_request_uses_https_without_insecure_opt_in(self, httpx_mock: HTTPXMock) -> None:
        """SSL対応サイトの認証要求は既定のままHTTPSを使う"""
        request_url = "https://www.wikidot.com/ajax-module-connector.php"
        httpx_mock.add_response(url=request_url, json={"status": "ok", "body": ""})
        client = AjaxModuleConnectorClient(site_name="www")
        client.header.set_cookie("WIKIDOT_SESSION_ID", "secret-session")

        responses = client.request([{"moduleName": "TestModule"}], site_ssl_supported=True)

        assert len(responses) == 1
        assert str(httpx_mock.get_requests()[0].url) == request_url

    def test_authenticated_request_allows_http_with_explicit_opt_in(self, httpx_mock: HTTPXMock) -> None:
        """明示的に許可した場合だけHTTP-only Wikidotへセッションを送る"""
        request_url = "http://test-site.wikidot.com/ajax-module-connector.php"
        httpx_mock.add_response(url=request_url, json={"status": "ok", "body": ""})
        config = AjaxModuleConnectorConfig(allow_insecure_session_transport_for="test-site")
        client = AjaxModuleConnectorClient(site_name="www", config=config)
        client.header.set_cookie("WIKIDOT_SESSION_ID", "secret-session")

        real_async_client = httpx.AsyncClient
        with patch("wikidot.connector.ajax.httpx.AsyncClient", side_effect=real_async_client) as async_client:
            responses = client.request(
                [{"moduleName": "TestModule"}],
                site_name="test-site",
                site_ssl_supported=False,
            )

        assert len(responses) == 1
        request = httpx_mock.get_requests()[0]
        assert str(request.url) == request_url
        assert "WIKIDOT_SESSION_ID=secret-session" in request.headers["Cookie"]
        assert async_client.call_args.kwargs == {"follow_redirects": False, "trust_env": False}

    def test_authenticated_http_authorization_is_exact_site_match(self, httpx_mock: HTTPXMock) -> None:
        """サイトAへの平文許可はサイトBへのセッション送信を許可しない"""
        config = AjaxModuleConnectorConfig(allow_insecure_session_transport_for="allowed-site")
        client = AjaxModuleConnectorClient(site_name="www", config=config)
        client.header.set_cookie("WIKIDOT_SESSION_ID", "secret-session")

        with pytest.raises(WikidotTransportSecurityException, match="Refusing to send"):
            client.request(
                [{"moduleName": "TestModule"}],
                site_name="other-site",
                site_ssl_supported=False,
                return_exceptions=True,
            )

        assert httpx_mock.get_requests() == []

    def test_request_rejects_mutated_insecure_session_option_before_request(self, httpx_mock: HTTPXMock) -> None:
        """構築後に壊された平文セッション設定も通信前に拒否する"""
        config = AjaxModuleConnectorConfig()
        mutable_config: Any = config
        mutable_config.allow_insecure_session_transport_for = "UPPERCASE"
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with pytest.raises(ValueError, match="allow_insecure_session_transport_for must be"):
            client.request([{"moduleName": "TestModule"}])

        assert httpx_mock.get_requests() == []

    def test_request_uses_explicit_local_base_url(self, httpx_mock: HTTPXMock) -> None:
        """明示されたローカルベースURLはwikidot.comホスト生成を置き換える"""
        httpx_mock.add_response(
            url="http://127.0.0.1:4173/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )
        config = AjaxModuleConnectorConfig(local_base_url="http://127.0.0.1:4173")
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        responses = client.request([{"moduleName": "TestModule"}])

        assert len(responses) == 1
        assert str(httpx_mock.get_requests()[0].url) == "http://127.0.0.1:4173/ajax-module-connector.php"

    def test_authenticated_request_preserves_http_loopback_override(self, httpx_mock: HTTPXMock) -> None:
        """loopback overrideは外部HTTP許可とは独立して既存挙動を保つ"""
        request_url = "http://127.0.0.1:4173/ajax-module-connector.php"
        httpx_mock.add_response(url=request_url, json={"status": "ok", "body": ""})
        config = AjaxModuleConnectorConfig(local_base_url="http://127.0.0.1:4173")
        client = AjaxModuleConnectorClient(site_name="www", config=config)
        client.header.set_cookie("WIKIDOT_SESSION_ID", "secret-session")

        real_async_client = httpx.AsyncClient
        with patch("wikidot.connector.ajax.httpx.AsyncClient", side_effect=real_async_client) as async_client:
            responses = client.request([{"moduleName": "TestModule"}])

        assert len(responses) == 1
        assert str(httpx_mock.get_requests()[0].url) == request_url
        assert async_client.call_args.kwargs == {"follow_redirects": False, "trust_env": False}

    @pytest.mark.parametrize(
        ("ssl_supported", "request_url"),
        [
            ("true", "https://www.wikidot.com/ajax-module-connector.php"),
            (1, "https://www.wikidot.com/ajax-module-connector.php"),
            (0, "http://www.wikidot.com/ajax-module-connector.php"),
        ],
    )
    def test_request_rejects_mutated_ssl_supported_before_request(
        self,
        httpx_mock: HTTPXMock,
        ssl_supported: Any,
        request_url: str,
    ) -> None:
        """直接置換されたSSL対応状態もリクエスト前に検証する"""
        httpx_mock.add_response(
            url=request_url,
            json={"status": "ok", "body": ""},
            is_optional=True,
        )
        client = AjaxModuleConnectorClient(site_name="www")
        client.ssl_supported = ssl_supported

        with pytest.raises(ValueError, match="site_ssl_supported must be a boolean"):
            client.request([{"moduleName": "TestModule"}])

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize("return_exceptions", [None, "false", 0, 1])
    def test_request_rejects_non_bool_return_exceptions_before_request(
        self,
        httpx_mock: HTTPXMock,
        return_exceptions: Any,
    ) -> None:
        """return_exceptionsは真偽値だけを受け付ける"""
        client = AjaxModuleConnectorClient(site_name="www")

        with pytest.raises(ValueError, match="return_exceptions must be a boolean"):
            client.request([], return_exceptions=return_exceptions)

        assert httpx_mock.get_requests() == []

    def test_request_rejects_non_dict_body_before_request(self, httpx_mock: HTTPXMock) -> None:
        """AMC request bodyは辞書だけを受け付ける"""
        client = AjaxModuleConnectorClient(site_name="www")
        bodies: Any = [123]

        with pytest.raises(ValueError, match=r"bodies\[0\] must be a dictionary"):
            client.request(bodies)

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize("bodies", [None, {"moduleName": "TestModule"}, ("not", "a", "list")])
    def test_request_rejects_non_list_bodies_before_request(
        self,
        httpx_mock: HTTPXMock,
        bodies: Any,
    ) -> None:
        """AMC request bodyバッチはlistだけを受け付ける"""
        client = AjaxModuleConnectorClient(site_name="www")

        with pytest.raises(ValueError, match="bodies must be a list of dictionaries"):
            client.request(bodies)

        assert httpx_mock.get_requests() == []

    def test_request_rejects_later_non_dict_body_before_any_request(self, httpx_mock: HTTPXMock) -> None:
        """不正なbodyがバッチ途中にあっても送信前にバッチ全体を拒否する"""
        client = AjaxModuleConnectorClient(site_name="www")
        bodies: Any = [{"moduleName": "ValidModule"}, 123]

        with pytest.raises(ValueError, match=r"bodies\[1\] must be a dictionary"):
            client.request(bodies)

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize("field", ["attempt_limit", "semaphore_limit"])
    @pytest.mark.parametrize("value", [None, True, "1", 0, -1, 1.5])
    def test_request_rejects_invalid_positive_integer_config_before_request(
        self,
        httpx_mock: HTTPXMock,
        field: str,
        value: Any,
    ) -> None:
        """AMC実行制御の整数設定はリクエスト前に検証する"""
        config = AjaxModuleConnectorConfig(retry_interval=0)
        setattr(config, field, value)
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with pytest.raises(ValueError, match=rf"{field} must be a positive integer"):
            client.request([{"moduleName": "TestModule"}])

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize("request_timeout", [None, True, "1", 0, -0.1, float("nan"), float("inf"), -float("inf")])
    def test_request_rejects_invalid_positive_timeout_config_before_request(
        self,
        httpx_mock: HTTPXMock,
        request_timeout: Any,
    ) -> None:
        """AMCのtimeout設定は正の数値だけを受け付ける"""
        config = AjaxModuleConnectorConfig(retry_interval=0)
        config.request_timeout = request_timeout
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with pytest.raises(ValueError, match="request_timeout must be a positive number"):
            client.request([{"moduleName": "TestModule"}])

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize("field", ["retry_interval", "max_backoff", "backoff_factor"])
    @pytest.mark.parametrize("value", [None, True, "1", -0.1, float("nan"), float("inf"), -float("inf")])
    def test_request_rejects_invalid_retry_number_config_before_request(
        self,
        httpx_mock: HTTPXMock,
        field: str,
        value: Any,
    ) -> None:
        """AMCのretry/backoff設定は非負の数値だけを受け付ける"""
        config = AjaxModuleConnectorConfig(retry_interval=0)
        setattr(config, field, value)
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with pytest.raises(ValueError, match=rf"{field} must be a non-negative number"):
            client.request([{"moduleName": "TestModule"}])

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize("config", [None, object(), {}, "config", True])
    def test_request_rejects_mutated_config_object_before_request(
        self,
        httpx_mock: HTTPXMock,
        config: Any,
    ) -> None:
        """直接置換されたAMC設定オブジェクトもリクエスト前に型検証する"""
        client = AjaxModuleConnectorClient(site_name="www")
        client.config = config

        with pytest.raises(ValueError, match="config must be AjaxModuleConnectorConfig"):
            client.request([{"moduleName": "TestModule"}])

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize("header", [None, object(), {}, "header", True])
    def test_request_rejects_mutated_header_object_before_request(
        self,
        httpx_mock: HTTPXMock,
        header: Any,
    ) -> None:
        """直接置換されたAMCヘッダオブジェクトもリクエスト前に型検証する"""
        client = AjaxModuleConnectorClient(site_name="www")
        client.header = header

        with pytest.raises(ValueError, match="header must be AjaxRequestHeader"):
            client.request([{"moduleName": "TestModule"}])

        assert httpx_mock.get_requests() == []

    def test_empty_request_batch_skips_header_validation_and_http(self, httpx_mock: HTTPXMock) -> None:
        client = AjaxModuleConnectorClient(site_name="www")
        bad_cookie: Any = None
        client.header.cookie = bad_cookie

        responses = client.request([])

        assert responses == ()
        assert httpx_mock.get_requests() == []

    def test_request_rejects_mutated_cookie_state_after_header_serialization(self, httpx_mock: HTTPXMock) -> None:
        client = AjaxModuleConnectorClient(site_name="www")
        client.header.get_header = lambda: {}
        bad_cookie: Any = None
        client.header.cookie = bad_cookie

        with pytest.raises(ValueError, match="cookie must be a dictionary"):
            client.request([{"moduleName": "TestModule"}])

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize(
        ("mutation", "expected"),
        [
            (("content_type", "bad\nvalue"), "content_type must not contain line breaks"),
            (("cookie", None), "cookie must be a dictionary"),
            (("cookie", {"bad name": "value"}), "cookie name must be a non-empty string"),
        ],
    )
    def test_request_rejects_mutated_header_state_before_returning_exceptions(
        self,
        httpx_mock: HTTPXMock,
        mutation: tuple[str, Any],
        expected: str,
    ) -> None:
        """return_exceptions=Trueでも壊れたヘッダ状態はローカル入力エラーとして扱う"""
        field, value = mutation
        client = AjaxModuleConnectorClient(site_name="www")
        setattr(client.header, field, value)

        with pytest.raises(ValueError, match=expected):
            client.request([{"moduleName": "TestModule"}], return_exceptions=True)

        assert httpx_mock.get_requests() == []

    def test_request_accepts_zero_backoff_controls(self, httpx_mock: HTTPXMock) -> None:
        """backoff関連の0設定は既存の即時リトライ用途として許可する"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )

        config = AjaxModuleConnectorConfig(retry_interval=0, max_backoff=0, backoff_factor=0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)
        responses = client.request([{"moduleName": "TestModule"}])

        assert len(responses) == 1
        assert responses[0].json()["status"] == "ok"

    def test_request_does_not_mutate_body(self, httpx_mock: HTTPXMock) -> None:
        """AMCトークン追加で呼び出し元のbodyを変更しない"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )

        body = {"moduleName": "TestModule"}
        client = AjaxModuleConnectorClient(site_name="www")
        client.request([body])

        assert body == {"moduleName": "TestModule"}
        assert b"wikidot_token7=123456" in httpx_mock.get_requests()[0].content

    def test_request_preserves_explicit_wikidot_token(self, httpx_mock: HTTPXMock) -> None:
        """呼び出し元が指定したwikidot_token7を上書きしない"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )

        body = {"moduleName": "TestModule", "wikidot_token7": 987654}
        client = AjaxModuleConnectorClient(site_name="www")
        client.request([body])

        assert body == {"moduleName": "TestModule", "wikidot_token7": 987654}
        assert b"wikidot_token7=987654" in httpx_mock.get_requests()[0].content
        assert b"wikidot_token7=123456" not in httpx_mock.get_requests()[0].content

    def test_request_uses_header_wikidot_token_by_default(self, httpx_mock: HTTPXMock) -> None:
        """body未指定時は現在のヘッダCookieのwikidot_token7を使う"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )

        client = AjaxModuleConnectorClient(site_name="www")
        client.header.set_cookie("wikidot_token7", 987654)
        client.request([{"moduleName": "TestModule"}])

        request = httpx_mock.get_requests()[0]
        assert "wikidot_token7=987654" in request.headers["Cookie"]
        assert b"wikidot_token7=987654" in request.content
        assert b"wikidot_token7=123456" not in request.content

    def test_multiple_requests(self, httpx_mock: HTTPXMock) -> None:
        """複数リクエストを並行処理"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": "1"},
        )
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": "2"},
        )

        client = AjaxModuleConnectorClient(site_name="www")
        responses = client.request(
            [
                {"moduleName": "Module1"},
                {"moduleName": "Module2"},
            ]
        )

        assert len(responses) == 2

    def test_retry_on_try_again(self, httpx_mock: HTTPXMock) -> None:
        """try_againでリトライ"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "try_again"},
        )
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )

        config = AjaxModuleConnectorConfig(retry_interval=0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)
        responses = client.request([{"moduleName": "Test"}])

        assert len(httpx_mock.get_requests()) == 2
        assert responses[0].json()["status"] == "ok"

    def test_retry_on_not_ok_for_read_module(self, httpx_mock: HTTPXMock) -> None:
        """読み取りmoduleの一時的なnot_okはリトライする"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "not_ok"},
        )
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )

        config = AjaxModuleConnectorConfig(retry_interval=0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)
        responses = client.request([{"moduleName": "forum/ForumViewThreadPostsModule"}])

        assert len(httpx_mock.get_requests()) == 2
        assert responses[0].json()["status"] == "ok"

    def test_not_ok_for_action_is_not_retried(self, httpx_mock: HTTPXMock) -> None:
        """副作用のあるactionのnot_okはリトライしない"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "not_ok"},
        )

        config = AjaxModuleConnectorConfig(attempt_limit=3, retry_interval=0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with pytest.raises(WikidotStatusCodeException) as exc_info:
            client.request([{"action": "WikiPageAction", "event": "save"}])

        assert exc_info.value.status_code == "not_ok"
        assert len(httpx_mock.get_requests()) == 1

    def test_no_permission_with_action_uses_action_and_event(self, httpx_mock: HTTPXMock) -> None:
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "no_permission"},
        )
        client = AjaxModuleConnectorClient(site_name="www")

        with pytest.raises(ForbiddenException) as exc_info:
            client.request([{"action": "WikiPageAction", "event": "save"}])

        assert "action: WikiPageAction/save" in str(exc_info.value)

    def test_no_permission_with_action_without_event_uses_empty_event(self, httpx_mock: HTTPXMock) -> None:
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "no_permission"},
        )
        client = AjaxModuleConnectorClient(site_name="www")

        with pytest.raises(ForbiddenException) as exc_info:
            client.request([{"action": "WikiPageAction"}])

        assert "action: WikiPageAction/" in str(exc_info.value)

    def test_no_permission_without_module_or_action_uses_unknown_target(self, httpx_mock: HTTPXMock) -> None:
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "no_permission"},
        )
        client = AjaxModuleConnectorClient(site_name="www")

        with pytest.raises(ForbiddenException) as exc_info:
            client.request([{}])

        assert "unknown" in str(exc_info.value)

    @pytest.mark.httpx_mock(can_send_already_matched_responses=True)
    def test_max_retry_exceeded(self, httpx_mock: HTTPXMock) -> None:
        """リトライ上限超過でWikidotStatusCodeException"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "try_again"},
        )

        config = AjaxModuleConnectorConfig(attempt_limit=2, retry_interval=0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with pytest.raises(WikidotStatusCodeException):
            client.request([{"moduleName": "Test"}])

    def test_try_again_max_retry_log_uses_merged_request_body(
        self, httpx_mock: HTTPXMock, caplog: pytest.LogCaptureFixture
    ) -> None:
        """try_again終端診断もmerged request bodyをマスクして記録する"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "try_again"},
        )

        caplog.set_level("ERROR")
        config = AjaxModuleConnectorConfig(attempt_limit=1, retry_interval=0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with pytest.raises(WikidotStatusCodeException):
            client.request([{"moduleName": "Test"}])

        assert "moduleName" in caplog.text
        assert "wikidot_token7" in caplog.text
        assert "***MASKED***" in caplog.text

    def test_no_permission_error(self, httpx_mock: HTTPXMock) -> None:
        """no_permissionでForbiddenException"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "no_permission"},
        )

        client = AjaxModuleConnectorClient(site_name="www")

        with pytest.raises(ForbiddenException):
            client.request([{"moduleName": "RestrictedModule"}])

    def test_other_error_status(self, httpx_mock: HTTPXMock) -> None:
        """その他のエラーステータスでWikidotStatusCodeException"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "some_error", "message": "Something went wrong"},
        )

        client = AjaxModuleConnectorClient(site_name="www")

        with pytest.raises(WikidotStatusCodeException):
            client.request([{"moduleName": "Test"}])

    def test_http_error_retry(self, httpx_mock: HTTPXMock) -> None:
        """HTTPエラーでリトライ"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            status_code=500,
        )
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )

        config = AjaxModuleConnectorConfig(retry_interval=0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)
        client.request([{"moduleName": "Test"}])

        assert len(httpx_mock.get_requests()) == 2

    def test_redirect_is_terminal_and_not_retried(self, httpx_mock: HTTPXMock) -> None:
        """AMCリダイレクトはCookie転送や再試行をせず即時拒否する"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            status_code=302,
            headers={"Location": "https://other.example/connector"},
        )
        config = AjaxModuleConnectorConfig(attempt_limit=5, retry_interval=0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with pytest.raises(WikidotTransportSecurityException, match="AMC redirect refused"):
            client.request([{"moduleName": "Test"}])

        assert len(httpx_mock.get_requests()) == 1

    @pytest.mark.httpx_mock(can_send_already_matched_responses=True)
    def test_http_error_max_retry(self, httpx_mock: HTTPXMock) -> None:
        """HTTPエラーでリトライ上限超過"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            status_code=500,
        )

        config = AjaxModuleConnectorConfig(attempt_limit=2, retry_interval=0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with pytest.raises(AMCHttpStatusCodeException):
            client.request([{"moduleName": "Test"}])

    def test_http_error_log_masks_user_content_fields(
        self, httpx_mock: HTTPXMock, caplog: pytest.LogCaptureFixture
    ) -> None:
        """HTTPエラー診断はユーザー作成内容のリクエスト値を露出しない"""
        private_fields = {
            "source": "PRIVATE_AMC_SOURCE_SHOULD_NOT_LEAK",
            "body": "PRIVATE_AMC_BODY_FIELD_SHOULD_NOT_LEAK",
            "text": "PRIVATE_AMC_TEXT_SHOULD_NOT_LEAK",
            "subject": "PRIVATE_AMC_SUBJECT_SHOULD_NOT_LEAK",
            "title": "PRIVATE_AMC_TITLE_SHOULD_NOT_LEAK",
            "comment": "PRIVATE_AMC_COMMENT_SHOULD_NOT_LEAK",
            "comments": "PRIVATE_AMC_COMMENTS_SHOULD_NOT_LEAK",
            "description": "PRIVATE_AMC_DESCRIPTION_SHOULD_NOT_LEAK",
        }
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            status_code=500,
        )

        caplog.set_level("ERROR")
        config = AjaxModuleConnectorConfig(attempt_limit=1, retry_interval=0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with pytest.raises(AMCHttpStatusCodeException):
            client.request(
                [
                    {
                        "moduleName": "Test",
                        "page_id": 123,
                        **private_fields,
                    }
                ]
            )

        for private_value in private_fields.values():
            assert private_value not in caplog.text
        assert "moduleName" in caplog.text
        assert "page_id" in caplog.text
        assert "***MASKED***" in caplog.text

    def test_retry_on_non_json_response(self, httpx_mock: HTTPXMock) -> None:
        """非JSONレスポンスでリトライ"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            text="",  # 空レスポンス（JSONパースエラー）
        )
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )

        config = AjaxModuleConnectorConfig(retry_interval=0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)
        responses = client.request([{"moduleName": "Test"}])

        assert len(httpx_mock.get_requests()) == 2
        assert responses[0].json()["status"] == "ok"

    @pytest.mark.httpx_mock(can_send_already_matched_responses=True)
    def test_non_json_response_max_retry(self, httpx_mock: HTTPXMock) -> None:
        """非JSONレスポンスでリトライ上限超過"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            text="not a json",
        )

        config = AjaxModuleConnectorConfig(attempt_limit=2, retry_interval=0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with pytest.raises(ResponseDataException):
            client.request([{"moduleName": "Test"}])

    @pytest.mark.httpx_mock(can_send_already_matched_responses=True)
    def test_non_json_response_max_retry_does_not_expose_body(
        self, httpx_mock: HTTPXMock, caplog: pytest.LogCaptureFixture
    ) -> None:
        """非JSONレスポンスの終端診断はraw本文を露出しない"""
        private_body = "PRIVATE_AMC_BODY_SHOULD_NOT_LEAK"
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            text=private_body,
        )

        caplog.set_level("ERROR")
        config = AjaxModuleConnectorConfig(attempt_limit=2, retry_interval=0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with pytest.raises(ResponseDataException) as exc_info:
            client.request([{"moduleName": "Test"}])

        assert private_body not in str(exc_info.value)
        assert private_body not in caplog.text

    def test_retry_on_non_dict_json_response(self, httpx_mock: HTTPXMock) -> None:
        """辞書ではないJSONレスポンスでリトライ"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json=["not", "an", "object"],
        )
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )

        config = AjaxModuleConnectorConfig(retry_interval=0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)
        responses = client.request([{"moduleName": "Test"}])

        assert len(httpx_mock.get_requests()) == 2
        assert responses[0].json()["status"] == "ok"

    @pytest.mark.httpx_mock(can_send_already_matched_responses=True)
    def test_non_dict_json_response_max_retry(self, httpx_mock: HTTPXMock) -> None:
        """辞書ではないJSONレスポンスでリトライ上限超過"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json=["not", "an", "object"],
        )

        config = AjaxModuleConnectorConfig(attempt_limit=2, retry_interval=0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with pytest.raises(ResponseDataException):
            client.request([{"moduleName": "Test"}])

    @pytest.mark.httpx_mock(can_send_already_matched_responses=True)
    def test_non_dict_json_response_max_retry_does_not_expose_payload(
        self, httpx_mock: HTTPXMock, caplog: pytest.LogCaptureFixture
    ) -> None:
        """辞書ではないJSONレスポンスの終端診断はraw payloadを露出しない"""
        private_payload = "PRIVATE_AMC_JSON_PAYLOAD_SHOULD_NOT_LEAK"
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json=[private_payload],
        )

        caplog.set_level("ERROR")
        config = AjaxModuleConnectorConfig(attempt_limit=2, retry_interval=0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with pytest.raises(ResponseDataException) as exc_info:
            client.request([{"moduleName": "Test"}])

        assert private_payload not in str(exc_info.value)
        assert private_payload not in caplog.text

    def test_retry_on_empty_json_response(self, httpx_mock: HTTPXMock) -> None:
        """空JSONレスポンスでリトライ"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={},  # 空オブジェクト
        )
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )

        config = AjaxModuleConnectorConfig(retry_interval=0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)
        responses = client.request([{"moduleName": "Test"}])

        assert len(httpx_mock.get_requests()) == 2
        assert responses[0].json()["status"] == "ok"

    def test_retry_on_missing_status_response(self, httpx_mock: HTTPXMock) -> None:
        """statusがないJSONレスポンスでリトライ"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"body": ""},
        )
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )

        config = AjaxModuleConnectorConfig(retry_interval=0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)
        responses = client.request([{"moduleName": "Test"}])

        assert len(httpx_mock.get_requests()) == 2
        assert responses[0].json()["status"] == "ok"

    def test_missing_status_action_response_is_not_replayed(self, httpx_mock: HTTPXMock) -> None:
        """副作用のあるAMC actionはstatus欠落時に再送しない"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"body": ""},
        )
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
            is_optional=True,
        )

        config = AjaxModuleConnectorConfig(retry_interval=0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with pytest.raises(ResponseDataException, match="AMC response is missing status field"):
            client.request([{"action": "WikiPageAction", "event": "savePage", "moduleName": "Empty"}])

        assert len(httpx_mock.get_requests()) == 1

    def test_retry_on_non_string_status_response(self, httpx_mock: HTTPXMock) -> None:
        """statusが文字列ではないJSONレスポンスでリトライ"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": 123, "body": ""},
        )
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )

        config = AjaxModuleConnectorConfig(retry_interval=0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)
        responses = client.request([{"moduleName": "Test"}])

        assert len(httpx_mock.get_requests()) == 2
        assert responses[0].json()["status"] == "ok"

    @pytest.mark.httpx_mock(can_send_already_matched_responses=True)
    def test_empty_response_max_retry(self, httpx_mock: HTTPXMock) -> None:
        """空レスポンスでリトライ上限超過"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={},
        )

        config = AjaxModuleConnectorConfig(attempt_limit=2, retry_interval=0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with pytest.raises(ResponseDataException):
            client.request([{"moduleName": "Test"}])

    @pytest.mark.httpx_mock(can_send_already_matched_responses=True)
    def test_missing_status_response_max_retry(self, httpx_mock: HTTPXMock) -> None:
        """statusがないJSONレスポンスでリトライ上限超過"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"body": ""},
        )

        config = AjaxModuleConnectorConfig(attempt_limit=2, retry_interval=0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with pytest.raises(ResponseDataException, match="AMC response is missing status field"):
            client.request([{"moduleName": "Test"}])

    @pytest.mark.httpx_mock(can_send_already_matched_responses=True)
    def test_non_string_status_response_max_retry(self, httpx_mock: HTTPXMock) -> None:
        """statusが文字列ではないJSONレスポンスでリトライ上限超過"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": 123, "body": ""},
        )

        config = AjaxModuleConnectorConfig(attempt_limit=2, retry_interval=0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with pytest.raises(ResponseDataException, match="AMC response status must be a string"):
            client.request([{"moduleName": "Test"}])

    def test_return_exceptions_mode(self, httpx_mock: HTTPXMock) -> None:
        """return_exceptions=Trueで例外を返す"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "some_error"},
        )

        client = AjaxModuleConnectorClient(site_name="www")
        responses = client.request(
            [{"moduleName": "Good"}, {"moduleName": "Bad"}],
            return_exceptions=True,
        )

        assert len(responses) == 2
        # 順序は保証されないため、型でチェック
        types = [type(r).__name__ for r in responses]
        assert "Response" in types
        assert "WikidotStatusCodeException" in types

    def test_custom_site_name(self, httpx_mock: HTTPXMock) -> None:
        """サイト名を指定してリクエスト"""
        httpx_mock.add_response(
            url="https://other-site.wikidot.com",
            status_code=200,
        )
        httpx_mock.add_response(
            url="https://other-site.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )

        client = AjaxModuleConnectorClient(site_name="other-site")
        responses = client.request([{"moduleName": "Test"}])

        assert len(responses) == 1

    def test_try_again_respects_time_to_wait(self, httpx_mock: HTTPXMock) -> None:
        """try_againにtime_to_wait（秒）があればその秒数だけ待つ"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "try_again", "time_to_wait": 3},
        )
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )

        config = AjaxModuleConnectorConfig(retry_interval=0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with patch("wikidot.connector.ajax.asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
            client.request([{"moduleName": "Test"}])

        mock_sleep.assert_called_once_with(3.0)

    def test_try_again_time_to_wait_capped_by_max_backoff(self, httpx_mock: HTTPXMock) -> None:
        """time_to_waitがmax_backoffを超える場合は上限で切る（サーバ値を無制限に信用しない）"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "try_again", "time_to_wait": 999},
        )
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )

        config = AjaxModuleConnectorConfig(retry_interval=0, max_backoff=5.0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with patch("wikidot.connector.ajax.asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
            client.request([{"moduleName": "Test"}])

        mock_sleep.assert_called_once_with(5.0)

    def test_try_again_without_time_to_wait_uses_backoff(self, httpx_mock: HTTPXMock) -> None:
        """time_to_waitが無い場合は従来の指数バックオフのまま（挙動が変わらないこと）"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "try_again"},
        )
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )

        config = AjaxModuleConnectorConfig(retry_interval=1.0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with patch("wikidot.connector.ajax.asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
            client.request([{"moduleName": "Test"}])

        # backoff_factor^(1-1) * 1.0 = 1.0 + jitter(0~10%)
        called_backoff = mock_sleep.call_args[0][0]
        assert 1.0 <= called_backoff <= 1.1

    def test_unknown_action_event_fails_immediately(self, httpx_mock: HTTPXMock) -> None:
        """actionを伴うHTTP 500 + 空ボディはリトライせず即座に失敗する（未対応event検出）"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            status_code=500,
        )

        config = AjaxModuleConnectorConfig(attempt_limit=5, retry_interval=0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with pytest.raises(AMCHttpStatusCodeException):
            client.request([{"moduleName": "Empty", "action": "ManageSiteAction", "event": "noSuchEvent"}])

        # リトライせず1回のみリクエストされていること
        assert len(httpx_mock.get_requests()) == 1

    def test_action_500_with_body_still_retries(self, httpx_mock: HTTPXMock) -> None:
        """actionを伴っていてもボディが空でなければ通常どおりリトライする"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            status_code=500,
            text="Internal Server Error",
        )
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )

        config = AjaxModuleConnectorConfig(retry_interval=0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        client.request([{"moduleName": "Empty", "action": "ManageSiteAction", "event": "saveGeneral"}])

        assert len(httpx_mock.get_requests()) == 2

    def test_list_value_sent_with_bracket_notation(self, httpx_mock: HTTPXMock) -> None:
        """list値を含むbodyはkey[]=v1&key[]=v2形式で送信される（jQuery.param互換）"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )

        client = AjaxModuleConnectorClient(site_name="www")
        client.request([{"moduleName": "DashboardMessageAction", "selected": [1, 2]}])

        sent_body = httpx_mock.get_requests()[0].content.decode()
        assert "selected%5B%5D=1" in sent_body
        assert "selected%5B%5D=2" in sent_body
        assert "selected=1" not in sent_body

    def test_scalar_body_unaffected_by_bracket_encoding(self, httpx_mock: HTTPXMock) -> None:
        """list値を含まないbodyのエンコード結果は変わらない"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )

        client = AjaxModuleConnectorClient(site_name="www")
        client.request([{"moduleName": "Test", "page_id": 123}])

        sent_body = httpx_mock.get_requests()[0].content.decode()
        assert "page_id=123" in sent_body
        assert "moduleName=Test" in sent_body

    @pytest.mark.parametrize("status_code", [429, 503])
    def test_retry_after_integer_seconds_is_honored(self, httpx_mock: HTTPXMock, status_code: int) -> None:
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            status_code=status_code,
            headers={"Retry-After": "7"},
        )
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )
        config = AjaxModuleConnectorConfig(retry_interval=0.01, max_backoff=2.0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with patch("wikidot.connector.ajax.asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
            responses = client.request([{"moduleName": "Test"}])

        assert len(responses) == 1
        assert len(httpx_mock.get_requests()) == 2
        delay = mock_sleep.call_args.args[0]
        assert delay >= 7.0
        assert mock_sleep.call_count == 1

    @pytest.mark.parametrize("status_code", [429, 503])
    def test_retry_after_http_date_is_honored(
        self,
        httpx_mock: HTTPXMock,
        monkeypatch: pytest.MonkeyPatch,
        status_code: int,
    ) -> None:
        monkeypatch.setattr("wikidot.util.http.time", SimpleNamespace(time=lambda: 1700000000.0))
        retry_after = formatdate(1700000012, usegmt=True)
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            status_code=status_code,
            headers={"Retry-After": retry_after},
        )
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )
        config = AjaxModuleConnectorConfig(retry_interval=0.01, max_backoff=2.0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with patch("wikidot.connector.ajax.asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
            responses = client.request([{"moduleName": "Test"}])

        assert len(responses) == 1
        assert len(httpx_mock.get_requests()) == 2
        delay = mock_sleep.call_args.args[0]
        assert delay >= 12.0
        assert mock_sleep.call_count == 1

    @pytest.mark.parametrize("status_code", [429, 503])
    @pytest.mark.parametrize("headers", [{}, {"Retry-After": "not-a-date"}])
    def test_invalid_retry_after_falls_back_to_exponential_backoff(
        self,
        httpx_mock: HTTPXMock,
        status_code: int,
        headers: dict[str, str],
    ) -> None:
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            status_code=status_code,
            headers=headers,
        )
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )
        config = AjaxModuleConnectorConfig(retry_interval=1.0, max_backoff=60.0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with patch("wikidot.connector.ajax.asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
            responses = client.request([{"moduleName": "Test"}])

        assert len(responses) == 1
        assert len(httpx_mock.get_requests()) == 2
        delay = mock_sleep.call_args.args[0]
        assert 1.0 <= delay <= 1.1

    def test_non_429_503_http_error_ignores_retry_after(self, httpx_mock: HTTPXMock) -> None:
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            status_code=500,
            headers={"Retry-After": "7"},
        )
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )
        config = AjaxModuleConnectorConfig(retry_interval=1.0, max_backoff=60.0)
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with patch("wikidot.connector.ajax.asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
            responses = client.request([{"moduleName": "Test"}])

        assert len(responses) == 1
        delay = mock_sleep.call_args.args[0]
        assert 1.0 <= delay <= 1.1

    @pytest.mark.parametrize("failures", [0, 1, 2])
    def test_before_request_called_once_per_attempt(self, httpx_mock: HTTPXMock, failures: int) -> None:
        for _ in range(failures):
            httpx_mock.add_response(
                url="https://www.wikidot.com/ajax-module-connector.php",
                status_code=500,
            )
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )
        calls: list[str] = []
        config = AjaxModuleConnectorConfig(
            attempt_limit=5,
            retry_interval=0,
            before_request=lambda: calls.append("before"),
        )
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with patch("wikidot.connector.ajax.asyncio.sleep", new_callable=AsyncMock):
            client.request([{"moduleName": "Test"}])

        assert len(calls) == failures + 1
        assert len(httpx_mock.get_requests()) == failures + 1

    def test_on_retry_reports_http_retry_before_sleep(self, httpx_mock: HTTPXMock) -> None:
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            status_code=429,
            headers={"Retry-After": "3"},
        )
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )
        events: list[tuple[Any, ...]] = []
        config = AjaxModuleConnectorConfig(
            attempt_limit=3,
            retry_interval=0,
            on_retry=lambda retry_count, status_code, delay: events.append(("retry", retry_count, status_code, delay)),
        )
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        async def record_sleep(delay: float) -> None:
            events.append(("sleep", delay))

        with patch("wikidot.connector.ajax.asyncio.sleep", new_callable=AsyncMock, side_effect=record_sleep):
            client.request([{"moduleName": "Test"}])

        assert events == [("retry", 1, 429, 3.0), ("sleep", 3.0)]

    def test_on_retry_reports_network_retry_with_none_status(self, httpx_mock: HTTPXMock) -> None:
        httpx_mock.add_exception(httpx.ConnectError("connection failed"))
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )
        calls: list[tuple[int, int | None, float]] = []
        config = AjaxModuleConnectorConfig(
            attempt_limit=3,
            retry_interval=0,
            on_retry=lambda retry_count, status_code, delay: calls.append((retry_count, status_code, delay)),
        )
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with patch("wikidot.connector.ajax.asyncio.sleep", new_callable=AsyncMock):
            client.request([{"moduleName": "Test"}])

        assert calls == [(1, None, 0.0)]

    def test_on_retry_reports_json_decode_retry_with_response_status(self, httpx_mock: HTTPXMock) -> None:
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            text="not json",
        )
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )
        calls: list[tuple[int, int | None, float]] = []
        config = AjaxModuleConnectorConfig(
            attempt_limit=3,
            retry_interval=0,
            on_retry=lambda retry_count, status_code, delay: calls.append((retry_count, status_code, delay)),
        )
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with patch("wikidot.connector.ajax.asyncio.sleep", new_callable=AsyncMock):
            client.request([{"moduleName": "Test"}])

        assert calls == [(1, 200, 0.0)]

    def test_on_retry_increments_retry_count(self, httpx_mock: HTTPXMock) -> None:
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            status_code=500,
        )
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            status_code=503,
        )
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "ok", "body": ""},
        )
        calls: list[tuple[int, int | None, float]] = []
        config = AjaxModuleConnectorConfig(
            attempt_limit=4,
            retry_interval=0,
            on_retry=lambda retry_count, status_code, delay: calls.append((retry_count, status_code, delay)),
        )
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with patch("wikidot.connector.ajax.asyncio.sleep", new_callable=AsyncMock):
            client.request([{"moduleName": "Test"}])

        assert calls == [(1, 500, 0.0), (2, 503, 0.0)]

    @pytest.mark.parametrize("field", ["before_request", "on_retry"])
    @pytest.mark.parametrize("value", [True, 0, "hook", object()])
    def test_request_rejects_mutated_non_callable_hook_before_request(
        self,
        httpx_mock: HTTPXMock,
        field: str,
        value: Any,
    ) -> None:
        config = AjaxModuleConnectorConfig(retry_interval=0)
        setattr(config, field, value)
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        with pytest.raises(ValueError, match=rf"{field} must be callable or None"):
            client.request([{"moduleName": "TestModule"}])

        assert httpx_mock.get_requests() == []


class TestAjaxModuleConnectorClientFormErrors:
    """form_errors / form_error ステータスのハンドリングのテスト"""

    def test_form_errors_key_variant(self, httpx_mock: HTTPXMock) -> None:
        """formErrorsキー（多数派: Forum系, Clone, saveGeneral等）"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={
                "status": "form_errors",
                "formErrors": {"name": "Please provide the site title"},
                "message": "Form errors",
            },
        )

        client = AjaxModuleConnectorClient(site_name="www")

        with pytest.raises(FormErrorsException) as exc_info:
            client.request([{"moduleName": "Empty", "action": "ManageSiteAction", "event": "saveGeneral"}])

        assert exc_info.value.errors == {"name": "Please provide the site title"}

    def test_errors_key_variant(self, httpx_mock: HTTPXMock) -> None:
        """errorsキー（WikiPageAction/savePage専用）"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "form_errors", "errors": {"title": "Title is required"}},
        )

        client = AjaxModuleConnectorClient(site_name="www")

        with pytest.raises(FormErrorsException) as exc_info:
            client.request([{"moduleName": "Empty", "action": "WikiPageAction", "event": "savePage"}])

        assert exc_info.value.errors == {"title": "Title is required"}

    def test_message_only_variant(self, httpx_mock: HTTPXMock) -> None:
        """messageのみ（文字列。saveTags・form_error単数形系）"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "form_error", "message": "Invalid tag name"},
        )

        client = AjaxModuleConnectorClient(site_name="www")

        with pytest.raises(FormErrorsException) as exc_info:
            client.request([{"moduleName": "Empty", "action": "WikiPageAction", "event": "saveTags"}])

        assert exc_info.value.errors == {"_message": "Invalid tag name"}

    def test_is_also_a_wikidot_status_code_exception(self, httpx_mock: HTTPXMock) -> None:
        """既存のexcept WikidotStatusCodeExceptionでも捕捉できる（継承関係）"""
        httpx_mock.add_response(
            url="https://www.wikidot.com/ajax-module-connector.php",
            json={"status": "form_errors", "formErrors": {"name": "required"}},
        )

        client = AjaxModuleConnectorClient(site_name="www")

        with pytest.raises(WikidotStatusCodeException):
            client.request([{"moduleName": "Test"}])


class TestAjaxModuleConnectorClientUploadFile:
    """AjaxModuleConnectorClient.upload_file のテスト

    /default--flow/files__UploadTarget は 2026-12-22 にライブの
    sandbox-for-codex.wikidot.com で実測した。成功時は status=ok で
    message/filename が空、失敗時は no_permission / size_error /
    zero_size / error などの status と message が返る。
    """

    SUCCESS_HTML = """<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN" "http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en" lang="en">
<head>
    <title></title>
</head>
<body>
<div id="status">ok</div>
<div id="message"></div>
<div id="filename"></div>
<script type="text/javascript">
window.parent.WIKIDOT.modules.PageUploadModule.listeners.fileUploaded("ok", "");
</script>
</body>
</html>
"""

    SIZE_ERROR_HTML = """<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN" "http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en" lang="en">
<head>
    <title></title>
</head>
<body>
<div id="status">size_error</div>
<div id="message">Could not upload the file: it is larger than the maximum allowed</div>
<div id="filename"></div>
<script type="text/javascript">
window.parent.WIKIDOT.modules.PageUploadModule.listeners.fileUploaded("size_error", "Could not upload the file: it is larger than the maximum allowed");
</script>
</body>
</html>
"""

    NO_PERMISSION_HTML = """<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN" "http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en" lang="en">
<head>
    <title></title>
</head>
<body>
<div id="status">no_permission</div>
<div id="message">User not allowed to access site</div>
<div id="filename"></div>
<script type="text/javascript">
window.parent.WIKIDOT.modules.PageUploadModule.listeners.fileUploaded("no_permission", "User not allowed to access site");
</script>
</body>
</html>
"""

    EMPTY_STATUS_HTML = """<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN" "http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en" lang="en">
<head>
    <title></title>
</head>
<body>
<div id="status"></div>
<div id="message"></div>
<div id="filename"></div>
<script type="text/javascript">
window.parent.WIKIDOT.modules.PageUploadModule.listeners.fileUploaded("", "");
</script>
</body>
</html>
"""

    def test_upload_file_success(self, httpx_mock: HTTPXMock) -> None:
        httpx_mock.add_response(
            url="https://test-site.wikidot.com/default--flow/files__UploadTarget",
            text=self.SUCCESS_HTML,
        )

        client = AjaxModuleConnectorClient(site_name="www")
        result = client.upload_file(
            page_id=1,
            filename="a.txt",
            content=b"hello",
            site_name="test-site",
            site_ssl_supported=True,
        )

        assert result == {"status": "ok", "message": "", "filename": ""}

    def test_upload_file_rejects_mutated_non_dict_cookie(self, httpx_mock: HTTPXMock) -> None:
        """upload_fileは直接置換された非dict Cookie状態を送信前に拒否する"""
        client = AjaxModuleConnectorClient(site_name="www")
        bad_cookie: Any = None
        client.header.cookie = bad_cookie

        with pytest.raises(ValueError, match="cookie must be a dictionary"):
            client.upload_file(
                page_id=1,
                filename="a.txt",
                content=b"hello",
                site_name="test-site",
                site_ssl_supported=True,
            )

        assert httpx_mock.get_requests() == []

    def test_upload_file_sends_multipart_fields(self, httpx_mock: HTTPXMock) -> None:
        httpx_mock.add_response(
            url="https://test-site.wikidot.com/default--flow/files__UploadTarget",
            text=self.SUCCESS_HTML,
        )

        client = AjaxModuleConnectorClient(site_name="www")
        client.header.set_cookie("wikidot_token7", "session-token-1")
        client.upload_file(
            page_id=42,
            filename="a.txt",
            content=b"hello",
            site_name="test-site",
            site_ssl_supported=True,
            multikey="mk-1",
        )

        request = httpx_mock.get_requests()[0]
        content_type = request.headers["content-type"]
        assert content_type.startswith("multipart/form-data; boundary=")
        assert "application/x-www-form-urlencoded" not in content_type
        body_text = request.content.decode()
        assert 'name="action"' in body_text
        assert "FileAction" in body_text
        assert 'name="event"' in body_text
        assert "uploadFile" in body_text
        assert 'name="page_id"' in body_text
        assert "42" in body_text
        assert 'name="source"' in body_text
        assert "multiflash" in body_text
        assert 'name="multikey"' in body_text
        assert "mk-1" in body_text
        assert 'name="wikidot_token7"' in body_text
        assert "session-token-1" in body_text
        assert "wikidot_token7=session-token-1;" in request.headers["cookie"]
        assert 'name="userfile"; filename="a.txt"' in body_text

    def test_upload_file_size_error_raises(self, httpx_mock: HTTPXMock) -> None:
        httpx_mock.add_response(
            url="https://test-site.wikidot.com/default--flow/files__UploadTarget",
            text=self.SIZE_ERROR_HTML,
        )

        client = AjaxModuleConnectorClient(site_name="www")
        with pytest.raises(WikidotStatusCodeException) as exc_info:
            client.upload_file(
                page_id=1,
                filename="big.bin",
                content=b"hello",
                site_name="test-site",
                site_ssl_supported=True,
            )

        assert exc_info.value.status_code == "size_error"
        assert exc_info.value.response == {
            "status": "size_error",
            "message": "Could not upload the file: it is larger than the maximum allowed",
            "filename": "",
        }
        assert "larger than the maximum allowed" in str(exc_info.value)

    def test_upload_file_no_permission_raises(self, httpx_mock: HTTPXMock) -> None:
        httpx_mock.add_response(
            url="https://test-site.wikidot.com/default--flow/files__UploadTarget",
            text=self.NO_PERMISSION_HTML,
        )

        client = AjaxModuleConnectorClient(site_name="www")
        with pytest.raises(ForbiddenException) as exc_info:
            client.upload_file(
                page_id=1,
                filename="a.txt",
                content=b"hello",
                site_name="test-site",
                site_ssl_supported=True,
            )

        assert "User not allowed to access site" in str(exc_info.value)

    def test_upload_file_empty_status_raises(self, httpx_mock: HTTPXMock) -> None:
        """マルチパート形式が壊れた実測レスポンスは空フィールドではなく例外にする"""
        httpx_mock.add_response(
            url="https://test-site.wikidot.com/default--flow/files__UploadTarget",
            text=self.EMPTY_STATUS_HTML,
        )

        client = AjaxModuleConnectorClient(site_name="www")
        with pytest.raises(ResponseDataException, match="status"):
            client.upload_file(
                page_id=1,
                filename="a.txt",
                content=b"hello",
                site_name="test-site",
                site_ssl_supported=True,
            )

    def test_upload_file_missing_status_element_raises(self, httpx_mock: HTTPXMock) -> None:
        httpx_mock.add_response(
            url="https://test-site.wikidot.com/default--flow/files__UploadTarget",
            text="<html><body><div>not an upload response</div></body></html>",
        )

        client = AjaxModuleConnectorClient(site_name="www")
        with pytest.raises(ResponseDataException, match="status"):
            client.upload_file(
                page_id=1,
                filename="a.txt",
                content=b"hello",
                site_name="test-site",
                site_ssl_supported=True,
            )

    def test_upload_file_rejects_http_without_explicit_opt_in(self, httpx_mock: HTTPXMock) -> None:
        """セッションCookieを平文送信するアップロードは通信前に拒否する"""
        client = AjaxModuleConnectorClient(site_name="www")
        client.header.set_cookie("WIKIDOT_SESSION_ID", "secret-session")

        with pytest.raises(WikidotTransportSecurityException, match="allow_insecure_session_transport_for"):
            client.upload_file(
                page_id=1,
                filename="a.txt",
                content=b"hello",
                site_name="test-site",
                site_ssl_supported=False,
            )

        assert httpx_mock.get_requests() == []

    def test_upload_file_allows_http_with_explicit_opt_in(self, httpx_mock: HTTPXMock) -> None:
        """明示的に許可した場合だけHTTP-only Wikidotへアップロードできる"""
        request_url = "http://test-site.wikidot.com/default--flow/files__UploadTarget"
        httpx_mock.add_response(url=request_url, text=self.SUCCESS_HTML)
        config = AjaxModuleConnectorConfig(allow_insecure_session_transport_for="test-site")
        client = AjaxModuleConnectorClient(site_name="www", config=config)
        client.header.set_cookie("WIKIDOT_SESSION_ID", "secret-session")

        real_async_client = httpx.AsyncClient
        with patch("wikidot.connector.ajax.httpx.AsyncClient", side_effect=real_async_client) as async_client:
            result = client.upload_file(
                page_id=1,
                filename="a.txt",
                content=b"hello",
                site_name="test-site",
                site_ssl_supported=False,
            )

        assert result == {"status": "ok", "message": "", "filename": ""}
        request = httpx_mock.get_requests()[0]
        assert str(request.url) == request_url
        assert "WIKIDOT_SESSION_ID=secret-session" in request.headers["Cookie"]
        assert async_client.call_args.kwargs == {"follow_redirects": False, "trust_env": False}

    def test_upload_file_http_authorization_is_exact_site_match(self, httpx_mock: HTTPXMock) -> None:
        """サイトAへの平文許可はサイトBへのアップロードを許可しない"""
        config = AjaxModuleConnectorConfig(allow_insecure_session_transport_for="allowed-site")
        client = AjaxModuleConnectorClient(site_name="www", config=config)
        client.header.set_cookie("WIKIDOT_SESSION_ID", "secret-session")

        with pytest.raises(WikidotTransportSecurityException, match="Refusing to send"):
            client.upload_file(
                page_id=1,
                filename="a.txt",
                content=b"hello",
                site_name="other-site",
                site_ssl_supported=False,
            )

        assert httpx_mock.get_requests() == []

    def test_upload_file_uses_explicit_local_base_url(self, httpx_mock: HTTPXMock) -> None:
        """loopback overrideは外部HTTP許可とは独立して既存挙動を保つ"""
        request_url = "http://127.0.0.1:4173/default--flow/files__UploadTarget"
        httpx_mock.add_response(url=request_url, text=self.SUCCESS_HTML)
        config = AjaxModuleConnectorConfig(local_base_url="http://127.0.0.1:4173")
        client = AjaxModuleConnectorClient(site_name="www", config=config)
        client.header.set_cookie("WIKIDOT_SESSION_ID", "secret-session")

        real_async_client = httpx.AsyncClient
        with patch("wikidot.connector.ajax.httpx.AsyncClient", side_effect=real_async_client) as async_client:
            result = client.upload_file(
                page_id=1,
                filename="a.txt",
                content=b"hello",
                site_name="test-site",
                site_ssl_supported=True,
            )

        assert result == {"status": "ok", "message": "", "filename": ""}
        assert str(httpx_mock.get_requests()[0].url) == request_url
        assert async_client.call_args.kwargs == {"follow_redirects": False, "trust_env": False}

    def test_upload_file_refuses_redirect(self, httpx_mock: HTTPXMock) -> None:
        """アップロード先のリダイレクトは認証情報を追従せず拒否する"""
        httpx_mock.add_response(
            url="https://test-site.wikidot.com/default--flow/files__UploadTarget",
            status_code=302,
            headers={"Location": "http://other.invalid/"},
        )
        client = AjaxModuleConnectorClient(site_name="www")
        client.header.set_cookie("WIKIDOT_SESSION_ID", "secret-session")

        with pytest.raises(WikidotTransportSecurityException, match="Upload redirect refused"):
            client.upload_file(
                page_id=1,
                filename="a.txt",
                content=b"hello",
                site_name="test-site",
                site_ssl_supported=True,
            )
