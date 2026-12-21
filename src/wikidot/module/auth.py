import contextlib
from typing import TYPE_CHECKING

import httpx

from ..common.exceptions import SessionCreateException
from ..connector.ajax import AjaxModuleConnectorConfig, AjaxRequestHeader, _local_url
from ..util.http import sync_post_with_retry

if TYPE_CHECKING:
    from .client import Client

# Login retry limit (reduced to prevent account lockout)
LOGIN_RETRY_LIMIT = 3


def _login_request_headers(header: AjaxRequestHeader) -> dict[str, str]:
    request_headers = header.get_header()
    cookie = header.cookie
    if not isinstance(cookie, dict):
        raise ValueError("cookie must be a dictionary")
    login_cookie = {name: value for name, value in cookie.items() if name.lower() != "wikidot_token7"}
    if login_cookie:
        request_headers["Cookie"] = "".join(f"{name}={value};" for name, value in login_cookie.items())
    else:
        request_headers.pop("Cookie", None)
    return request_headers


def _validate_login_text(field: str, value: object) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    if not value.strip():
        raise ValueError(f"{field} must not be empty")
    return value


def _validate_auth_client(client: object) -> "Client":
    from .client import Client

    if not isinstance(client, Client):
        raise ValueError("client must be a Client")
    return client


def _validate_login_config_object(config: object) -> AjaxModuleConnectorConfig:
    if not isinstance(config, AjaxModuleConnectorConfig):
        raise ValueError("config must be AjaxModuleConnectorConfig")
    return config


def _validate_auth_header_object(header: object) -> AjaxRequestHeader:
    if not isinstance(header, AjaxRequestHeader):
        raise ValueError("header must be AjaxRequestHeader")
    return header


class HTTPAuthentication:
    """
    Class that provides HTTP authentication for Wikidot

    Provides static methods for managing login and logout processing.
    """

    @staticmethod
    def login(
        client: "Client",
        username: str,
        password: str,
    ) -> None:
        """
        Log in to Wikidot with username and password

        Parameters
        ----------
        client : Client
            The client instance to connect
        username : str
            The username to log in with
        password : str
            The user's password

        Raises
        ------
        SessionCreateException
            If the login attempt fails (HTTP response code error, credential mismatch, cookie issues, etc.)
        """
        username = _validate_login_text("username", username)
        password = _validate_login_text("password", password)
        client = _validate_auth_client(client)

        # Execute login request with retry (reduced retry limit to prevent account lockout)
        config = _validate_login_config_object(client.amc_client.config)
        header = _validate_auth_header_object(client.amc_client.header)
        login_url = _local_url(config, "default--flow/login__LoginPopupScreen") or (
            "https://www.wikidot.com/default--flow/login__LoginPopupScreen"
        )
        response = sync_post_with_retry(
            url=login_url,
            data={
                "login": username,
                "password": password,
                "action": "Login2Action",
                "event": "login",
            },
            headers=_login_request_headers(header),
            timeout=config.request_timeout,
            attempt_limit=LOGIN_RETRY_LIMIT,
            retry_interval=config.retry_interval,
            max_backoff=config.max_backoff,
            backoff_factor=config.backoff_factor,
            raise_for_status=False,
        )

        # Check status code
        if response.status_code != httpx.codes.OK:
            raise SessionCreateException(
                "Login attempt is failed due to HTTP status code: " + str(response.status_code)
            )

        # Check body
        if "The login and password do not match" in response.text:
            raise SessionCreateException("Login attempt is failed due to invalid username or password")

        # Check cookies
        if "WIKIDOT_SESSION_ID" not in response.cookies:
            raise SessionCreateException("Login attempt is failed due to invalid cookies")

        session_cookie = str(response.cookies["WIKIDOT_SESSION_ID"])
        if not session_cookie.strip():
            raise SessionCreateException("Login attempt is failed because WIKIDOT_SESSION_ID cookie is empty")

        # Set cookies. The login response issues the session's real
        # wikidot_token7 cookie; keep it so later requests (including file
        # uploads) send the session token instead of the placeholder.
        header.set_cookie("WIKIDOT_SESSION_ID", session_cookie)
        token_cookie = response.cookies.get("wikidot_token7")
        if token_cookie is not None:
            token_value = str(token_cookie).strip()
            if token_value:
                header.set_cookie("wikidot_token7", token_value)

    @staticmethod
    def logout(client: "Client") -> None:
        """
        Log out from Wikidot

        Parameters
        ----------
        client : Client
            The client instance to log out

        Notes
        -----
        Errors during the logout process are ignored, and cookie deletion is always performed.
        """
        client = _validate_auth_client(client)
        config = _validate_login_config_object(client.amc_client.config)
        header = _validate_auth_header_object(client.amc_client.header)
        logout_url = (
            _local_url(config, "ajax-module-connector.php") or "https://www.wikidot.com/ajax-module-connector.php"
        )
        request_headers = header.get_header()
        wikidot_token = header.cookie.get("wikidot_token7", "123456")
        with contextlib.suppress(Exception):
            sync_post_with_retry(
                url=logout_url,
                data={
                    "wikidot_token7": wikidot_token,
                    "action": "Login2Action",
                    "event": "logout",
                    "moduleName": "Empty",
                },
                headers=request_headers,
                timeout=config.request_timeout,
                attempt_limit=1,
                retry_interval=0,
                max_backoff=0,
                backoff_factor=0,
                raise_for_status=False,
            )

        header.delete_cookie("WIKIDOT_SESSION_ID")
