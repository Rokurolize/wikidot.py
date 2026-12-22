"""
認証モジュールのユニットテスト

HTTPAuthenticationクラスをテストする。
"""

from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest

from wikidot.common.exceptions import SessionCreateException
from wikidot.connector.ajax import AjaxModuleConnectorConfig, AjaxRequestHeader
from wikidot.module.auth import HTTPAuthentication
from wikidot.module.client import Client


class TestHTTPAuthentication:
    """HTTPAuthenticationクラスのテスト"""

    @staticmethod
    def _mock_client() -> Any:
        mock_client = object.__new__(Client)
        mock_client.amc_client = MagicMock()
        header: Any = AjaxRequestHeader()
        header.get_header = MagicMock(return_value={})
        header.set_cookie = MagicMock()
        header.delete_cookie = MagicMock()
        mock_client.amc_client.header = header
        mock_client.amc_client.config = AjaxModuleConnectorConfig(retry_interval=0)
        return mock_client

    def test_login_success(self):
        """ログイン成功"""
        mock_client = self._mock_client()

        mock_response = MagicMock()
        mock_response.status_code = httpx.codes.OK
        mock_response.text = "Login successful"
        mock_response.cookies = {"WIKIDOT_SESSION_ID": "test-session-id"}

        with patch("wikidot.module.auth.sync_post_with_retry", return_value=mock_response) as mock_post:
            HTTPAuthentication.login(mock_client, "test-user", "test-password")

        mock_post.assert_called_once()
        kwargs = mock_post.call_args.kwargs
        assert kwargs["url"] == "https://www.wikidot.com/default--flow/login__LoginPopupScreen"
        assert kwargs["data"] == {
            "login": "test-user",
            "password": "test-password",
            "action": "Login2Action",
            "event": "login",
        }
        assert kwargs["headers"] == {}
        assert kwargs["timeout"] == mock_client.amc_client.config.request_timeout
        assert kwargs["raise_for_status"] is False
        mock_client.amc_client.header.set_cookie.assert_called_once_with("WIKIDOT_SESSION_ID", "test-session-id")

    def test_login_captures_session_token7_and_omits_placeholder_cookie(self):
        """ログインはプレースホルダーtoken Cookieを送らず、実tokenを保存する"""
        mock_client = self._mock_client()
        header = AjaxRequestHeader()
        mock_client.amc_client.header = header

        mock_response = MagicMock()
        mock_response.status_code = httpx.codes.OK
        mock_response.text = "Signing in..."
        mock_response.cookies = {
            "WIKIDOT_SESSION_ID": "test-session-id",
            "wikidot_token7": "real-session-token",
        }

        with patch("wikidot.module.auth.sync_post_with_retry", return_value=mock_response) as mock_post:
            HTTPAuthentication.login(mock_client, "test-user", "test-password")

        headers = mock_post.call_args.kwargs["headers"]
        assert "Cookie" not in headers
        assert "wikidot_token7" not in str(headers)
        assert header.cookie["WIKIDOT_SESSION_ID"] == "test-session-id"
        assert header.cookie["wikidot_token7"] == "real-session-token"

    def test_login_rejects_non_dict_cookie_before_request(self):
        """非dict Cookie状態のヘッダはログイン送信前に拒否する"""
        mock_client = self._mock_client()
        header = mock_client.amc_client.header
        bad_cookie: Any = None
        header.cookie = bad_cookie

        with (
            patch("wikidot.module.auth.sync_post_with_retry") as mock_post,
            pytest.raises(ValueError, match="cookie must be a dictionary"),
        ):
            HTTPAuthentication.login(mock_client, "test-user", "test-password")

        mock_post.assert_not_called()

    def test_login_sends_non_token_cookies_in_login_header(self):
        """ログインPOSTにはtoken以外の既存Cookieだけを送る"""
        mock_client = self._mock_client()
        header = AjaxRequestHeader()
        header.set_cookie("WIKIDOT_SESSION_ID", "existing-session")
        mock_client.amc_client.header = header

        mock_response = MagicMock()
        mock_response.status_code = httpx.codes.OK
        mock_response.text = "Login successful"
        mock_response.cookies = {"WIKIDOT_SESSION_ID": "new-session"}

        with patch("wikidot.module.auth.sync_post_with_retry", return_value=mock_response) as mock_post:
            HTTPAuthentication.login(mock_client, "test-user", "test-password")

        headers = mock_post.call_args.kwargs["headers"]
        assert headers["Cookie"] == "WIKIDOT_SESSION_ID=existing-session;"

    def test_login_ignores_blank_token7_cookie(self):
        """空のwikidot_token7応答Cookieでは既存tokenを上書きしない"""
        mock_client = self._mock_client()
        header = AjaxRequestHeader()
        mock_client.amc_client.header = header

        mock_response = MagicMock()
        mock_response.status_code = httpx.codes.OK
        mock_response.text = "Login successful"
        mock_response.cookies = {
            "WIKIDOT_SESSION_ID": "test-session-id",
            "wikidot_token7": "   ",
        }

        with patch("wikidot.module.auth.sync_post_with_retry", return_value=mock_response):
            HTTPAuthentication.login(mock_client, "test-user", "test-password")

        assert header.cookie["WIKIDOT_SESSION_ID"] == "test-session-id"
        assert header.cookie["wikidot_token7"] == "123456"

    def test_login_uses_explicit_local_base_url(self):
        """明示されたローカルベースURLのログイン画面へ送信する"""
        mock_client = self._mock_client()
        mock_client.amc_client.config = AjaxModuleConnectorConfig(
            local_base_url="http://127.0.0.1:4173",
            retry_interval=0,
        )

        mock_response = MagicMock()
        mock_response.status_code = httpx.codes.OK
        mock_response.text = "Login successful"
        mock_response.cookies = {"WIKIDOT_SESSION_ID": "local-session-id"}

        with patch("wikidot.module.auth.sync_post_with_retry", return_value=mock_response) as mock_post:
            HTTPAuthentication.login(mock_client, "local-user", "local-password")

        assert mock_post.call_args.kwargs["url"] == "http://127.0.0.1:4173/default--flow/login__LoginPopupScreen"
        mock_client.amc_client.header.set_cookie.assert_called_once_with("WIKIDOT_SESSION_ID", "local-session-id")

    @pytest.mark.parametrize(
        ("field", "value", "message"),
        [
            ("username", None, "username must be a string"),
            ("username", 123, "username must be a string"),
            ("username", True, "username must be a string"),
            ("password", None, "password must be a string"),
            ("password", 123, "password must be a string"),
            ("password", True, "password must be a string"),
        ],
    )
    def test_login_rejects_non_string_credentials_before_request(self, field: str, value: Any, message: str) -> None:
        """認証情報の型不正はHTTPリクエスト前に拒否する"""
        mock_client = self._mock_client()
        mock_response = MagicMock()
        mock_response.status_code = httpx.codes.OK
        mock_response.text = "Login successful"
        mock_response.cookies = {"WIKIDOT_SESSION_ID": "test-session-id"}
        username: Any = value if field == "username" else "test-user"
        password: Any = value if field == "password" else "test-password"

        with (
            patch("wikidot.module.auth.httpx.post", return_value=mock_response) as mock_post,
            pytest.raises(ValueError, match=message),
        ):
            HTTPAuthentication.login(mock_client, username, password)

        mock_post.assert_not_called()
        mock_client.amc_client.header.set_cookie.assert_not_called()

    @pytest.mark.parametrize(
        ("field", "value", "message"),
        [
            ("username", "", "username must not be empty"),
            ("username", "   ", "username must not be empty"),
            ("password", "", "password must not be empty"),
            ("password", "   ", "password must not be empty"),
        ],
    )
    def test_login_rejects_blank_credentials_before_request(self, field: str, value: str, message: str) -> None:
        """空の認証情報はHTTPリクエスト前に拒否する"""
        mock_client = self._mock_client()
        mock_response = MagicMock()
        mock_response.status_code = httpx.codes.OK
        mock_response.text = "Login successful"
        mock_response.cookies = {"WIKIDOT_SESSION_ID": "test-session-id"}
        username = value if field == "username" else "test-user"
        password = value if field == "password" else "test-password"

        with (
            patch("wikidot.module.auth.httpx.post", return_value=mock_response) as mock_post,
            pytest.raises(ValueError, match=message),
        ):
            HTTPAuthentication.login(mock_client, username, password)

        mock_post.assert_not_called()
        mock_client.amc_client.header.set_cookie.assert_not_called()

    @pytest.mark.parametrize("client", [None, True, "test-client", {"username": "test-user"}, object()])
    def test_login_rejects_malformed_client_before_config(self, client: object) -> None:
        """直接ログインはClient以外の親を設定参照前に拒否する"""
        bad_client: Any = client

        with (
            patch("wikidot.module.auth.httpx.post") as mock_post,
            pytest.raises(ValueError, match="client must be a Client"),
        ):
            HTTPAuthentication.login(bad_client, "test-user", "test-password")

        mock_post.assert_not_called()

    @pytest.mark.parametrize("config", [None, object(), {}, "config", True])
    def test_login_rejects_invalid_config_object_before_request(self, config: Any) -> None:
        """認証リクエスト前に不正な設定オブジェクトを拒否する"""
        mock_client = self._mock_client()
        mock_client.amc_client.config = config

        with (
            patch("wikidot.module.auth.httpx.post") as mock_post,
            pytest.raises(ValueError, match="config must be AjaxModuleConnectorConfig"),
        ):
            HTTPAuthentication.login(mock_client, "test-user", "test-password")

        mock_post.assert_not_called()
        mock_client.amc_client.header.get_header.assert_not_called()
        mock_client.amc_client.header.set_cookie.assert_not_called()

    @pytest.mark.parametrize("header", [None, object(), {}, "header", True])
    def test_login_rejects_invalid_header_object_before_request(self, header: Any) -> None:
        """認証リクエスト前に置換されたheader objectを拒否する"""
        mock_client = self._mock_client()
        mock_client.amc_client.header = header

        with (
            patch("wikidot.module.auth.httpx.post") as mock_post,
            pytest.raises(ValueError, match="header must be AjaxRequestHeader"),
        ):
            HTTPAuthentication.login(mock_client, "test-user", "test-password")

        mock_post.assert_not_called()

    def test_login_invalid_credentials(self):
        """認証失敗（ユーザー名/パスワード不一致）"""
        mock_client = self._mock_client()

        mock_response = MagicMock()
        mock_response.status_code = httpx.codes.OK
        mock_response.text = "The login and password do not match"

        with patch("wikidot.module.auth.httpx.post", return_value=mock_response):
            with pytest.raises(SessionCreateException) as exc_info:
                HTTPAuthentication.login(mock_client, "wrong-user", "wrong-password")

            assert "invalid username or password" in str(exc_info.value)

    def test_login_http_error(self):
        """ログイン失敗（HTTPエラー）"""
        mock_client = self._mock_client()

        mock_response = MagicMock()
        mock_response.status_code = httpx.codes.INTERNAL_SERVER_ERROR

        with patch("wikidot.module.auth.httpx.post", return_value=mock_response):
            with pytest.raises(SessionCreateException) as exc_info:
                HTTPAuthentication.login(mock_client, "test-user", "test-password")

            assert "HTTP status code" in str(exc_info.value)

    def test_login_no_session_cookie(self):
        """ログイン失敗（セッションCookieなし）"""
        mock_client = self._mock_client()

        mock_response = MagicMock()
        mock_response.status_code = httpx.codes.OK
        mock_response.text = "Login successful"
        mock_response.cookies = {}  # セッションCookieなし

        with patch("wikidot.module.auth.httpx.post", return_value=mock_response):
            with pytest.raises(SessionCreateException) as exc_info:
                HTTPAuthentication.login(mock_client, "test-user", "test-password")

            assert "invalid cookies" in str(exc_info.value)

    def test_login_blank_session_cookie_fails_without_setting_cookie(self):
        """ログイン失敗（セッションCookieが空）"""
        mock_client = self._mock_client()

        mock_response = MagicMock()
        mock_response.status_code = httpx.codes.OK
        mock_response.text = "Login successful"
        mock_response.cookies = {"WIKIDOT_SESSION_ID": "   "}

        with patch("wikidot.module.auth.httpx.post", return_value=mock_response):
            with pytest.raises(SessionCreateException) as exc_info:
                HTTPAuthentication.login(mock_client, "test-user", "test-password")

            assert "WIKIDOT_SESSION_ID cookie is empty" in str(exc_info.value)

        mock_client.amc_client.header.set_cookie.assert_not_called()

    def test_logout(self):
        """ログアウト成功"""
        mock_client = self._mock_client()
        mock_client.amc_client.header.cookie["wikidot_token7"] = "test-token"

        with patch("wikidot.module.auth.sync_post_with_retry") as mock_post:
            HTTPAuthentication.logout(mock_client)

        mock_post.assert_called_once_with(
            url="https://www.wikidot.com/ajax-module-connector.php",
            data={
                "wikidot_token7": "test-token",
                "action": "Login2Action",
                "event": "logout",
                "moduleName": "Empty",
            },
            headers={},
            timeout=mock_client.amc_client.config.request_timeout,
            attempt_limit=1,
            retry_interval=0,
            max_backoff=0,
            backoff_factor=0,
            raise_for_status=False,
        )
        mock_client.amc_client.request.assert_not_called()
        mock_client.amc_client.header.delete_cookie.assert_called_once_with("WIKIDOT_SESSION_ID")

    def test_logout_uses_explicit_local_base_url(self):
        """明示されたローカルベースURLのAMCへログアウトを送信する"""
        mock_client = self._mock_client()
        mock_client.amc_client.config = AjaxModuleConnectorConfig(
            local_base_url="http://127.0.0.1:4173",
            retry_interval=0,
        )

        with patch("wikidot.module.auth.sync_post_with_retry") as mock_post:
            HTTPAuthentication.logout(mock_client)

        assert mock_post.call_args.kwargs["url"] == "http://127.0.0.1:4173/ajax-module-connector.php"
        mock_client.amc_client.request.assert_not_called()
        mock_client.amc_client.header.delete_cookie.assert_called_once_with("WIKIDOT_SESSION_ID")

    @pytest.mark.parametrize("client", [None, True, "test-client", {"username": "test-user"}, object()])
    def test_logout_rejects_malformed_client_before_header(self, client: object) -> None:
        """直接ログアウトはClient以外の親をheader参照前に拒否する"""
        bad_client: Any = client

        with pytest.raises(ValueError, match="client must be a Client"):
            HTTPAuthentication.logout(bad_client)

    @pytest.mark.parametrize("header", [None, object(), {}, "header", True])
    def test_logout_rejects_invalid_header_object_before_mutation(self, header: Any) -> None:
        """ログアウト前に置換されたheader objectを拒否する"""
        mock_client = self._mock_client()
        mock_client.amc_client.header = header

        with pytest.raises(ValueError, match="header must be AjaxRequestHeader"):
            HTTPAuthentication.logout(mock_client)

        mock_client.amc_client.request.assert_not_called()

    def test_logout_suppresses_errors(self):
        """ログアウト時のエラーが抑制される"""
        mock_client = self._mock_client()

        with patch("wikidot.module.auth.sync_post_with_retry", side_effect=Exception("Network error")):
            # エラーが発生しても例外が送出されない
            HTTPAuthentication.logout(mock_client)

        # Cookieの削除は常に実行される
        mock_client.amc_client.request.assert_not_called()
        mock_client.amc_client.header.delete_cookie.assert_called_once_with("WIKIDOT_SESSION_ID")
