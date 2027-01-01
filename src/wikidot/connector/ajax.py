"""
Module responsible for communication with Wikidot's Ajax Module Connector

This module provides classes and utilities for communicating with
Wikidot site's ajax-module-connector.php. It features async communication,
error handling, and retry functionality.
"""

import asyncio
import ipaddress
import json.decoder
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, overload
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx
from bs4 import BeautifulSoup

from ..common import wd_logger
from ..common.exceptions import (
    AMCHttpStatusCodeException,
    ForbiddenException,
    FormErrorsException,
    NotFoundException,
    ResponseDataException,
    WikidotStatusCodeException,
    WikidotTransportSecurityException,
)
from ..util.async_helper import run_coroutine
from ..util.http import (
    _calculate_retry_delay,
    _validate_optional_callable,
    calculate_backoff,
    sync_get_with_retry,
)
from ..util.stringutil import StringUtil


def _has_session_cookie(cookie: dict[Any, Any]) -> bool:
    return str(cookie.get("WIKIDOT_SESSION_ID", "")).strip() != ""


def _is_side_effecting_amc_body(body: dict[str, Any]) -> bool:
    return "action" in body or "event" in body


def _validate_cookie_name(name: object) -> str:
    if not isinstance(name, str):
        raise TypeError("cookie name must be str")
    if not name or any(char.isspace() or char in "=;" for char in name):
        raise ValueError("cookie name must be a non-empty string without whitespace, '=' or ';'")
    return name


def _validate_cookie_value(value: object) -> str:
    serialized = str(value)
    if any(char.isspace() or char == ";" for char in serialized):
        raise ValueError("cookie value must serialize without whitespace or ';'")
    return serialized


def _has_matching_site_identity(source: str, site_name: str) -> bool:
    id_match = re.search(r"WIKIREQUEST\.info\.siteId\s*=\s*([^;]*);", source)
    unix_name_match = re.search(r'WIKIREQUEST\.info\.siteUnixName\s*=\s*"(.*?)";', source)
    return (
        id_match is not None
        and re.fullmatch(r"[0-9]+", id_match.group(1).strip()) is not None
        and unix_name_match is not None
        and unix_name_match.group(1) == site_name
    )


def _validate_cookie_dict(cookie: object) -> dict[Any, Any]:
    if cookie is None:
        return {}
    if not isinstance(cookie, dict):
        raise ValueError("cookie must be a dictionary")
    return cookie


def _validate_header_value(field_name: str, value: object) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be str")
    if "\r" in value or "\n" in value:
        raise ValueError(f"{field_name} must not contain line breaks")
    return value


#: status values that carry form validation errors as part of the normal
#: control flow (not a transport-level error). See FormErrorsException.
_FORM_ERROR_STATUSES = frozenset({"form_errors", "form_error"})


class AjaxRequestHeader:
    """
    Class for managing request headers used in Ajax Module Connector communication

    Manages Content-Type, User-Agent, Referer, Cookie, etc.,
    and provides functionality to generate appropriate HTTP headers.
    """

    def __init__(
        self,
        content_type: str | None = None,
        user_agent: str | None = None,
        referer: str | None = None,
        cookie: dict | None = None,
    ):
        """
        Initialize AjaxRequestHeader

        Parameters
        ----------
        content_type : str | None, default None
            Content-Type to set. Default value is used if None
        user_agent : str | None, default None
            User-Agent to set. Default value is used if None
        referer : str | None, default None
            Referer to set. Default value is used if None
        cookie : dict | None, default None
            Cookie to set. Empty dict is used if None
        """
        self.content_type: str = (
            "application/x-www-form-urlencoded; charset=UTF-8"
            if content_type is None
            else _validate_header_value("content_type", content_type)
        )
        self.user_agent: str = "WikidotPy" if user_agent is None else _validate_header_value("user_agent", user_agent)
        self.referer: str = (
            "https://www.wikidot.com/" if referer is None else _validate_header_value("referer", referer)
        )
        self.cookie: dict[str, str] = {"wikidot_token7": "123456"}
        self.cookie.update(
            {
                _validate_cookie_name(name): _validate_cookie_value(value)
                for name, value in _validate_cookie_dict(cookie).items()
            }
        )
        return

    def set_cookie(self, name: str, value: Any) -> None:
        """
        Set a cookie

        Parameters
        ----------
        name : str
            Name of the cookie to set
        value : str
            Value of the cookie to set
        """
        self.cookie[_validate_cookie_name(name)] = _validate_cookie_value(value)
        return

    def delete_cookie(self, name: str) -> None:
        """
        Delete a cookie

        Parameters
        ----------
        name : str
            Name of the cookie to delete
        """
        self.cookie.pop(_validate_cookie_name(name), None)
        return

    def get_header(self) -> dict:
        """
        Get the constructed HTTP headers

        Returns
        -------
        dict
            Header dictionary for HTTP requests
        """
        if not isinstance(self.cookie, dict):
            raise ValueError("cookie must be a dictionary")
        return {
            "Content-Type": _validate_header_value("content_type", self.content_type),
            "User-Agent": _validate_header_value("user_agent", self.user_agent),
            "Referer": _validate_header_value("referer", self.referer),
            "Cookie": "".join(
                [
                    f"{_validate_cookie_name(name)}={_validate_cookie_value(value)};"
                    for name, value in self.cookie.items()
                ]
            ),
        }


