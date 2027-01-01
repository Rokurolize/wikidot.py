"""Ajaxモジュールのユニットテスト

ヘルパー関数のテストを行う。
AjaxRequestHeaderとAjaxModuleConnectorConfigのテストはtest_amc_client.pyに統合済み。
"""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_httpx import HTTPXMock

from wikidot.common.exceptions import AMCHttpStatusCodeException, ResponseDataException
from wikidot.connector.ajax import (
    AjaxModuleConnectorClient,
    AjaxModuleConnectorConfig,
    _calculate_backoff,
    _encode_amc_body,
    _mask_sensitive_data,
    _normalize_local_base_url,
    require_body,
)


class TestMaskSensitiveData:
    """_mask_sensitive_data関数のテスト"""

    def test_masks_password(self):
        """パスワードがマスクされる"""
        body = {"username": "test", "password": "secret123"}
        result = _mask_sensitive_data(body)
        assert result["username"] == "test"
        assert result["password"] == "***MASKED***"
        # 元の辞書は変更されない
        assert body["password"] == "secret123"

    def test_masks_login(self):
        """loginがマスクされる"""
        body = {"login": "secret"}
        result = _mask_sensitive_data(body)
        assert result["login"] == "***MASKED***"

    def test_masks_session_id(self):
        """WIKIDOT_SESSION_IDがマスクされる"""
        body = {"WIKIDOT_SESSION_ID": "abc123"}
        result = _mask_sensitive_data(body)
        assert result["WIKIDOT_SESSION_ID"] == "***MASKED***"

    def test_masks_wikidot_token(self):
        """wikidot_token7がマスクされる"""
        body = {"wikidot_token7": 123456}
        result = _mask_sensitive_data(body)
        assert result["wikidot_token7"] == "***MASKED***"

    def test_masks_page_lock_secret(self):
        """savePageで使うlock_secretがマスクされる"""
        body = {
            "action": "WikiPageAction",
            "lock_secret": "secret456",
            "nested": {"lock_secret": "nested-secret"},
        }

        result = _mask_sensitive_data(body)

        assert result["lock_secret"] == "***MASKED***"
        assert result["nested"]["lock_secret"] == "***MASKED***"
        assert body["lock_secret"] == "secret456"

    def test_preserves_non_sensitive_data(self):
        """機密でないデータは保持される"""
        body = {"moduleName": "test", "page_id": 123}
        result = _mask_sensitive_data(body)
        assert result["moduleName"] == "test"
        assert result["page_id"] == 123

    def test_masks_nested_sensitive_data_without_mutating_original(self):
        """ネストしたリクエストデータ内の機密値もマスクする"""
        body = {
            "moduleName": "test",
            "params": {
                "password": "secret123",
                "safe": "visible",
                "items": [
                    {"login": "private-user"},
                    {"WIKIDOT_SESSION_ID": "abc123"},
                    {"wikidot_token7": 987654},
                ],
            },
        }

        result = _mask_sensitive_data(body)

        assert result == {
            "moduleName": "test",
            "params": {
                "password": "***MASKED***",
                "safe": "visible",
                "items": [
                    {"login": "***MASKED***"},
                    {"WIKIDOT_SESSION_ID": "***MASKED***"},
                    {"wikidot_token7": "***MASKED***"},
                ],
            },
        }
        assert body["params"]["password"] == "secret123"
        assert body["params"]["items"][0]["login"] == "private-user"

    def test_masks_nested_user_content_fields_without_mutating_original(self):
        """ネストしたリクエストデータ内のユーザー作成内容もマスクする"""
        body = {
            "moduleName": "test",
            "source": "private source",
            "params": {
                "body": "private body",
                "text": "private text",
                "subject": "private subject",
                "title": "private title",
                "comment": "private comment",
                "comments": "private comments",
                "description": "private description",
                "safe": "visible",
                "items": [{"source": "nested private source"}],
            },
        }

        result = _mask_sensitive_data(body)

        assert result == {
            "moduleName": "test",
            "source": "***MASKED***",
            "params": {
                "body": "***MASKED***",
                "text": "***MASKED***",
                "subject": "***MASKED***",
                "title": "***MASKED***",
                "comment": "***MASKED***",
                "comments": "***MASKED***",
                "description": "***MASKED***",
                "safe": "visible",
                "items": [{"source": "***MASKED***"}],
            },
        }
        assert body["source"] == "private source"
        assert body["params"]["items"][0]["source"] == "nested private source"

    def test_empty_dict(self):
        """空の辞書でも動作する"""
        result = _mask_sensitive_data({})
        assert result == {}


