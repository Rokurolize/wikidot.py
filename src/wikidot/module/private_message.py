"""
Module for handling Wikidot private messages

This module provides classes and functionality related to Wikidot private messages (PM).
It enables operations such as sending messages, retrieving inbox/sent box, and viewing messages.
"""

import re
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Optional, cast
from urllib.parse import urlsplit

from bs4 import BeautifulSoup, ResultSet, Tag

if sys.version_info >= (3, 11):  # pragma: no cover - Python >=3.11 compatibility branch
    from typing import Self
else:  # pragma: no cover - Python <3.11 compatibility branch
    from typing_extensions import Self

from ..common import exceptions
from ..common.decorators import login_required
from ..connector.ajax import require_body
from ..util.amc_body import omit_falsy
from ..util.parser import odate as odate_parser
from ..util.parser import user as user_parser
from ..util.parser.html import class_values
from ._validation import validate_text_field
from .user import User

if TYPE_CHECKING:
    from .client import Client
    from .user import AbstractUser


def _validate_private_message_recipient(recipient: object) -> User:
    if not isinstance(recipient, User):
        raise ValueError("recipient must be a User")
    if not isinstance(recipient.id, int) or isinstance(recipient.id, bool):
        raise ValueError("recipient.id must be an integer")
    if recipient.id < 0:
        raise ValueError("recipient.id must be non-negative")
    if not isinstance(recipient.name, str):
        raise ValueError("recipient.name must be a string")
    return recipient


def _validate_private_message_id(message_id: object) -> int:
    if not isinstance(message_id, int) or isinstance(message_id, bool):
        raise ValueError("message_id must be an integer")
    if message_id < 0:
        raise ValueError("message_id must be non-negative")
    return message_id


def _validate_private_message_user(field: str, user: object) -> "AbstractUser":
    from .user import AbstractUser

    if not isinstance(user, AbstractUser):
        raise ValueError(f"{field} must be an AbstractUser")
    _validate_private_message_user_id(field, user.id)
    return user


def _validate_private_message_user_id(field: str, user_id: object) -> int | None:
    if user_id is None:
        return None
    if not isinstance(user_id, int) or isinstance(user_id, bool):
        raise ValueError(f"{field}.id must be an integer or None")
    if user_id < 0:
        raise ValueError(f"{field}.id must be non-negative or None")
    return user_id


def _validate_private_message_user_client(client: "Client", field: str, user: "AbstractUser") -> None:
    if user.client is not client:
        raise ValueError(f"{field} must belong to the client")


def _validate_private_message_created_at(created_at: object) -> datetime:
    if not isinstance(created_at, datetime):
        raise ValueError("created_at must be a datetime")
    return created_at


def _validate_private_message_ids(message_ids: object) -> list[int]:
    if not isinstance(message_ids, list):
        raise ValueError("message_ids must be a list")
    if any(not isinstance(message_id, int) or isinstance(message_id, bool) for message_id in message_ids):
        raise ValueError("message_ids list entries must be integers")
    if any(message_id < 0 for message_id in message_ids):
        raise ValueError("message_ids list entries must be non-negative")
    return cast(list[int], message_ids)


def _validate_private_message_client(client: object) -> "Client":
    from .client import Client

    if not isinstance(client, Client):
        raise ValueError("client must be a Client")
    return client