@dataclass
class AjaxModuleConnectorConfig:
    """
    Data class holding Ajax Module Connector communication settings

    Manages settings such as request timeout, retry count, and concurrent connections.

    Attributes
    ----------
    request_timeout : int, default 20
        Request timeout in seconds
    attempt_limit : int, default 3
        Maximum number of retries on error
    retry_interval : float, default 1.0
        Base retry interval in seconds. Used as the basis for exponential backoff
    max_backoff : float, default 60.0
        Maximum retry interval in seconds
    backoff_factor : float, default 2.0
        Exponential backoff factor (interval is multiplied by this factor for each retry)
    semaphore_limit : int, default 10
        Maximum number of concurrent async requests
    retry_batch_size : int, default 50
        Default batch size for amc_request_with_retry
    retry_max_retries : int, default 3
        Default maximum retry attempts for amc_request_with_retry
    local_base_url : str | None, default None
        Explicit opt-in loopback/local target base URL. Defaults to real Wikidot routing.
    allow_insecure_session_transport_for : str | None, default None
        Exact Wikidot site UNIX name authorized to receive a session cookie over HTTP.
    before_request : Callable[[], None] | None, default None
        Optional callback invoked before every HTTP request attempt.
    on_retry : Callable[[int, int | None, float], None] | None, default None
        Optional callback invoked with (retry_count, status_code, delay_seconds) before every retry sleep.
    """

    request_timeout: int = 20
    attempt_limit: int = 5
    retry_interval: float = 1.0
    max_backoff: float = 60.0
    backoff_factor: float = 2.0
    semaphore_limit: int = 10
    retry_batch_size: int = 50
    retry_max_retries: int = 3
    local_base_url: str | None = None
    allow_insecure_session_transport_for: str | None = None
    before_request: Callable[[], None] | None = None
    on_retry: Callable[[int, int | None, float], None] | None = None

    def __post_init__(self) -> None:
        _validate_positive_number_option("request_timeout", self.request_timeout)
        _validate_positive_int_option("attempt_limit", self.attempt_limit)
        _validate_non_negative_number_option("retry_interval", self.retry_interval)
        _validate_non_negative_number_option("max_backoff", self.max_backoff)
        _validate_non_negative_number_option("backoff_factor", self.backoff_factor)
        _validate_positive_int_option("semaphore_limit", self.semaphore_limit)
        _validate_positive_int_option("retry_batch_size", self.retry_batch_size)
        _validate_non_negative_int_option("retry_max_retries", self.retry_max_retries)
        self.local_base_url = _normalize_local_base_url(self.local_base_url)
        self.allow_insecure_session_transport_for = _validate_optional_insecure_transport_site(
            self.allow_insecure_session_transport_for
        )
        _validate_optional_callable("before_request", self.before_request)
        _validate_optional_callable("on_retry", self.on_retry)


def _validate_amc_config(config: object) -> AjaxModuleConnectorConfig:
    if config is None:
        return AjaxModuleConnectorConfig()
    return _require_amc_config(config)


def _require_amc_config(config: object) -> AjaxModuleConnectorConfig:
    if not isinstance(config, AjaxModuleConnectorConfig):
        raise ValueError("config must be AjaxModuleConnectorConfig")
    return config


def _validate_amc_header(header: object) -> AjaxRequestHeader:
    if not isinstance(header, AjaxRequestHeader):
        raise ValueError("header must be AjaxRequestHeader")
    return header