class TestCalculateBackoff:
    """_calculate_backoff関数のテスト"""

    def test_first_retry(self):
        """最初のリトライ（retry_count=1）"""
        # 2^0 * 1.0 = 1.0（ジッターなしの場合）
        result = _calculate_backoff(1, 1.0, 2.0, 60.0)
        # ジッターがあるので範囲でチェック
        assert 1.0 <= result <= 1.1

    def test_second_retry(self):
        """2回目のリトライ（retry_count=2）"""
        # 2^1 * 1.0 = 2.0（ジッターなしの場合）
        result = _calculate_backoff(2, 1.0, 2.0, 60.0)
        assert 2.0 <= result <= 2.2

    def test_third_retry(self):
        """3回目のリトライ（retry_count=3）"""
        # 2^2 * 1.0 = 4.0（ジッターなしの場合）
        result = _calculate_backoff(3, 1.0, 2.0, 60.0)
        assert 4.0 <= result <= 4.4

    def test_respects_max_backoff(self):
        """max_backoffを超えない"""
        # 2^9 * 1.0 = 512.0 > 60.0
        result = _calculate_backoff(10, 1.0, 2.0, 60.0)
        assert result == 60.0

    def test_caps_large_exponential_backoff_before_overflow(self):
        """max_backoffを超える巨大な指数バックオフも上限で丸める"""
        result = _calculate_backoff(1025, 1.0, 2.0, 60.0)
        assert result == 60.0

    def test_custom_base_interval(self):
        """カスタムのbase_interval"""
        # 2^1 * 2.0 = 4.0（ジッターなしの場合）
        result = _calculate_backoff(2, 2.0, 2.0, 60.0)
        assert 4.0 <= result <= 4.4

    def test_custom_backoff_factor(self):
        """カスタムのbackoff_factor"""
        # 3^2 * 1.0 = 9.0（ジッターなしの場合）
        result = _calculate_backoff(3, 1.0, 3.0, 60.0)
        assert 9.0 <= result <= 9.9

    @pytest.mark.parametrize("retry_count", [None, True, "1", 0, -1, 1.5])
    def test_rejects_invalid_retry_count(self, retry_count):
        """retry_countは正の整数だけを受け付ける"""
        with pytest.raises(ValueError, match="retry_count must be a positive integer"):
            _calculate_backoff(retry_count, 1.0, 2.0, 60.0)

    @pytest.mark.parametrize("field", ["base_interval", "backoff_factor", "max_backoff"])
    @pytest.mark.parametrize("value", [None, True, "1", -0.1])
    def test_rejects_invalid_numeric_backoff_options(self, field, value):
        """backoff設定値は非負の数値だけを受け付ける"""
        options = {
            "base_interval": 1.0,
            "backoff_factor": 2.0,
            "max_backoff": 60.0,
        }
        options[field] = value

        with pytest.raises(ValueError, match=rf"{field} must be a non-negative number"):
            _calculate_backoff(1, options["base_interval"], options["backoff_factor"], options["max_backoff"])


class TestNormalizeLocalBaseUrl:
    """local_base_url validation tests"""

    @pytest.mark.parametrize("value", [True, 123, object()])
    def test_rejects_non_string_values(self, value):
        with pytest.raises(ValueError, match="local_base_url must be a string or None"):
            _normalize_local_base_url(value)

    @pytest.mark.parametrize("value", ["", "   "])
    def test_rejects_blank_values(self, value):
        with pytest.raises(ValueError, match="local_base_url must not be empty"):
            _normalize_local_base_url(value)

    @pytest.mark.parametrize("value", ["localhost:4173", "/local", "ftp://example.com"])
    def test_rejects_non_absolute_http_urls(self, value):
        with pytest.raises(ValueError, match=r"local_base_url must be an absolute HTTP\(S\) URL"):
            _normalize_local_base_url(value)

    def test_rejects_credentials(self):
        with pytest.raises(ValueError, match="local_base_url must not contain credentials"):
            _normalize_local_base_url("http://user:pass@127.0.0.1:4173")

    @pytest.mark.parametrize("value", ["http://127.0.0.1:4173/?token=1", "http://127.0.0.1:4173/#fragment"])
    def test_rejects_query_or_fragment(self, value):
        with pytest.raises(ValueError, match="local_base_url must not contain query or fragment"):
            _normalize_local_base_url(value)

    @pytest.mark.parametrize(
        "value",
        [
            "http://attacker.example/collect",
            "https://www.wikidot.com",
            "http://192.168.1.10:4173",
            "http://10.0.0.1:4173",
            "http://:4173",
        ],
    )
    def test_rejects_non_loopback_hosts(self, value):
        with pytest.raises(ValueError, match="local_base_url must target localhost or a loopback IP address"):
            _normalize_local_base_url(value)

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("http://localhost:4173/", "http://localhost:4173"),
            ("http://dev.localhost:4173/path/", "http://dev.localhost:4173/path"),
            ("http://127.0.0.1:4173/", "http://127.0.0.1:4173"),
            ("http://127.42.0.1:4173/", "http://127.42.0.1:4173"),
            ("http://[::1]:4173/", "http://[::1]:4173"),
        ],
    )
    def test_accepts_loopback_local_hosts(self, value, expected):
        assert _normalize_local_base_url(value) == expected