def _validate_private_message_retry_batch_size(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError(f"batch_size must be a positive integer, got {value}")
    return value


def _validate_private_message_retry_max_retries(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"max_retries must be a non-negative integer, got {value}")
    return value


def _require_private_message_retry_response_count(
    responses: object,
    expected_count: int,
    batch_start: int,
    attempt: int,
) -> tuple[Any, ...]:
    if not isinstance(responses, tuple | list):
        raise exceptions.UnexpectedException(
            "Private message retry response count mismatch "
            f"(expected={expected_count}, actual={type(responses).__name__}, batch_start={batch_start}, attempt={attempt})"
        )
    if len(responses) != expected_count:
        raise exceptions.UnexpectedException(
            "Private message retry response count mismatch "
            f"(expected={expected_count}, actual={len(responses)}, batch_start={batch_start}, attempt={attempt})"
        )
    return tuple(responses)


def _require_private_message_send_action_status(recipient: "User", event: str, data: object) -> str:
    if not isinstance(data, dict):
        raise exceptions.NoElementException(
            f"Private message send action response is malformed for recipient: {recipient.name} "
            f"(id={recipient.id}, event={event}, expected=dict, actual={type(data).__name__})"
        )

    try:
        status = data["status"]
    except KeyError as exc:
        raise exceptions.NoElementException(
            f"Private message send action response is malformed for recipient: {recipient.name} "
            f"(id={recipient.id}, event={event}, field=status)"
        ) from exc

    if not isinstance(status, str):
        raise exceptions.NoElementException(
            f"Private message send action response is malformed for recipient: {recipient.name} "
            f"(id={recipient.id}, event={event}, field=status, expected=str, actual={type(status).__name__})"
        )

    if status != "ok":
        raise exceptions.WikidotStatusCodeException(
            f"Failed to send private message to recipient: {recipient.name}, event: {event}",
            status,
        )
    return status


def _validate_private_message_collection_messages(messages: object) -> list["PrivateMessage"]:
    if messages is None:
        return []
    if not isinstance(messages, list):
        raise ValueError("messages must be a list or None")
    if any(not isinstance(message, PrivateMessage) for message in messages):
        raise ValueError("messages list entries must be PrivateMessage")
    return cast(list["PrivateMessage"], messages)


def _odate_class_value(odate_element: Tag) -> str:
    values = class_values(odate_element)
    return next((value for value in values if "time_" in value), " ".join(values))


def _user_onclick_value(user_element: Tag) -> str:
    link_element = user_element.find("a", recursive=False)
    if isinstance(link_element, Tag):
        onclick = link_element.get("onclick")
        if onclick is not None:
            return str(onclick)
    return user_element.get_text(" ", strip=True)


def _parse_message_user(client: "Client", user_element: Tag, parse_context: str, field: str) -> Any:
    try:
        return user_parser(client, user_element)
    except ValueError as exc:
        raise exceptions.NoElementException(
            f"Message {field} user is malformed {parse_context}, "
            f"field={field}, value={_user_onclick_value(user_element)}"
        ) from exc


@dataclass
class PrivateMessageFetchFailure:
    """
    A message that could not be fetched, with the ID it was requested by

    Attributes
    ----------
    id : int
        Requested message ID
    error : Exception
        The error that made this message unfetchable (transport or parse failure)
    """

    id: int
    error: Exception


class PrivateMessageCollection(list["PrivateMessage"]):
    """
    Base class representing a collection of private messages

    A list extension class for storing multiple private messages and performing batch operations.
    Inherited to represent specific message groups such as inbox or sent box.

    Attributes
    ----------
    failures : list[PrivateMessageFetchFailure]
        Messages that could not be fetched when this collection was built.
        A single unfetchable message no longer fails the whole fetch: it is
        skipped and reported here instead, so callers processing the
        successful messages must check this to know the fetch was partial.
    """

    def __init__(
        self,
        messages: "Iterable[PrivateMessage] | None" = None,
        failures: "list[PrivateMessageFetchFailure] | None" = None,
    ) -> None:
        """
        Initialization method

        Parameters
        ----------
        messages : Iterable[PrivateMessage] | None, default None
            Private messages to store
        failures : list[PrivateMessageFetchFailure] | None, default None
            Per-message fetch failures recorded during partial-success retrieval
        """
        super().__init__(_validate_private_message_collection_messages(messages))
        self.failures: list[PrivateMessageFetchFailure] = list(failures) if failures is not None else []

    def __str__(self) -> str:
        """
        String representation of the object

        Returns
        -------
        str
            String representation of the message collection
        """
        return f"{self.__class__.__name__}({len(self)} messages)"

    def __iter__(self) -> Iterator["PrivateMessage"]:
        """
        Iterator that returns messages in the collection sequentially

        Returns
        -------
        Iterator[PrivateMessage]
            Iterator of message objects
        """
        return super().__iter__()

    def find(self, id: int) -> Optional["PrivateMessage"]:
        """
        Retrieve a message with the specified ID

        Parameters
        ----------
        id : int
            The ID of the message to retrieve

        Returns
        -------
        PrivateMessage | None
            The retrieved message object, or None if not found
        """
        if not isinstance(id, int) or isinstance(id, bool):
            raise ValueError("id must be an integer")

        for message in self:
            if _validate_private_message_id(message.id) == id:
                return message

        return None

    @staticmethod
    def _amc_request_with_retry(client: "Client", bodies: list[dict[str, Any]]) -> tuple[Any | None, ...]:
        config = getattr(client.amc_client, "config", None)
        batch_size = _validate_private_message_retry_batch_size(getattr(config, "retry_batch_size", 50))
        max_retries = _validate_private_message_retry_max_retries(getattr(config, "retry_max_retries", 3))

        def should_retry(response: Any) -> bool:
            if not isinstance(response, Exception):
                return False
            return not (
                isinstance(response, exceptions.ForbiddenException)
                or (
                    isinstance(response, exceptions.WikidotStatusCodeException) and response.status_code == "no_message"
                )
            )

        all_results: list[Any | None] = []

        for batch_start in range(0, len(bodies), batch_size):
            batch = bodies[batch_start : batch_start + batch_size]
            responses = _require_private_message_retry_response_count(
                client.amc_client.request(batch, return_exceptions=True),
                len(batch),
                batch_start,
                0,
            )
            batch_results: list[Any | None] = []
            failed_indices: list[int] = []

            for index, response in enumerate(responses):
                batch_results.append(response)
                if should_retry(response):
                    failed_indices.append(index)

            for _attempt in range(max_retries):
                if not failed_indices:
                    break

                retry_responses = client.amc_client.request(
                    [batch[index] for index in failed_indices],
                    return_exceptions=True,
                )
                retry_responses = _require_private_message_retry_response_count(
                    retry_responses,
                    len(failed_indices),
                    batch_start,
                    _attempt + 1,
                )
                still_failed_indices: list[int] = []

                for retry_index, retry_response in enumerate(retry_responses):
                    result_index = failed_indices[retry_index]
                    batch_results[result_index] = retry_response
                    if should_retry(retry_response):
                        still_failed_indices.append(result_index)

                failed_indices = still_failed_indices

            for index in failed_indices:
                batch_results[index] = None

            all_results.extend(batch_results)

        return tuple(all_results)

    @staticmethod
    def _is_inside_message_row(element: Tag) -> bool:
        for ancestor in element.parents:
            if ancestor.name == "tr" and "message" in class_values(ancestor):
                return True
        return False

    @staticmethod
    def _message_list_parse_context(module_name: str, page: int, row_index: int) -> str:
        return f"for module: {module_name} (page={page}, row={row_index})"

    @staticmethod
    def _parse_message_list_message_id(module_name: str, page: int, row_index: int, data_href: object) -> int:
        data_href_text = str(data_href)
        parse_context = PrivateMessageCollection._message_list_parse_context(module_name, page, row_index)
        try:
            data_href_parts = urlsplit(data_href_text)
        except ValueError as exc:
            raise exceptions.NoElementException(
                f"Message ID is malformed in data-href: {data_href_text} {parse_context}"
            ) from exc
        data_href_host = data_href_parts.hostname.lower() if data_href_parts.hostname is not None else None
        message_id_match = re.fullmatch(r"/?account/messages/view/([0-9]+)/?", data_href_parts.path)
        hash_message_id_match = re.fullmatch(r"/(?:sent|inbox)/([0-9]+)", data_href_parts.fragment)
        hash_route_path = data_href_parts.path.rstrip("/")
        hash_route_allowed = hash_message_id_match is not None and hash_route_path in ("", "/", "/account/messages")
        href_has_digits = re.search(r"\d+", data_href_text) is not None
        malformed_href = (
            data_href_parts.scheme not in ("", "http", "https")
            or (data_href_parts.scheme in ("http", "https") and data_href_parts.netloc == "")
            or (data_href_parts.netloc != "" and data_href_host != "www.wikidot.com")
        )
        if href_has_digits and (malformed_href or (message_id_match is None and not hash_route_allowed)):
            raise exceptions.NoElementException(
                f"Message ID is malformed in data-href: {data_href_text} {parse_context}"
            )

        if hash_message_id_match is not None:
            try:
                return int(hash_message_id_match.group(1))
            except ValueError as exc:
                raise exceptions.NoElementException(
                    f"Message ID is malformed in data-href: {data_href_text} {parse_context}"
                ) from exc

        if message_id_match is not None:
            try:
                return int(message_id_match.group(1))
            except ValueError as exc:
                raise exceptions.NoElementException(
                    f"Message ID is malformed in data-href: {data_href_text} {parse_context}"
                ) from exc

        raise exceptions.NoElementException(f"Message ID is not found in data-href: {data_href_text} {parse_context}")

    @staticmethod
    def _message_list_fetch_context(module_name: str, page: int) -> str:
        return f"for module: {module_name}, page: {page}"

    @staticmethod
    def _message_list_response_body(response: Any, module_name: str, page: int) -> str:
        data = response.json()
        if not isinstance(data, dict):
            raise exceptions.NoElementException(
                "Message list response payload is malformed "
                f"{PrivateMessageCollection._message_list_fetch_context(module_name, page)} "
                f"(expected=dict, actual={type(data).__name__})"
            )
        response_body = data.get("body")
        if response_body is None:
            raise exceptions.NoElementException(
                "Message list response body is not found "
                f"{PrivateMessageCollection._message_list_fetch_context(module_name, page)}"
            )
        if not isinstance(response_body, str):
            raise exceptions.NoElementException(
                "Message list response body is malformed "
                f"{PrivateMessageCollection._message_list_fetch_context(module_name, page)} "
                f"(field=body, expected=str, actual={type(response_body).__name__})"
            )
        return response_body

    @staticmethod
    def _parse_message_list_pager_page(module_name: str, page_text: str) -> int | None:
        if re.fullmatch(r"[0-9]+", page_text) is not None:
            try:
                return int(page_text)
            except ValueError as exc:
                raise exceptions.NoElementException(
                    "Message list pager page is malformed "
                    f"{PrivateMessageCollection._message_list_fetch_context(module_name, 1)} "
                    f"(field=page, value={page_text})"
                ) from exc

        if page_text.isdigit():
            raise exceptions.NoElementException(
                "Message list pager page is malformed "
                f"{PrivateMessageCollection._message_list_fetch_context(module_name, 1)} "
                f"(field=page, value={page_text})"
            )

        return None

    @staticmethod
    def _message_detail_fetch_context(module_name: str, message_id: int) -> str:
        return f"for module: {module_name}, message: {message_id}"

    @staticmethod
    def _pager_targets_from_html(html: BeautifulSoup) -> list[Tag]:
        for pager in html.select("div.pager"):
            if PrivateMessageCollection._is_inside_message_row(pager):
                continue
            return list(pager.select("span.target"))
        return []

    @staticmethod
    def from_ids(client: "Client", message_ids: list[int]) -> "PrivateMessageCollection":
        """
        Retrieve a collection of message objects from a list of message IDs

        Batch retrieves messages with the specified IDs and returns them as a collection.

        Partial-success contract: a message that fails to fetch (per-request
        transport error, missing body, or unparseable markup) is skipped and
        reported in the returned collection's ``failures``, in request order,
        so one broken message cannot block the rest. Successful messages keep
        the input ID order. If every message fails, the return value is still
        a normal (empty) collection with all IDs in ``failures``. Only
        systemic failures (login missing) raise.

        Parameters
        ----------
        client : Client
            Client instance
        message_ids : list[int]
            List of message IDs to retrieve

        Returns
        -------
        PrivateMessageCollection
            Collection of retrieved messages (check ``failures`` for skipped IDs)

        Raises
        ------
        LoginRequiredException
            If not logged in
        """
        message_ids = _validate_private_message_ids(message_ids)
        if len(message_ids) == 0:
            return PrivateMessageCollection([])
        client = _validate_private_message_client(client)

        client.login_check()

        unique_message_ids: list[int] = []
        seen_message_ids: set[int] = set()
        for message_id in message_ids:
            if message_id in seen_message_ids:
                continue
            seen_message_ids.add(message_id)
            unique_message_ids.append(message_id)

        message_detail_module_name = "dashboard/messages/DMViewMessageModule"
        bodies = []

        for message_id in unique_message_ids:
            bodies.append(
                {
                    "item": message_id,
                    "moduleName": message_detail_module_name,
                }
            )

        responses = PrivateMessageCollection._amc_request_with_retry(client, bodies)

        parsed_messages_by_id: dict[int, tuple[Any, Any, str, str, datetime]] = {}
        failed_by_id: dict[int, Exception] = {}
        failures: list[PrivateMessageFetchFailure] = []

        for index, response in enumerate(responses):
            message_id = unique_message_ids[index]
            fetch_context = PrivateMessageCollection._message_detail_fetch_context(
                message_detail_module_name, message_id
            )

            try:
                if isinstance(response, exceptions.WikidotStatusCodeException) and response.status_code == "no_message":
                    raise exceptions.ForbiddenException(f"Failed to get private message {fetch_context}") from response

                if response is None:
                    raise exceptions.UnexpectedException(f"Cannot retrieve private message {fetch_context}")

                if isinstance(response, Exception):
                    raise response

                data = response.json()
                if not isinstance(data, dict):
                    raise exceptions.NoElementException(
                        f"Message response payload is malformed {fetch_context} "
                        f"(expected=dict, actual={type(data).__name__})"
                    )
                response_body = data.get("body")
                if response_body is None:
                    raise exceptions.NoElementException(f"Message response body is not found {fetch_context}")
                if not isinstance(response_body, str):
                    raise exceptions.NoElementException(
                        f"Message response body is malformed {fetch_context} "
                        f"(field=body, expected=str, actual={type(response_body).__name__})"
                    )
                html = BeautifulSoup(response_body, "lxml")

                message_element = html.select_one("div.pmessage")
                if message_element is None:
                    raise exceptions.NoElementException(f"Message element is not found {fetch_context}")
                header_element = message_element.select_one(":scope > div.header")
                if header_element is None:
                    raise exceptions.NoElementException(f"Message header element is not found {fetch_context}")

                user_elements = header_element.select("span.printuser")
                if len(user_elements) != 2:
                    raise exceptions.NoElementException(f"Expected sender and recipient elements {fetch_context}")
                sender, recipient = user_elements

                subject_element = header_element.select_one("span.subject")
                body_element = message_element.select_one(":scope > div.body")
                odate_element = header_element.select_one("span.odate")
                if subject_element is None:
                    raise exceptions.NoElementException(
                        f"Message subject element is not found {fetch_context}, field=subject"
                    )
                if body_element is None:
                    raise exceptions.NoElementException(
                        f"Message body element is not found {fetch_context}, field=body"
                    )
                if odate_element is None:
                    raise exceptions.NoElementException(
                        f"Message odate element is not found {fetch_context}, field=odate"
                    )

                try:
                    created_at = odate_parser(odate_element)
                except ValueError as exc:
                    raise exceptions.NoElementException(
                        f"Message odate value is malformed {fetch_context}, "
                        f"field=odate, value={_odate_class_value(odate_element)}"
                    ) from exc

                # div.body には本文の前に返信/削除ボタン（div.message-actions）が
                # 埋め込まれている（markup採取 2026-08-05）ため、除去してから抽出する
                for actions_element in body_element.select("div.message-actions"):
                    actions_element.decompose()
                for block in body_element.find_all(["p", "div", "li", "blockquote"]):
                    next_sibling = block.next_sibling
                    if isinstance(next_sibling, Tag) and next_sibling.name in {
                        "p",
                        "div",
                        "li",
                        "blockquote",
                    }:
                        block.insert_after(" ")

                parsed_messages_by_id[message_id] = (
                    _parse_message_user(client, sender, fetch_context, "sender"),
                    _parse_message_user(client, recipient, fetch_context, "recipient"),
                    subject_element.get_text(" ", strip=True),
                    body_element.get_text().strip(),
                    created_at,
                )
            except Exception as error:
                failed_by_id[message_id] = error

        messages = []
        for message_id in message_ids:
            if message_id in failed_by_id:
                failures.append(PrivateMessageFetchFailure(id=message_id, error=failed_by_id[message_id]))
                continue
            sender, recipient, subject, body, created_at = parsed_messages_by_id[message_id]
            messages.append(
                PrivateMessage(
                    client=client,
                    id=message_id,
                    sender=sender,
                    recipient=recipient,
                    subject=subject,
                    body=body,
                    created_at=created_at,
                )
            )

        return PrivateMessageCollection(messages, failures=failures)

    @staticmethod
    @login_required
    def _acquire(client: "Client", module_name: str) -> "PrivateMessageCollection":
        """
        Internal method to retrieve private messages from a specific module

        Common method for retrieving message lists such as inbox or sent box.
        If pagination exists, retrieves from all pages.

        Parameters
        ----------
        client : Client
            Client instance
        module_name : str
            Module name to retrieve messages from

        Returns
        -------
        PrivateMessageCollection
            Collection of retrieved messages

        Raises
        ------
        LoginRequiredException
            If not logged in
        """
        # pager取得
        first_response = PrivateMessageCollection._amc_request_with_retry(client, [{"moduleName": module_name}])[0]
        if first_response is None:
            raise exceptions.UnexpectedException(
                f"Cannot retrieve private messages {PrivateMessageCollection._message_list_fetch_context(module_name, 1)}"
            )
        if isinstance(first_response, Exception):
            raise first_response

        first_body = PrivateMessageCollection._message_list_response_body(first_response, module_name, 1)
        first_html = BeautifulSoup(first_body, "lxml")
        # pagerの最後から2番目の要素を取得
        # pageが存在しない場合は1ページのみ
        pager = PrivateMessageCollection._pager_targets_from_html(first_html)
        max_page = 1
        for pager_target in reversed(pager):
            page_text = pager_target.get_text(strip=True)
            parsed_page = PrivateMessageCollection._parse_message_list_pager_page(module_name, page_text)
            if parsed_page is not None:
                max_page = parsed_page
                break

        if max_page > 1:
            # メッセージ取得
            page_numbers = list(range(2, max_page + 1))
            additional_responses = PrivateMessageCollection._amc_request_with_retry(
                client,
                [{"page": page, "moduleName": module_name} for page in page_numbers],
            )
            responses = (first_response, *additional_responses)
            response_pages = (1, *page_numbers)
        else:
            responses = (first_response,)
            response_pages = (1,)

        message_ids = []
        seen_message_ids: set[int] = set()
        for page, response in zip(response_pages, responses, strict=True):
            if response is None:
                raise exceptions.UnexpectedException(
                    "Cannot retrieve private messages "
                    f"{PrivateMessageCollection._message_list_fetch_context(module_name, page)}"
                )
            if isinstance(response, Exception):
                raise response
            if page == 1:
                html = first_html
            else:
                body = PrivateMessageCollection._message_list_response_body(response, module_name, page)
                html = BeautifulSoup(body, "lxml")
            row_index = 0
            for message_row in html.select("tr.message"):
                if PrivateMessageCollection._is_inside_message_row(message_row):
                    continue

                row_index += 1
                parse_context = PrivateMessageCollection._message_list_parse_context(module_name, page, row_index)
                data_href = message_row.get("data-href")
                if data_href is None:
                    raise exceptions.NoElementException(f"Message data-href attribute is not found {parse_context}")

                message_id = PrivateMessageCollection._parse_message_list_message_id(
                    module_name, page, row_index, data_href
                )
                if message_id in seen_message_ids:
                    continue
                seen_message_ids.add(message_id)
                message_ids.append(message_id)

        return PrivateMessageCollection.from_ids(client, message_ids)

    @classmethod
    def _factory_from_ids(cls, client: "Client", message_ids: list[int]) -> Self:
        """
        Generic factory method to retrieve message collection from a list of message IDs

        Parameters
        ----------
        client : Client
            Client instance
        message_ids : list[int]
            List of message IDs to retrieve

        Returns
        -------
        cls
            Instance of the calling class
        """
        collection = PrivateMessageCollection.from_ids(client, message_ids)
        return cls(collection, failures=collection.failures)

    @classmethod
    def _factory_acquire(cls, client: "Client", module_name: str) -> Self:
        """
        Generic factory method to retrieve messages from a specified module

        Parameters
        ----------
        client : Client
            Client instance
        module_name : str
            Module name to use for retrieval

        Returns
        -------
        cls
            Instance of the calling class

        Raises
        ------
        LoginRequiredException
            If not logged in
        """
        client = _validate_private_message_client(client)
        collection = PrivateMessageCollection._acquire(client, module_name)
        return cls(collection, failures=collection.failures)

    @staticmethod
    @login_required
    def mark_as_read(client: "Client", message_ids: list[int]) -> None:
        """
        Mark messages as read

        Wraps `DashboardMessageAction/setAsReaded` (the misspelling is
        Wikidot's own event name on the wire and is intentionally kept
        as-is here; only this Python method name uses correct spelling).

        Parameters
        ----------
        client : Client
            Client instance
        message_ids : list[int]
            IDs of the messages to mark as read

        Raises
        ------
        LoginRequiredException
            If not logged in
        """
        client.amc_client.request(
            [
                {
                    "action": "DashboardMessageAction",
                    "event": "setAsReaded",
                    "selected": message_ids,
                    "moduleName": "Empty",
                }
            ]
        )

    @staticmethod
    @login_required
    def mark_as_unread(client: "Client", message_ids: list[int]) -> None:
        """
        Mark messages as unread

        Wraps `DashboardMessageAction/setAsUnreaded`.

        Parameters
        ----------
        client : Client
            Client instance
        message_ids : list[int]
            IDs of the messages to mark as unread

        Raises
        ------
        LoginRequiredException
            If not logged in
        """
        client.amc_client.request(
            [
                {
                    "action": "DashboardMessageAction",
                    "event": "setAsUnreaded",
                    "selected": message_ids,
                    "moduleName": "Empty",
                }
            ]
        )

    @staticmethod
    @login_required
    def remove_messages(client: "Client", message_ids: list[int]) -> None:
        """
        Delete messages

        Wraps `DashboardMessageAction/removeMessages`.

        Parameters
        ----------
        client : Client
            Client instance
        message_ids : list[int]
            IDs of the messages to delete

        Raises
        ------
        LoginRequiredException
            If not logged in
        """
        client.amc_client.request(
            [
                {
                    "action": "DashboardMessageAction",
                    "event": "removeMessages",
                    "messages": message_ids,
                    "moduleName": "Empty",
                }
            ]
        )


class PrivateMessageInbox(PrivateMessageCollection):
    """
    Class representing a collection of received private messages

    A specialized class of PrivateMessageCollection for storing and operating
    on private messages in the inbox.
    """

    @classmethod
    def from_ids(cls, client: "Client", message_ids: list[int]) -> "PrivateMessageInbox":
        """
        Retrieve inbox message collection from a list of message IDs

        Parameters
        ----------
        client : Client
            Client instance
        message_ids : list[int]
            List of message IDs to retrieve

        Returns
        -------
        PrivateMessageInbox
            Collection of inbox messages
        """
        return cls._factory_from_ids(client, message_ids)

    @classmethod
    def acquire(cls, client: "Client") -> "PrivateMessageInbox":
        """
        Retrieve all inbox messages for the logged-in user

        Parameters
        ----------
        client : Client
            Client instance

        Returns
        -------
        PrivateMessageInbox
            Collection of inbox messages

        Raises
        ------
        LoginRequiredException
            If not logged in
        """
        return cast(Self, cls._factory_acquire(client, "dashboard/messages/DMInboxModule"))


class PrivateMessageSentBox(PrivateMessageCollection):
    """
    Class representing a collection of sent private messages

    A specialized class of PrivateMessageCollection for storing and operating
    on private messages in the sent box.
    """

    @classmethod
    def from_ids(cls, client: "Client", message_ids: list[int]) -> "PrivateMessageSentBox":
        """
        Retrieve sent box message collection from a list of message IDs

        Parameters
        ----------
        client : Client
            Client instance
        message_ids : list[int]
            List of message IDs to retrieve

        Returns
        -------
        PrivateMessageSentBox
            Collection of sent box messages
        """
        return cls._factory_from_ids(client, message_ids)

    @classmethod
    def acquire(cls, client: "Client") -> "PrivateMessageSentBox":
        """
        Retrieve all sent box messages for the logged-in user

        Parameters
        ----------
        client : Client
            Client instance

        Returns
        -------
        PrivateMessageSentBox
            Collection of sent box messages

        Raises
        ------
        LoginRequiredException
            If not logged in
        """
        return cast(Self, cls._factory_acquire(client, "dashboard/messages/DMSentModule"))


@dataclass
class PrivateMessage:
    """
    Class representing a Wikidot private message

    Holds information about private messages exchanged between users.
    Provides basic information such as sender, recipient, subject, and body.

    Attributes
    ----------
    client : Client
        Client instance
    id : int
        Message ID
    sender : AbstractUser
        Sender of the message
    recipient : AbstractUser
        Recipient of the message
    subject : str
        Subject of the message
    body : str
        Body of the message
    created_at : datetime
        Creation date and time of the message
    """

    client: "Client"
    id: int
    sender: "AbstractUser"
    recipient: "AbstractUser"
    subject: str
    body: str
    created_at: datetime

    def __post_init__(self) -> None:
        self.id = _validate_private_message_id(self.id)
        self.client = _validate_private_message_client(self.client)
        self.sender = _validate_private_message_user("sender", self.sender)
        self.recipient = _validate_private_message_user("recipient", self.recipient)
        _validate_private_message_user_client(self.client, "sender", self.sender)
        _validate_private_message_user_client(self.client, "recipient", self.recipient)
        self.subject = validate_text_field("subject", self.subject)
        self.body = validate_text_field("body", self.body)
        self.created_at = _validate_private_message_created_at(self.created_at)

    def __str__(self) -> str:
        """
        String representation of the object

        Returns
        -------
        str
            String representation of the message
        """
        return f"PrivateMessage(id={self.id}, sender={self.sender}, recipient={self.recipient}, subject={self.subject})"

    @staticmethod
    def from_id(client: "Client", message_id: int) -> "PrivateMessage":
        """
        Retrieve a message object from a message ID

        Parameters
        ----------
        client : Client
            Client instance
        message_id : int
            Message ID to retrieve

        Returns
        -------
        PrivateMessage
            Retrieved message object

        Raises
        ------
        LoginRequiredException
            If not logged in
        ForbiddenException
            If no permission to access the message
        NoElementException
            If message not found
        """
        message_id = _validate_private_message_id(message_id)
        collection = PrivateMessageCollection.from_ids(client, [message_id])
        if collection:
            return collection[0]

        # from_ids is partial-success: a single-message failure comes back
        # recorded on the collection, not raised, so surface it here
        for failure in collection.failures:
            if failure.id == message_id:
                raise failure.error
        raise exceptions.NoElementException(f"Message not found: {message_id}")

    @staticmethod
    def send(client: "Client", recipient: "User", subject: str, body: str) -> None:
        """
        Send a private message

        Parameters
        ----------
        client : Client
            Client instance
        recipient : User
            Recipient of the message
        subject : str
            Subject of the message
        body : str
            Body of the message

        Raises
        ------
        LoginRequiredException
            If not logged in
        """
        subject = validate_text_field("subject", subject)
        body = validate_text_field("body", body)
        recipient = _validate_private_message_recipient(recipient)
        client = _validate_private_message_client(client)
        _validate_private_message_user_client(client, "recipient", recipient)
        client.login_check()

        response = client.amc_client.request(
            [
                {
                    "source": body,
                    "subject": subject,
                    "to_user_id": recipient.id,
                    "action": "DashboardMessageAction",
                    "event": "send",
                    "moduleName": "Empty",
                }
            ]
        )[0]
        _require_private_message_send_action_status(recipient, "send", response.json())

    @staticmethod
    @login_required
    def save_draft(client: "Client", subject: str, body: str, recipient: Optional["User"] = None) -> None:
        """
        Save a private message draft

        Parameters
        ----------
        client : Client
            Client instance
        subject : str
            Draft subject
        body : str
            Draft body
        recipient : User | None, default None
            Intended recipient. May be omitted (the real form allows a
            draft with no recipient selected yet)

        Raises
        ------
        LoginRequiredException
            If not logged in
        """
        client.amc_client.request(
            [
                {
                    "action": "DashboardMessageAction",
                    "event": "saveDraft",
                    "source": body,
                    "subject": subject,
                    "moduleName": "Empty",
                    **omit_falsy(to_user_id=recipient.id if recipient is not None else False),
                }
            ]
        )

    @staticmethod
    @login_required
    def check_can_send(client: "Client", user: "AbstractUser") -> None:
        """
        Check whether the account is allowed to send a private message to a user

        Wraps `DashboardMessageAction/checkCan`. Does not return a boolean:
        only the generic no_permission rejection path was confirmed during
        the investigation, so other rejection reasons (e.g. the recipient's
        receive-messages setting) may surface as a plain
        WikidotStatusCodeException instead of ForbiddenException. Treat "no
        exception raised" as "allowed".

        Parameters
        ----------
        client : Client
            Client instance
        user : AbstractUser
            Prospective recipient

        Raises
        ------
        LoginRequiredException
            If not logged in
        ForbiddenException
            If sending is not allowed
        WikidotStatusCodeException
            If sending is not allowed for a reason other than no_permission
        """
        client.amc_client.request(
            [
                {
                    "action": "DashboardMessageAction",
                    "event": "checkCan",
                    "userId": user.id,
                    "moduleName": "Empty",
                }
            ]
        )

    @staticmethod
    @login_required
    def preview(client: "Client", subject: str, body: str, recipient: Optional["User"] = None) -> str:
        """
        Render a preview of a private message without sending it

        Wraps the `dashboard/messages/DMPreviewModule` module.

        Parameters
        ----------
        client : Client
            Client instance
        subject : str
            Message subject
        body : str
            Message body
        recipient : User | None, default None
            Intended recipient

        Returns
        -------
        str
            Rendered HTML preview

        Raises
        ------
        LoginRequiredException
            If not logged in
        """
        response = client.amc_client.request(
            [
                {
                    "moduleName": "dashboard/messages/DMPreviewModule",
                    "source": body,
                    "subject": subject,
                    **omit_falsy(to_user_id=recipient.id if recipient is not None else False),
                }
            ]
        )[0]
        return require_body(response, "dashboard/messages/DMPreviewModule")

    @staticmethod
    @login_required
    def fetch_reply_form_html(client: "Client", reply_message_id: int) -> str:
        """
        Fetch the pre-filled "new message" form HTML for replying to a message

        Wraps the `dashboard/messages/DMNewMessageModule` module with
        `replyMessageId` set, which renders the form with the original
        sender pre-filled as recipient (`toUserId`/`toUserName` in the
        rendered HTML). Returns the raw body since the investigation
        captured the request/response shape but not the specific markup
        used to extract those pre-filled values.

        Parameters
        ----------
        client : Client
            Client instance
        reply_message_id : int
            ID of the message being replied to

        Returns
        -------
        str
            Raw rendered HTML body

        Raises
        ------
        LoginRequiredException
            If not logged in
        """
        response = client.amc_client.request(
            [{"moduleName": "dashboard/messages/DMNewMessageModule", "replyMessageId": reply_message_id}]
        )[0]
        return require_body(response, "dashboard/messages/DMNewMessageModule")

    def mark_as_read(self) -> None:
        """
        Mark this message as read

        Raises
        ------
        LoginRequiredException
            If not logged in
        """
        PrivateMessageCollection.mark_as_read(self.client, [self.id])

    def mark_as_unread(self) -> None:
        """
        Mark this message as unread

        Raises
        ------
        LoginRequiredException
            If not logged in
        """
        PrivateMessageCollection.mark_as_unread(self.client, [self.id])

    def delete(self) -> None:
        """
        Delete this message

        Raises
        ------
        LoginRequiredException
            If not logged in
        """
        PrivateMessageCollection.remove_messages(self.client, [self.id])


# ----------------------------------------------------------------------
# Site invitations / applications / contacts (/account/messages tabs)
#
# These represent the account's own outgoing/incoming relationships to
# sites and other users, rendered by dashboard/messages/DM*Module. Row
# markup for DMApplicationsModule/DMContactsModule was measured 2026-07-29
# and is parsed into SiteJoinApplication/Contact below (DMApplicationsModule
# rows follow the same tr.message[data-href] pattern as inbox/sent).
# Row markup for DMInvitationsModule was captured live 2026-12-22 on
# sandbox-for-codex.wikidot.com (account B, invitation created by account A):
# each row is `tr.message[data-href="#/invitations/<id>"]` with `span.from`
# holding the inviting printuser, `span.preview` containing
# `span.subject` (site URL) + " — " + invitation message, and
# `span.date > span.odate`; DMViewInvitationModule renders a `.pmessage`
# detail with the site link/body and `accept(<id>)` / `throwAway(<id>)`
# action links. The listing function keeps returning raw rendered HTML.
# ----------------------------------------------------------------------


@login_required
def get_invitations_html(client: "Client", page: int = 1) -> str:
    """
    Fetch a page of the account's pending site invitations (raw HTML)

    Wraps `dashboard/messages/DMInvitationsModule`.

    Verified against live Wikidot (sandbox-for-codex.wikidot.com) on
    2026-12-22 with a real invitation sent from account A to account B:
    the module accepts `page` and returns a `table#messages-list` whose rows
    are `tr.message[data-href="#/invitations/<id>"]` (id usable as the
    `item` argument of `get_invitation_detail_html`), with `span.from`
    (inviting printuser), `span.preview` (`span.subject` = site URL,
    followed by " — " and the message) and `span.date > span.odate`.

    Parameters
    ----------
    client : Client
        Client instance
    page : int, default 1
        Page number

    Returns
    -------
    str
        Raw rendered HTML body

    Raises
    ------
    LoginRequiredException
        If not logged in
    """
    response = client.amc_client.request([{"moduleName": "dashboard/messages/DMInvitationsModule", "page": page}])[0]
    return require_body(response, "dashboard/messages/DMInvitationsModule")


@login_required
def get_invitation_detail_html(client: "Client", item: int) -> str:
    """
    Fetch the detail HTML of a single site invitation

    Wraps `dashboard/messages/DMViewInvitationModule`.

    Verified against live Wikidot (sandbox-for-codex.wikidot.com) on
    2026-12-22 (invitation item 105964): the body is a `div.pmessage` with a
    header (invited site link, inviting printuser, date), body (invitation
    message), and footer action links calling
    `WIKIDOT.modules.DMViewInvitationModule.accept(<id>)` /
    `throwAway(<id>)`.

    Parameters
    ----------
    client : Client
        Client instance
    item : int
        Invitation ID

    Returns
    -------
    str
        Raw rendered HTML body

    Raises
    ------
    LoginRequiredException
        If not logged in
    """
    response = client.amc_client.request([{"moduleName": "dashboard/messages/DMViewInvitationModule", "item": item}])[0]
    return require_body(response, "dashboard/messages/DMViewInvitationModule")


@dataclass
class SiteJoinApplication:
    """
    A row of the account's own outgoing site-join applications
    (dashboard/messages/DMApplicationsModule)

    Distinct from SiteApplication (site_application.py), which is a site
    admin's view of incoming applications to their own site.

    Row markup was measured 2026-07-29 (see `70_account.md` "一覧モジュールの
    行マークアップ" / "行の属性") and re-verified live 2026-12-22 on
    sandbox-for-codex.wikidot.com (account B, application item 650237):
    each row is `tr.message` with
    `data-href="#/applications/<item_id>"` (the same pattern as the inbox/sent
    `tr.message[data-href]`). Live row contents are `span.from` = status
    text (`"pending"`), `span.preview` containing nested `span.subject`
    (the target site URL) followed by " — " and the application text, and
    `span.date > span.odate` (submitted_at). The row does not carry a
    site_id, so this object cannot drive
    `DashboardSitesAction/removeApplication` (which takes a site_id, not this
    item_id) directly; use `ClientSiteAccessor.remove_application(site_id)`
    with a site_id obtained elsewhere (or via `fetch_site_id()`) if you need
    to withdraw an application.

    `DMViewApplicationModule`'s detail HTML was captured live 2026-12-22:
    it is a `div.pmessage` whose header `dl` has "You are applying to" with
    the target site link, then status/date; its body `dl` has the
    "Body" text; and its message-actions link calls
    `DMViewMessageModule.replyMessage(<site_id>)` (for item 650237:
    `replyMessage(5301522)`), which exposes the numeric target site ID.

    Attributes
    ----------
    client : Client
        Client instance
    item_id : int
        Application ID (tail of `tr.message`'s data-href), usable as the
        `item` parameter of `DMViewApplicationModule`
    from_site : str
        Text of span.from. Despite the historical attribute name, live
        Wikidot renders the application status here (observed: `"pending"`);
        the target site URL is in `subject`/`preview`
    subject : str
        Text of span.subject (live: the target site URL, e.g.
        `"https://sandbox-for-codex.wikidot.com"`)
    preview : str
        Text of span.preview (live: `"<subject> — <application text>"`)
    submitted_at : datetime
        Submission date and time (span.date > span.odate)
    """

    client: "Client"
    item_id: int
    from_site: str
    subject: str
    preview: str
    submitted_at: datetime

    def __str__(self) -> str:
        """
        String representation of the object

        Returns
        -------
        str
            String representation of the application
        """
        return f"SiteJoinApplication(item_id={self.item_id}, from_site={self.from_site}, subject={self.subject})"

    def fetch_detail_html(self) -> str:
        """
        Fetch the detail HTML of this application (DMViewApplicationModule)

        Returns
        -------
        str
            Raw rendered HTML body

        Raises
        ------
        LoginRequiredException
            If not logged in
        """
        return get_application_detail_html(self.client, self.item_id)

    def fetch_site_id(self) -> int:
        """
        Fetch and extract the target site ID from this application's detail HTML

        Verified against live Wikidot (sandbox-for-codex.wikidot.com) on
        2026-12-22: `DMViewApplicationModule`'s Delete action link inside
        `.message-actions` carries the target site ID in
        `DMViewMessageModule.replyMessage(<site_id>)`. Only the action link's
        `onclick` is parsed (not the applicant's message body), and the
        action must be unambiguous.

        Returns
        -------
        int
            Target site ID

        Raises
        ------
        LoginRequiredException
            If not logged in
        NoElementException
            If the detail HTML has no single recognizable Delete action site ID
        """
        detail_html = self.fetch_detail_html()
        soup = BeautifulSoup(detail_html, "lxml")
        matches: list[int] = []
        for link in soup.select("div.message-actions a[onclick]"):
            onclick = str(link.get("onclick", ""))
            match = re.fullmatch(
                r"\s*WIKIDOT\.modules\.DMViewMessageModule\.replyMessage\((\d+)\)\s*",
                onclick,
            )
            if match is not None:
                matches.append(int(match.group(1)))
        if len(matches) != 1:
            raise exceptions.NoElementException(
                f"Site ID is not uniquely found in application detail action HTML for item: {self.item_id}"
            )
        return matches[0]

    @staticmethod
    def _parse_row(client: "Client", row: Tag) -> "SiteJoinApplication | None":
        """
        Internal method to parse a single DMApplicationsModule row

        Parameters
        ----------
        client : Client
            Client instance
        row : bs4.Tag
            `tr.message` element to parse

        Returns
        -------
        SiteJoinApplication | None
            Parsed row, or None if a required element is missing
        """
        data_href = row.get("data-href")
        from_elem = row.select_one("span.from")
        if data_href is None or from_elem is None:
            return None

        item_id_text = str(data_href).split("/")[-1]
        if not item_id_text.isdigit():
            return None

        subject_elem = row.select_one("span.subject")
        preview_elem = row.select_one("span.preview")
        odate_elem = row.select_one("span.date span.odate")

        return SiteJoinApplication(
            client=client,
            item_id=int(item_id_text),
            from_site=from_elem.get_text().strip(),
            subject=subject_elem.get_text().strip() if subject_elem else "",
            preview=preview_elem.get_text().strip() if preview_elem else "",
            submitted_at=(odate_parser(odate_elem) if odate_elem else datetime.fromtimestamp(0)),
        )


@login_required
def get_applications(client: "Client") -> list["SiteJoinApplication"]:
    """
    Get all of the account's pending outgoing site join applications

    Wraps `dashboard/messages/DMApplicationsModule`, fetching all pages.

    Parameters
    ----------
    client : Client
        Client instance

    Returns
    -------
    list[SiteJoinApplication]
        All pending applications

    Raises
    ------
    LoginRequiredException
        If not logged in
    """
    module_name = "dashboard/messages/DMApplicationsModule"
    first_response = client.amc_client.request([{"moduleName": module_name}])[0]
    first_html = BeautifulSoup(require_body(first_response, module_name), "lxml")

    pager: ResultSet[Tag] = first_html.select("div.pager span.target")
    max_page: int = int(pager[-2].get_text()) if len(pager) > 2 else 1

    applications: list[SiteJoinApplication] = []
    for row in first_html.select("tr.message"):
        application = SiteJoinApplication._parse_row(client, row)
        if application is not None:
            applications.append(application)

    if max_page > 1:
        bodies = [{"page": page, "moduleName": module_name} for page in range(2, max_page + 1)]
        for response in client.amc_client.request(bodies):
            html = BeautifulSoup(require_body(response, module_name), "lxml")
            for row in html.select("tr.message"):
                application = SiteJoinApplication._parse_row(client, row)
                if application is not None:
                    applications.append(application)

    return applications


@login_required
def get_application_detail_html(client: "Client", item: int) -> str:
    """
    Fetch the detail HTML of a single site join application

    Wraps `dashboard/messages/DMViewApplicationModule`.

    Verified against live Wikidot (sandbox-for-codex.wikidot.com) on
    2026-12-22 (application item 650237): the body is a `div.pmessage` with
    a header `dl` ("You are applying to" site link, status, date), body
    `dl` ("Body" text), and a message-actions link whose onclick calls
    `DMViewMessageModule.replyMessage(<site_id>)` (the target site ID).

    Parameters
    ----------
    client : Client
        Client instance
    item : int
        Application ID

    Returns
    -------
    str
        Raw rendered HTML body

    Raises
    ------
    LoginRequiredException
        If not logged in
    """
    response = client.amc_client.request([{"moduleName": "dashboard/messages/DMViewApplicationModule", "item": item}])[
        0
    ]
    return require_body(response, "dashboard/messages/DMViewApplicationModule")


@dataclass
class Contact:
    """
    A row of the account's contact list (dashboard/messages/DMContactsModule)

    Row markup was measured 2026-07-29 (see `70_account.md` "一覧モジュールの
    行マークアップ"): each row is a `tr` with
    `td > span.printuser.avatarhover > a > img.small` and a delete button
    (`td > a.awesome.red.small`). The user is parsed via the existing
    printuser parser rather than the delete button, since removal only needs
    the user ID (ContactsAction/removeContact), which the printuser element
    already carries.

    Attributes
    ----------
    client : Client
        Client instance
    user : AbstractUser
        The contact
    """

    client: "Client"
    user: "AbstractUser"

    def __str__(self) -> str:
        """
        String representation of the object

        Returns
        -------
        str
            String representation of the contact
        """
        return f"Contact(user={self.user})"

    def remove(self) -> None:
        """
        Remove this user from the account's contact list

        Raises
        ------
        LoginRequiredException
            If not logged in
        """
        remove_contact(self.client, self.user)


@login_required
def get_contacts(client: "Client") -> list["Contact"]:
    """
    Get the account's contact list

    Wraps `dashboard/messages/DMContactsModule` (single request; this module
    is not paginated).

    Parameters
    ----------
    client : Client
        Client instance

    Returns
    -------
    list[Contact]
        All contacts

    Raises
    ------
    LoginRequiredException
        If not logged in
    """
    response = client.amc_client.request([{"moduleName": "dashboard/messages/DMContactsModule"}])[0]
    html = BeautifulSoup(require_body(response, "dashboard/messages/DMContactsModule"), "lxml")

    contacts: list[Contact] = []
    for row in html.select("tr"):
        printuser_elem = row.select_one("span.printuser")
        if printuser_elem is None:
            continue
        contacts.append(Contact(client=client, user=user_parser(client, printuser_elem)))

    return contacts


@login_required
def get_contacts_list_html(client: "Client") -> str:
    """
    Fetch the contact picker used when composing a new message (raw HTML)

    Wraps `dashboard/messages/DMContactsListModule`.

    Parameters
    ----------
    client : Client
        Client instance

    Returns
    -------
    str
        Raw rendered HTML body

    Raises
    ------
    LoginRequiredException
        If not logged in
    """
    response = client.amc_client.request([{"moduleName": "dashboard/messages/DMContactsListModule"}])[0]
    return require_body(response, "dashboard/messages/DMContactsListModule")


@login_required
def add_contact(client: "Client", user: "AbstractUser") -> None:
    """
    Add a user to the account's contact list

    Wraps `ContactsAction/addContact`.

    Parameters
    ----------
    client : Client
        Client instance
    user : AbstractUser
        User to add

    Raises
    ------
    LoginRequiredException
        If not logged in
    """
    client.amc_client.request(
        [{"action": "ContactsAction", "event": "addContact", "userId": user.id, "moduleName": "Empty"}]
    )


@login_required
def remove_contact(client: "Client", user: "AbstractUser") -> None:
    """
    Remove a user from the account's contact list

    Wraps `ContactsAction/removeContact`.

    Parameters
    ----------
    client : Client
        Client instance
    user : AbstractUser
        User to remove

    Raises
    ------
    LoginRequiredException
        If not logged in
    """
    client.amc_client.request(
        [{"action": "ContactsAction", "event": "removeContact", "userId": user.id, "moduleName": "Empty"}]
    )


@login_required
def add_contact_via_profile(client: "Client", user: "AbstractUser") -> str:
    """
    Add a user to the account's contact list from their profile page

    Wraps `userinfo/UserAddToContactsModule`, a second (module-render-as-
    action) path to add a contact distinct from ContactsAction/addContact,
    used from a user's profile ("user:info") page rather than the messages
    dashboard.

    Parameters
    ----------
    client : Client
        Client instance
    user : AbstractUser
        User to add

    Returns
    -------
    str
        Raw rendered HTML body

    Raises
    ------
    LoginRequiredException
        If not logged in
    """
    response = client.amc_client.request([{"moduleName": "userinfo/UserAddToContactsModule", "userId": user.id}])[0]
    return require_body(response, "userinfo/UserAddToContactsModule")