def _validate_positive_int_option(field_name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be a positive integer")
    if value <= 0:
        raise ValueError(f"{field_name} must be a positive integer")
    return value


def _validate_non_negative_int_option(field_name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be a non-negative integer")
    if value < 0:
        raise ValueError(f"{field_name} must be a non-negative integer")
    return value


def _validate_positive_number_option(field_name: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{field_name} must be a positive number")
    numeric_value = float(value)
    if not math.isfinite(numeric_value) or numeric_value <= 0:
        raise ValueError(f"{field_name} must be a positive number")
    return numeric_value


def _validate_non_negative_number_option(field_name: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{field_name} must be a non-negative number")
    numeric_value = float(value)
    if not math.isfinite(numeric_value) or numeric_value < 0:
        raise ValueError(f"{field_name} must be a non-negative number")
    return numeric_value


def _validate_optional_insecure_transport_site(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("allow_insecure_session_transport_for must be a Wikidot site UNIX name or None")
    try:
        StringUtil.validate_site_unix_name(value)
    except ValueError as exc:
        raise ValueError("allow_insecure_session_transport_for must be a valid Wikidot site UNIX name or None") from exc
    return value


def _normalize_local_base_url(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("local_base_url must be a string or None")
    url = value.strip()
    if url == "":
        raise ValueError("local_base_url must not be empty")

    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or parsed.netloc == "":
        raise ValueError("local_base_url must be an absolute HTTP(S) URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("local_base_url must not contain credentials")
    if parsed.query or parsed.fragment:
        raise ValueError("local_base_url must not contain query or fragment")
    if not _is_loopback_local_hostname(parsed.hostname):
        raise ValueError("local_base_url must target localhost or a loopback IP address")

    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", ""))


def _is_loopback_local_hostname(hostname: str | None) -> bool:
    if hostname is None:
        return False

    hostname = hostname.lower().rstrip(".")
    if hostname == "localhost" or hostname.endswith(".localhost"):
        return True

    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def _local_url(config: AjaxModuleConnectorConfig, path: str) -> str | None:
    local_base_url = _normalize_local_base_url(config.local_base_url)
    if local_base_url is None:
        return None
    return f"{local_base_url}/{path.lstrip('/')}"


def _validate_amc_request_config(
    config: AjaxModuleConnectorConfig,
) -> tuple[
    float,
    int,
    float,
    float,
    float,
    int,
    str | None,
    Callable[[], None] | None,
    Callable[[int, int | None, float], None] | None,
]:
    _validate_optional_callable("before_request", config.before_request)
    _validate_optional_callable("on_retry", config.on_retry)
    return (
        _validate_positive_number_option("request_timeout", config.request_timeout),
        _validate_positive_int_option("attempt_limit", config.attempt_limit),
        _validate_non_negative_number_option("retry_interval", config.retry_interval),
        _validate_non_negative_number_option("backoff_factor", config.backoff_factor),
        _validate_non_negative_number_option("max_backoff", config.max_backoff),
        _validate_positive_int_option("semaphore_limit", config.semaphore_limit),
        _validate_optional_insecure_transport_site(config.allow_insecure_session_transport_for),
        config.before_request,
        config.on_retry,
    )


def _validate_amc_request_bodies(bodies: object) -> list[dict[str, Any]]:
    if not isinstance(bodies, list):
        raise ValueError("bodies must be a list of dictionaries")
    for index, body in enumerate(bodies):
        if not isinstance(body, dict):
            raise ValueError(f"bodies[{index}] must be a dictionary")
    return bodies


def _validate_site_ssl_supported(value: object) -> bool:
    if not isinstance(value, bool):
        raise ValueError("site_ssl_supported must be a boolean")
    return value


def _mask_sensitive_data(body: dict[str, Any]) -> dict[str, Any]:
    """
    Mask sensitive information for log output

    Parameters
    ----------
    body : dict[str, Any]
        Request body to mask

    Returns
    -------
    dict[str, Any]
        Dictionary with sensitive information masked
    """
    redacted_keys = {
        "password",
        "login",
        "WIKIDOT_SESSION_ID",
        "wikidot_token7",
        "lock_secret",
        "source",
        "body",
        "text",
        "subject",
        "title",
        "comment",
        "comments",
        "description",
    }

    def mask_value(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                key: "***MASKED***" if key in redacted_keys else mask_value(nested_value)
                for key, nested_value in value.items()
            }
        if isinstance(value, list):
            return [mask_value(item) for item in value]
        return value

    return mask_value(body)


def _calculate_backoff(
    retry_count: int,
    base_interval: float,
    backoff_factor: float,
    max_backoff: float,
) -> float:
    """
    Calculate exponential backoff interval (with jitter)

    Parameters
    ----------
    retry_count : int
        Current retry count (starting from 1)
    base_interval : float
        Base interval in seconds
    backoff_factor : float
        Backoff factor (interval is multiplied by this factor for each retry)
    max_backoff : float
        Maximum backoff interval in seconds

    Returns
    -------
    float
        Calculated backoff interval in seconds
    """
    retry_count = _validate_positive_int_option("retry_count", retry_count)
    base_interval = _validate_non_negative_number_option("base_interval", base_interval)
    backoff_factor = _validate_non_negative_number_option("backoff_factor", backoff_factor)
    max_backoff = _validate_non_negative_number_option("max_backoff", max_backoff)

    return calculate_backoff(retry_count, base_interval, backoff_factor, max_backoff)


def require_body(response: httpx.Response, module_name: str) -> str:
    """
    Get the "body" field from an AMC response, raising if it is missing

    A nonexistent moduleName does not cause an error on Wikidot's side;
    it responds with HTTP 200 and status "ok" but without a "body" field,
    so a typo in the module name would otherwise pass through silently.
    Callers that require rendered HTML should always go through this
    helper instead of indexing response.json()["body"] directly.

    Parameters
    ----------
    response : httpx.Response
        AMC response expected to carry a "body" field
    module_name : str
        Module name that was requested, used only for the error message

    Returns
    -------
    str
        Value of the "body" field

    Raises
    ------
    ResponseDataException
        If the response has no "body" field
    """
    data = response.json()
    if "body" not in data:
        raise ResponseDataException(f'AMC response for module "{module_name}" is missing "body"')
    return data["body"]


def _encode_amc_body(body: dict[str, Any]) -> dict[str, Any]:
    """
    Rewrite list-valued keys to their bracket form for an AMC request body

    Browsers serialize array parameters via jQuery.param as repeated
    `key[]=v1&key[]=v2`. httpx's `data=` accepts a Mapping whose values may
    be a list, but it reuses the key as-is for each item, producing
    `key=v1&key=v2` (no brackets) instead. Some AMC modules
    (DashboardMessageAction, ManageSiteNewsletterAction/send) expect the
    bracketed form, so list-valued keys are renamed to "key[]" here; httpx's
    own list expansion (see httpx._content.encode_urlencoded_data) then
    produces "key[]=v1&key[]=v2" as desired. The result stays a plain dict
    (still a Mapping) since httpx's data= only supports raw byte content for
    non-Mapping values.

    Parameters
    ----------
    body : dict[str, Any]
        Request body to encode

    Returns
    -------
    dict[str, Any]
        body with list-valued keys renamed to "key[]"; scalar-only bodies
        are returned unchanged
    """
    if not any(isinstance(v, list) for v in body.values()):
        return body

    return {(f"{key}[]" if isinstance(value, list) else key): value for key, value in body.items()}


def _parse_upload_target_response(html: str) -> dict[str, str]:
    """
    Parse the HTML page returned by /default--flow/files__UploadTarget

    Verified against live Wikidot (sandbox-for-codex.wikidot.com) on
    2026-12-22. This endpoint does not respond with the usual AMC JSON
    envelope: it returns a full HTML page with
    `<div id="status">`, `<div id="message">`, `<div id="filename">`, and
    a script calling
    `window.parent.WIKIDOT.modules.PageUploadModule.listeners.fileUploaded`.
    A successful upload has `status=ok` with empty `message` and
    `filename`; failures use a non-ok status such as `no_permission`,
    `size_error`, `zero_size`, or `error`, with the reason in `message`.
    A malformed request can return HTTP 200 with all three elements empty,
    so an absent or empty status is treated as a response error instead of
    being returned as silent empty fields.

    Parameters
    ----------
    html : str
        Raw response body

    Returns
    -------
    dict[str, str]
        Values keyed by "status" / "message" / "filename", for whichever
        of those elements were present in the response

    Raises
    ------
    ResponseDataException
        If the response has no non-empty status field
    """
    soup = BeautifulSoup(html, "lxml")
    result: dict[str, str] = {}
    for key in ("status", "message", "filename"):
        elem = soup.select_one(f"#{key}")
        if elem is not None:
            result[key] = elem.get_text().strip()
    if not result.get("status"):
        raise ResponseDataException("Upload response is missing a non-empty status field")
    return result


class AjaxModuleConnectorClient:
    """
    Client class for communicating with Wikidot's Ajax Module Connector

    Performs HTTP requests to ajax-module-connector.php and processes responses.
    Features async communication, retry processing, and error handling.
    """

    def __init__(
        self,
        site_name: str | None = None,
        config: AjaxModuleConnectorConfig | None = None,
    ):
        """
        Initialize AjaxModuleConnectorClient

        Parameters
        ----------
        site_name : str | None, default None
            Wikidot site name to connect to. "www" is used if None
        config : AjaxModuleConnectorConfig | None, default None
            Communication settings. Default values are used if None
        """
        self.site_name: str = site_name if site_name is not None else "www"
        StringUtil.validate_site_unix_name(self.site_name)
        self.config: AjaxModuleConnectorConfig = _validate_amc_config(config)

        # Check SSL support
        self.ssl_supported: bool = self._check_existence_and_ssl()

        # Initialize headers
        self.header: AjaxRequestHeader = AjaxRequestHeader()

    def _check_existence_and_ssl(self) -> bool:
        """
        Check site existence and SSL support status

        Sends an actual HTTP request to verify site existence and
        determines SSL support status by checking if redirected to HTTPS.

        Returns
        -------
        bool
            True if the site supports SSL, False otherwise

        Raises
        ------
        NotFoundException
            If the specified site does not exist
        """
        local_base_url = _normalize_local_base_url(self.config.local_base_url)
        if local_base_url is not None:
            return urlsplit(local_base_url).scheme == "https"

        if self.site_name == "www":
            return True

        # Probe HTTPS only. A same-site redirect to HTTP records that the site
        # requires the explicit insecure-session compatibility option.
        try:
            response = sync_get_with_retry(
                f"https://{self.site_name}.wikidot.com",
                timeout=self.config.request_timeout,
                attempt_limit=self.config.attempt_limit,
                retry_interval=self.config.retry_interval,
                max_backoff=self.config.max_backoff,
                backoff_factor=self.config.backoff_factor,
                follow_redirects=False,
                raise_for_status=False,
                before_request=self.config.before_request,
                on_retry=self.config.on_retry,
            )
        except httpx.RequestError as exc:
            raise WikidotTransportSecurityException(
                f"Cannot determine a safe transport for Wikidot site: {self.site_name}"
            ) from exc

        # Private sites return their join page with HTTP 404 to anonymous requests.
        # Recognize the site when the HTTPS 404 response embeds a matching site identity.
        if response.status_code == httpx.codes.NOT_FOUND:
            if _has_matching_site_identity(response.text, self.site_name):
                return True
            raise NotFoundException(f"Site is not found: {self.site_name}.wikidot.com")

        if response.status_code >= 400:
            raise WikidotTransportSecurityException(
                f"Cannot determine a safe transport for Wikidot site: {self.site_name}"
            )

        if 300 <= response.status_code < 400:
            location = response.headers.get("Location")
            if location is None:
                raise WikidotTransportSecurityException(
                    f"Cannot determine a safe transport for Wikidot site: {self.site_name}"
                )
            try:
                target = urlsplit(urljoin(str(response.url), location))
                expected_hostname = f"{self.site_name}.wikidot.com"
                invalid_target = (
                    target.hostname != expected_hostname
                    or target.port is not None
                    or target.username is not None
                    or target.password is not None
                    or target.scheme not in {"http", "https"}
                )
            except ValueError as exc:
                raise WikidotTransportSecurityException(
                    f"Cannot determine a safe transport for Wikidot site: {self.site_name}"
                ) from exc
            if invalid_target:
                raise WikidotTransportSecurityException(
                    f"Cannot determine a safe transport for Wikidot site: {self.site_name}"
                )
            return target.scheme == "https"

        return True

    if TYPE_CHECKING:

        @overload
        def request(
            self,
            bodies: list[dict[str, Any]],
            return_exceptions: Literal[False] = False,
            site_name: str | None = None,
            site_ssl_supported: bool | None = None,
        ) -> tuple[httpx.Response, ...]: ...

        @overload
        def request(
            self,
            bodies: list[dict[str, Any]],
            return_exceptions: Literal[True],
            site_name: str | None = None,
            site_ssl_supported: bool | None = None,
        ) -> tuple[httpx.Response | Exception, ...]: ...

    def request(
        self,
        bodies: list[dict[str, Any]],
        return_exceptions: bool = False,
        site_name: str | None = None,
        site_ssl_supported: bool | None = None,
    ) -> tuple[httpx.Response, ...] | tuple[httpx.Response | Exception, ...]:
        """
        Send request to Ajax Module Connector and get response

        Processes multiple requests asynchronously in parallel and automatically retries on error.

        Parameters
        ----------
        bodies : list[dict[str, Any]]
            List of request bodies to send
        return_exceptions : bool, default False
            Whether to return or raise exceptions (True: return, False: raise)
        site_name : str | None, default None
            Target site name. Uses the site name specified at initialization if None
        site_ssl_supported : bool | None, default None
            Site's SSL support status. Uses the result confirmed at initialization if None

        Returns
        -------
        tuple[httpx.Response, ...] | tuple[httpx.Response | Exception, ...]
            Tuple of responses or exceptions (in same order as requests)

        Raises
        ------
        AMCHttpStatusCodeException
            If HTTP status code is not 200 (when return_exceptions is False)
        WikidotStatusCodeException
            If response status is not "ok" (when return_exceptions is False)
        ResponseDataException
            If response is invalid JSON format or empty (when return_exceptions is False)
        """
        if not isinstance(return_exceptions, bool):
            raise ValueError("return_exceptions must be a boolean")
        bodies = _validate_amc_request_bodies(bodies)
        if len(bodies) == 0:
            return ()

        (
            request_timeout,
            attempt_limit,
            retry_interval,
            backoff_factor,
            max_backoff,
            semaphore_limit,
            allow_insecure_session_transport_for,
            before_request,
            on_retry,
        ) = _validate_amc_request_config(_require_amc_config(self.config))
        semaphore_instance = asyncio.Semaphore(semaphore_limit)

        def _notify_retry(retry_count: int, status_code: int | None, delay: float) -> None:
            if on_retry is not None:
                on_retry(retry_count, status_code, delay)

        site_name = site_name if site_name is not None else self.site_name
        site_ssl_supported = site_ssl_supported if site_ssl_supported is not None else self.ssl_supported
        StringUtil.validate_site_unix_name(site_name)
        site_ssl_supported = _validate_site_ssl_supported(site_ssl_supported)

        header = _validate_amc_header(self.header)
        request_headers = header.get_header()
        cookie = header.cookie
        if not isinstance(cookie, dict):
            raise ValueError("cookie must be a dictionary")
        wikidot_token: Any = cookie.get("wikidot_token7", "123456")
        has_session_cookie = _has_session_cookie(cookie)

        request_url = _local_url(self.config, "ajax-module-connector.php")
        trust_env = True
        if request_url is None:
            if has_session_cookie and not site_ssl_supported and allow_insecure_session_transport_for != site_name:
                raise WikidotTransportSecurityException(
                    "Refusing to send WIKIDOT_SESSION_ID over HTTP. "
                    "Set AjaxModuleConnectorConfig(allow_insecure_session_transport_for='<site-unix-name>') "
                    "only for the exact HTTP-only Wikidot site whose plaintext risk is explicitly accepted."
                )
            scheme = "https" if site_ssl_supported else "http"
            request_url = f"{scheme}://{site_name}.wikidot.com/ajax-module-connector.php"
            if has_session_cookie and scheme == "http":
                trust_env = False
        else:
            trust_env = False

        async def _request(_body: dict[str, Any], client: httpx.AsyncClient) -> httpx.Response:
            retry_count = 0
            response: httpx.Response | None = None
            request_body = {"wikidot_token7": wikidot_token, **_body}

            while True:
                response = None
                # Execute request
                try:
                    # Control concurrent execution with Semaphore
                    async with semaphore_instance:
                        if before_request is not None:
                            await asyncio.to_thread(before_request)
                        wd_logger.debug(f"Ajax Request: {request_url} -> {_mask_sensitive_data(request_body)}")
                        response = await client.post(
                            request_url,
                            headers=request_headers,
                            data=_encode_amc_body(request_body),
                            timeout=request_timeout,
                        )
                        if 300 <= response.status_code < 400:
                            raise WikidotTransportSecurityException(
                                f"AMC redirect refused for Wikidot site: {site_name}"
                            )
                        response.raise_for_status()
                except (httpx.HTTPStatusError, httpx.RequestError) as e:
                    # An unrecognized action/event responds with HTTP 500 and an empty
                    # body (PHP-level fatal error), which is indistinguishable from a
                    # transient server error except for these three conditions together.
                    # Retrying it would only waste attempt_limit rounds of backoff, so
                    # fail immediately instead. Requests without "action" (module
                    # rendering only) keep the normal retry behavior below, since a
                    # spike-induced 500 there is otherwise indistinguishable
                    if (
                        isinstance(e, httpx.HTTPStatusError)
                        and response is not None
                        and response.status_code == 500
                        and len(response.content) == 0
                        and "action" in _body
                    ):
                        wd_logger.error(
                            f"AMC request failed: HTTP 500 with empty body "
                            f"(possibly unsupported action/event) -> {_mask_sensitive_data(_body)}"
                        )
                        raise AMCHttpStatusCodeException(
                            "AMC request failed: HTTP 500 with empty body "
                            "(the action/event may not be supported by Wikidot)",
                            500,
                        ) from e

                    # Retry on all request errors (HTTP errors, timeouts, network errors, etc.)
                    # Wikidot server has a relatively high error rate, so retry is essential
                    retry_count += 1

                    # Raise exception if retry limit reached
                    if retry_count >= attempt_limit:
                        error_detail = str(response.status_code) if response is not None else str(e)
                        if (
                            isinstance(e, httpx.HTTPStatusError)
                            and response is not None
                            and response.status_code in {429, 503}
                        ):
                            # Record the server cooldown even though this request has no
                            # attempts left, so shared rate limiters throttle sibling requests.
                            cooldown = _calculate_retry_delay(
                                retry_count - 1,
                                response,
                                retry_interval,
                                backoff_factor,
                                max_backoff,
                            )
                            _notify_retry(retry_count, response.status_code, cooldown)
                        wd_logger.error(f"AMC request failed: {error_detail} -> {_mask_sensitive_data(request_body)}")
                        raise AMCHttpStatusCodeException(
                            f"AMC request failed: {error_detail}",
                            response.status_code if response is not None else 999,
                        ) from e

                    # Retry with exponential backoff interval, honoring Retry-After on 429/503
                    if (
                        isinstance(e, httpx.HTTPStatusError)
                        and response is not None
                        and response.status_code in {429, 503}
                    ):
                        backoff = _calculate_retry_delay(
                            retry_count - 1,
                            response,
                            retry_interval,
                            backoff_factor,
                            max_backoff,
                        )
                    else:
                        backoff = _calculate_backoff(
                            retry_count,
                            retry_interval,
                            backoff_factor,
                            max_backoff,
                        )
                    error_info = str(response.status_code) if response is not None else str(e)
                    wd_logger.info(
                        f"AMC request error: {error_info} "
                        f"(retry: {retry_count}, backoff: {backoff:.2f}s) -> {_mask_sensitive_data(request_body)}"
                    )
                    _notify_retry(retry_count, response.status_code if response is not None else None, backoff)
                    await asyncio.sleep(backoff)
                    continue

                # Parse body as JSON data
                try:
                    _response_body = response.json()
                except json.decoder.JSONDecodeError:
                    # Retry on JSON parse error (e.g., empty response)
                    retry_count += 1
                    if retry_count >= attempt_limit:
                        wd_logger.error(f"AMC responded with non-JSON data -> {_mask_sensitive_data(request_body)}")
                        raise ResponseDataException("AMC responded with non-JSON data") from None

                    backoff = _calculate_backoff(
                        retry_count,
                        retry_interval,
                        backoff_factor,
                        max_backoff,
                    )
                    wd_logger.info(f"AMC responded with non-JSON data (retry: {retry_count}, backoff: {backoff:.2f}s)")
                    _notify_retry(retry_count, response.status_code, backoff)
                    await asyncio.sleep(backoff)
                    continue

                if not isinstance(_response_body, dict):
                    retry_count += 1
                    if retry_count >= attempt_limit:
                        response_type = type(_response_body).__name__
                        wd_logger.error(
                            f"AMC responded with invalid JSON data type: {response_type} -> "
                            f"{_mask_sensitive_data(request_body)}"
                        )
                        raise ResponseDataException(f"AMC responded with invalid JSON data type: {response_type}")

                    backoff = _calculate_backoff(
                        retry_count,
                        retry_interval,
                        backoff_factor,
                        max_backoff,
                    )
                    wd_logger.info(
                        f"AMC responded with invalid JSON data (retry: {retry_count}, backoff: {backoff:.2f}s)"
                    )
                    _notify_retry(retry_count, response.status_code, backoff)
                    await asyncio.sleep(backoff)
                    continue

                # Retry if response is empty
                if _response_body is None or len(_response_body) == 0:
                    retry_count += 1
                    if retry_count >= attempt_limit:
                        wd_logger.error(f"AMC is respond empty data -> {_mask_sensitive_data(request_body)}")
                        raise ResponseDataException("AMC is respond empty data")

                    backoff = _calculate_backoff(
                        retry_count,
                        retry_interval,
                        backoff_factor,
                        max_backoff,
                    )
                    wd_logger.info(f"AMC responded with empty data (retry: {retry_count}, backoff: {backoff:.2f}s)")
                    _notify_retry(retry_count, response.status_code, backoff)
                    await asyncio.sleep(backoff)
                    continue

                if "status" not in _response_body:
                    if _is_side_effecting_amc_body(request_body):
                        wd_logger.error(f"AMC response is missing status field -> {_mask_sensitive_data(request_body)}")
                        raise ResponseDataException("AMC response is missing status field")

                    retry_count += 1
                    if retry_count >= attempt_limit:
                        wd_logger.error(f"AMC response is missing status field -> {_mask_sensitive_data(request_body)}")
                        raise ResponseDataException("AMC response is missing status field")

                    backoff = _calculate_backoff(
                        retry_count,
                        retry_interval,
                        backoff_factor,
                        max_backoff,
                    )
                    wd_logger.info(
                        f"AMC response is missing status field (retry: {retry_count}, backoff: {backoff:.2f}s)"
                    )
                    _notify_retry(retry_count, response.status_code, backoff)
                    await asyncio.sleep(backoff)
                    continue

                if not isinstance(_response_body["status"], str):
                    retry_count += 1
                    if retry_count >= attempt_limit:
                        wd_logger.error(f"AMC response status must be a string -> {_mask_sensitive_data(request_body)}")
                        raise ResponseDataException("AMC response status must be a string")

                    backoff = _calculate_backoff(
                        retry_count,
                        retry_interval,
                        backoff_factor,
                        max_backoff,
                    )
                    wd_logger.info(
                        f"AMC response status must be a string (retry: {retry_count}, backoff: {backoff:.2f}s)"
                    )
                    _notify_retry(retry_count, response.status_code, backoff)
                    await asyncio.sleep(backoff)
                    continue

                # Treat as error if status is not ok
                status = _response_body["status"]
                if status == "try_again" or (status == "not_ok" and not _is_side_effecting_amc_body(request_body)):
                    retry_count += 1
                    if retry_count >= attempt_limit:
                        wd_logger.error(f'AMC is respond status: "{status}" -> {_mask_sensitive_data(request_body)}')
                        raise WikidotStatusCodeException(f'AMC is respond status: "{status}"', status, _response_body)

                    # Honor the server-specified time_to_wait (seconds) when present on
                    # try_again, capped by max_backoff so a server-supplied value can't
                    # stall a request indefinitely. Otherwise fall back to exponential backoff
                    time_to_wait = _response_body.get("time_to_wait") if status == "try_again" else None
                    if isinstance(time_to_wait, (int, float)) and not isinstance(time_to_wait, bool):
                        backoff = min(float(time_to_wait), max_backoff)
                    else:
                        backoff = _calculate_backoff(
                            retry_count,
                            retry_interval,
                            backoff_factor,
                            max_backoff,
                        )
                    wd_logger.info(f'AMC is respond status: "{status}" (retry: {retry_count}, backoff: {backoff:.2f}s)')
                    _notify_retry(retry_count, response.status_code, backoff)
                    await asyncio.sleep(backoff)
                    continue

                elif status == "no_permission":
                    target_str = "unknown"
                    if "moduleName" in request_body:
                        target_str = f"moduleName: {request_body['moduleName']}"
                    elif "action" in request_body:
                        target_str = (
                            f"action: {request_body['action']}/"
                            f"{request_body['event'] if 'event' in request_body else ''}"
                        )
                    raise ForbiddenException(f"Your account has no permission to perform this action: {target_str}")

                # form_errors / form_error is part of the normal control flow for many
                # save operations (form validation failure), not a transport error.
                # Raise the dedicated subclass so callers can read the per-field
                # messages via e.errors instead of only getting a generic message
                elif status in _FORM_ERROR_STATUSES:
                    wd_logger.info(f'AMC is respond status: "{status}" -> {_mask_sensitive_data(request_body)}')
                    raise FormErrorsException(
                        f'AMC is respond error status: "{status}"',
                        status,
                        _response_body,
                    )

                # Treat as error if status is not ok for other cases
                elif status != "ok":
                    wd_logger.error(f'AMC is respond error status: "{status}" -> {_mask_sensitive_data(request_body)}')
                    raise WikidotStatusCodeException(
                        f'AMC is respond error status: "{status}"',
                        status,
                        _response_body,
                    )

                # Return response
                return response

        async def _execute_requests() -> list[httpx.Response | BaseException]:
            async with httpx.AsyncClient(follow_redirects=False, trust_env=trust_env) as client:
                return await asyncio.gather(
                    *[_request(body, client) for body in bodies],
                    return_exceptions=return_exceptions,
                )

        # Execute processing (works safely even in existing loop environments)
        results: list[httpx.Response | BaseException] = run_coroutine(_execute_requests())
        return tuple(
            r if isinstance(r, httpx.Response) else r if isinstance(r, Exception) else Exception(str(r))
            for r in results
        )

    def upload_file(
        self,
        page_id: int,
        filename: str,
        content: bytes,
        *,
        site_name: str | None = None,
        site_ssl_supported: bool | None = None,
        multikey: str | None = None,
    ) -> dict[str, str]:
        """
        Upload a file to a page via the multipart upload endpoint

        Verified against live Wikidot (sandbox-for-codex.wikidot.com) on
        2026-12-22. This is a separate wire path from `request()`: it posts
        multipart/form-data to `/default--flow/files__UploadTarget` (not
        ajax-module-connector.php) and gets back an HTML page, not the usual
        AMC JSON envelope, so it cannot go through `request()`'s JSON
        parsing. Fields are `action=FileAction`, `event=uploadFile`,
        `page_id`, `source=multiflash`, `wikidot_token7` (the session
        cookie's value), optional `multikey`, and the file under `userfile`.
        The multipart body must let httpx generate its own
        `multipart/form-data; boundary=...` Content-Type; reusing the AMC
        form-urlencoded Content-Type corrupts the body and makes the server
        return an empty status. Like `request()`, this enforces the
        `allow_insecure_session_transport_for` opt-in and refuses to send a
        session cookie over plaintext HTTP without an exact-site opt-in.

        Parameters
        ----------
        page_id : int
            ID of the page to attach the file to
        filename : str
            File name as it will appear on the page
        content : bytes
            File content
        site_name : str | None, default None
            Target site name. Uses the site name specified at
            initialization if None
        site_ssl_supported : bool | None, default None
            Site's SSL support status. Uses the result confirmed at
            initialization if None
        multikey : str | None, default None
            Multi-file upload session key. Required by
            FileAction/multiUploadComplete when uploading more than one
            file in the same batch

        Returns
        -------
        dict[str, str]
            Parsed response fields among "status" / "message" / "filename"
            (see _parse_upload_target_response); status is always "ok"

        Raises
        ------
        ResponseDataException
            If the response has no non-empty status field
        ForbiddenException
            If the server returns status "no_permission"
        WikidotStatusCodeException
            If the server returns any other non-ok status (for example
            "size_error", "zero_size", or "error"); `status_code` holds
            the server status and `response` holds the parsed fields
        WikidotTransportSecurityException
            If a session cookie would be sent over HTTP without the
            exact-site `allow_insecure_session_transport_for` opt-in, or
            the upload endpoint redirects
        """
        site_name = site_name if site_name is not None else self.site_name
        site_ssl_supported = site_ssl_supported if site_ssl_supported is not None else self.ssl_supported
        StringUtil.validate_site_unix_name(site_name)
        site_ssl_supported = _validate_site_ssl_supported(site_ssl_supported)

        cookie = self.header.cookie
        if not isinstance(cookie, dict):
            raise ValueError("cookie must be a dictionary")
        wikidot_token: Any = cookie.get("wikidot_token7", "123456")
        has_session_cookie = _has_session_cookie(cookie)

        allow_insecure_session_transport_for = _validate_optional_insecure_transport_site(
            self.config.allow_insecure_session_transport_for
        )
        request_url = _local_url(self.config, "default--flow/files__UploadTarget")
        trust_env = True
        if request_url is None:
            if has_session_cookie and not site_ssl_supported and allow_insecure_session_transport_for != site_name:
                raise WikidotTransportSecurityException(
                    "Refusing to send WIKIDOT_SESSION_ID over HTTP. "
                    "Set AjaxModuleConnectorConfig(allow_insecure_session_transport_for='<site-unix-name>') "
                    "only for the exact HTTP-only Wikidot site whose plaintext risk is explicitly accepted."
                )
            scheme = "https" if site_ssl_supported else "http"
            request_url = f"{scheme}://{site_name}.wikidot.com/default--flow/files__UploadTarget"
            if has_session_cookie and scheme == "http":
                trust_env = False
        else:
            trust_env = False

        data: dict[str, Any] = {
            "action": "FileAction",
            "event": "uploadFile",
            "page_id": page_id,
            "source": "multiflash",
            "wikidot_token7": wikidot_token,
        }
        if multikey is not None:
            data["multikey"] = multikey

        # The shared AMC header is form-urlencoded; for multipart uploads
        # httpx must add its own multipart/form-data boundary instead.
        headers = self.header.get_header()
        headers.pop("Content-Type", None)

        async def _upload() -> httpx.Response:
            async with httpx.AsyncClient(follow_redirects=False, trust_env=trust_env) as client:
                response = await client.post(
                    request_url,
                    headers=headers,
                    data=data,
                    files={"userfile": (filename, content)},
                    timeout=self.config.request_timeout,
                )
                if 300 <= response.status_code < 400:
                    raise WikidotTransportSecurityException(f"Upload redirect refused for Wikidot site: {site_name}")
                response.raise_for_status()
                return response

        response = run_coroutine(_upload())
        result = _parse_upload_target_response(response.text)
        status = result["status"]
        if status == "no_permission":
            permission_message = result.get("message") or status
            raise ForbiddenException(f"File upload failed: {permission_message}")
        if status != "ok":
            error_message = result.get("message")
            detail = f": {error_message}" if error_message else ""
            raise WikidotStatusCodeException(
                f'File upload failed with status: "{status}"{detail}',
                status,
                result,
            )
        return result