class TestEncodeAmcBody:
    """_encode_amc_body関数のテスト"""

    def test_scalar_only_body_unchanged(self):
        """list値を含まないbodyはそのまま返る"""
        body = {"moduleName": "Test", "page_id": 123, "wikidot_token7": 123456}
        result = _encode_amc_body(body)
        assert result == body

    def test_list_value_gets_bracket_key(self):
        """list値を持つキーは[]サフィックス付きにリネームされる"""
        body = {"moduleName": "DashboardMessageAction", "selected": [1, 2, 3]}
        result = _encode_amc_body(body)
        assert "selected" not in result
        assert result["selected[]"] == [1, 2, 3]
        assert result["moduleName"] == "DashboardMessageAction"

    def test_multiple_list_values(self):
        """複数のlist値キーがそれぞれ[]付きになる"""
        body = {"selected": [1, 2], "messages": [3, 4], "other": "scalar"}
        result = _encode_amc_body(body)
        assert result == {"selected[]": [1, 2], "messages[]": [3, 4], "other": "scalar"}

    def test_result_is_still_a_mapping(self):
        """戻り値はhttpxのdata=がサポートするMapping（dict）のまま"""
        result = _encode_amc_body({"others": [1, 2]})
        assert isinstance(result, dict)


class TestRequireBody:
    """require_body関数のテスト"""

    def test_returns_body_when_present(self):
        """bodyフィールドがあれば値を返す"""
        response = MagicMock()
        response.json.return_value = {"status": "ok", "body": "<div>test</div>"}
        assert require_body(response, "TestModule") == "<div>test</div>"

    def test_raises_when_body_missing(self):
        """存在しないmoduleNameの応答（bodyフィールド欠落）ではResponseDataException"""
        response = MagicMock()
        response.json.return_value = {"status": "ok", "jsInclude": [], "cssInclude": []}
        with pytest.raises(ResponseDataException):
            require_body(response, "managesite/NoSuchModule")

    def test_error_message_includes_module_name(self):
        """例外メッセージにモジュール名が含まれる（デバッグしやすさのため）"""
        response = MagicMock()
        response.json.return_value = {"status": "ok"}
        with pytest.raises(ResponseDataException, match="managesite/NoSuchModule"):
            require_body(response, "managesite/NoSuchModule")


class TestTerminalRetryExhaustionCooldown:
    """リトライ枯渇時のサーバー冷却時間通知"""

    @pytest.mark.parametrize("status_code", [429, 503])
    def test_exhausted_429_503_notifies_retry_hook_without_sleeping(
        self, httpx_mock: HTTPXMock, status_code: int
    ) -> None:
        url = "https://www.wikidot.com/ajax-module-connector.php"
        for _ in range(2):
            httpx_mock.add_response(url=url, status_code=status_code, headers={"Retry-After": "30"})

        events: list[tuple[Any, ...]] = []
        config = AjaxModuleConnectorConfig(
            attempt_limit=2,
            retry_interval=0.01,
            max_backoff=1.0,
            on_retry=lambda retry_count, code, delay: events.append(("retry", retry_count, code, delay)),
        )
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        async def record_sleep(delay: float) -> None:
            events.append(("sleep", delay))

        with (
            patch("wikidot.connector.ajax.asyncio.sleep", new_callable=AsyncMock, side_effect=record_sleep),
            pytest.raises(AMCHttpStatusCodeException) as exc_info,
        ):
            client.request([{"moduleName": "Test"}])

        assert exc_info.value.status_code == status_code
        assert len(events) == 3
        assert events[0] == ("retry", 1, status_code, 30.0)
        assert events[1] == ("sleep", 30.0)
        assert events[2][0] == "retry"
        assert events[2][1] == 2
        assert events[2][2] == status_code
        assert events[2][3] >= 30.0

    def test_exhausted_non_429_503_does_not_invoke_retry_hook(self, httpx_mock: HTTPXMock) -> None:
        url = "https://www.wikidot.com/ajax-module-connector.php"
        for _ in range(2):
            httpx_mock.add_response(url=url, status_code=500, headers={"Retry-After": "30"})

        events: list[tuple[Any, ...]] = []
        config = AjaxModuleConnectorConfig(
            attempt_limit=2,
            retry_interval=0.01,
            max_backoff=1.0,
            on_retry=lambda retry_count, code, delay: events.append(("retry", retry_count, code, delay)),
        )
        client = AjaxModuleConnectorClient(site_name="www", config=config)

        async def record_sleep(delay: float) -> None:
            events.append(("sleep", delay))

        with (
            patch("wikidot.connector.ajax.asyncio.sleep", new_callable=AsyncMock, side_effect=record_sleep),
            pytest.raises(AMCHttpStatusCodeException) as exc_info,
        ):
            client.request([{"moduleName": "Test"}])

        assert exc_info.value.status_code == 500
        assert len(events) == 2
        assert events[0][0] == "retry"
        assert events[0][1] == 1
        assert events[0][2] == 500
        assert events[0][3] < 30.0
        assert events[1] == ("sleep", events[0][3])
