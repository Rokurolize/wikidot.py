"""
Module for handling Wikidot page file attachments

This module provides classes and functions related to files attached
to Wikidot site pages. It enables operations such as retrieving file information.
"""

import json
import math
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Optional, cast
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from ..common import exceptions
from ..connector.ajax import require_body
from ..util.amc_body import flag, omit_falsy

if TYPE_CHECKING:
    from .page import Page


_SIZE_PATTERN = re.compile(r"\s*([0-9]+(?:\.[0-9]+)?)\s*([A-Za-z]+)\s*")
_SIZE_MULTIPLIERS = {
    "b": 1,
    "byte": 1,
    "bytes": 1,
    "kb": 1000,
    "mb": 1000000,
    "gb": 1000000000,
}


def _validate_files(files: object) -> list["PageFile"]:
    if files is None:
        return []
    if not isinstance(files, list):
        raise ValueError("files must be a list or None")
    if any(not isinstance(file, PageFile) for file in files):
        raise ValueError("files list entries must be PageFile")
    return cast(list["PageFile"], files)


def _validate_file_page(value: object) -> "Page":
    from .page import Page

    if not isinstance(value, Page):
        raise ValueError("page must be a Page")
    return value


def _validate_files_belong_to_page(page: "Page", files: list["PageFile"]) -> None:
    if any(file.page is not page for file in files):
        raise ValueError("files must belong to the collection page")


def _validate_file_id(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError("id must be an integer")
    if value < 0:
        raise ValueError("id must be non-negative")
    return value


def _validate_file_text(field: str, value: object) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    return value


def _validate_file_name(value: object) -> str:
    name = _validate_file_text("name", value)
    if name.strip() == "":
        raise ValueError("name must not be empty")
    return name


def _validate_file_size(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError("size must be an integer")
    if value < 0:
        raise ValueError("size must be non-negative")
    return value


def _parse_file_link_url(site_url: str, href: str, *, file_id: int, name: str, context: str) -> str:
    href_parts = urlsplit(href)
    url = urljoin(f"{site_url}/", href)
    url_parts = urlsplit(url)

    if (
        href_parts.scheme not in ("", "http", "https")
        or (href_parts.scheme in ("http", "https") and href_parts.netloc == "")
        or url_parts.scheme not in ("http", "https")
        or url_parts.netloc == ""
        or url_parts.path.strip("/") == ""
    ):
        location = f"{context}, file: {name}" if context else f"for file: {name}"
        raise exceptions.NoElementException(
            f"Page file link href is malformed {location} (id={file_id}, field=href, value={href})"
        )

    return url


class PageFileCollection(list["PageFile"]):
    """
    Class representing a collection of page files

    A list extension class for storing and operating on multiple files
    attached to a page in bulk.
    """

    page: "Page | None"

    def __init__(
        self,
        page: Optional["Page"] = None,
        files: list["PageFile"] | None = None,
    ):
        """
        Initialize the collection

        Parameters
        ----------
        page : Page | None, default None
            The page the files belong to. If None, inferred from the first file
        files : list[PageFile] | None, default None
            List of files to store
        """
        files = _validate_files(files)

        if page is not None:
            self.page = _validate_file_page(page)
            _validate_files_belong_to_page(self.page, files)
        elif len(files) > 0:
            self.page = files[0].page
            _validate_files_belong_to_page(self.page, files)
        else:
            self.page = None

        super().__init__(files)

    def __iter__(self) -> Iterator["PageFile"]:
        """
        Return an iterator over the files in the collection

        Returns
        -------
        Iterator[PageFile]
            Iterator of file objects
        """
        return super().__iter__()

    def find(self, id: int) -> Optional["PageFile"]:
        """
        Get the file with the specified ID

        Parameters
        ----------
        id : int
            The ID of the file to retrieve

        Returns
        -------
        PageFile | None
            The file with the specified ID, or None if not found
        """
        if not isinstance(id, int) or isinstance(id, bool):
            raise ValueError("id must be an integer")
        for file in self:
            if self.page is not None and file.page is not self.page:
                raise ValueError("files must belong to the collection page")
            if _validate_file_id(file.id) == id:
                return file
        return None

    def find_by_name(self, name: str) -> Optional["PageFile"]:
        """
        Get the file with the specified name

        Parameters
        ----------
        name : str
            The name of the file to retrieve

        Returns
        -------
        PageFile | None
            The file with the specified name, or None if not found
        """
        name = _validate_file_name(name)
        for file in self:
            if self.page is not None and file.page is not self.page:
                raise ValueError("files must belong to the collection page")
            if _validate_file_name(file.name) == name:
                return file
        return None

    @staticmethod
    def _parse_size(size_text: str) -> int:
        """
        Convert file size string to bytes

        Parameters
        ----------
        size_text : str
            Size string (e.g., "1.5 kB", "2 MB", "500 Bytes")

        Returns
        -------
        int
            Size in bytes
        """
        size = PageFileCollection._parse_size_value(size_text)
        return 0 if size is None else size

    @staticmethod
    def _parse_size_value(size_text: str) -> int | None:
        size_match = _SIZE_PATTERN.fullmatch(size_text)
        if size_match is None:
            return None

        value = float(size_match.group(1))
        unit = size_match.group(2).lower()
        multiplier = _SIZE_MULTIPLIERS.get(unit)
        if multiplier is None:
            return None
        size = value * multiplier
        if not math.isfinite(size):
            return None
        return int(size)

    @staticmethod
    def _parse_file_fields_from_html(
        site_url: str, html: BeautifulSoup, *, context: str = ""
    ) -> list[tuple[int, str, str, str, int]]:
        files_table = html.select_one("table.page-files")

        if not isinstance(files_table, Tag):
            return []
        files_tbody = files_table.find("tbody", recursive=False)
        if not isinstance(files_tbody, Tag):
            return []

        file_fields: list[tuple[int, str, str, str, int]] = []
        for row_index, row in enumerate(files_tbody.find_all("tr", recursive=False), start=1):
            row_id = row.get("id")
            if row_id is None:
                continue

            row_id_text = str(row_id)
            if not row_id_text.startswith("file-row-"):
                continue

            file_id_text = row_id_text.removeprefix("file-row-")
            if re.fullmatch(r"[0-9]+", file_id_text) is None:
                location = f"{context} " if context else ""
                raise exceptions.NoElementException(
                    f"Page file row ID is malformed {location}(row={row_index}, field=id, value={row_id_text})"
                )
            file_id = int(file_id_text)
            tds = [td for td in row.find_all("td", recursive=False) if isinstance(td, Tag)]
            if len(tds) < 3:
                location = f"{context} " if context else ""
                raise exceptions.NoElementException(
                    f"Page file row is malformed {location}(id={file_id}, field=cells, value={len(tds)})"
                )

            link_elem = tds[0].find("a", recursive=False)
            if not isinstance(link_elem, Tag):
                location = f"{context} " if context else ""
                raise exceptions.NoElementException(f"Page file link is not found {location}(id={file_id}, field=link)")

            name = link_elem.get_text(" ", strip=True)
            if name == "":
                location = f"{context} " if context else ""
                raise exceptions.NoElementException(f"Page file name is not found {location}(id={file_id}, field=name)")
            href = link_elem.get("href")
            if not isinstance(href, str) or href.strip() == "":
                location = f"{context}, file: {name}" if context else f"for file: {name}"
                raise exceptions.NoElementException(
                    f"Page file link href is not found {location} (id={file_id}, field=href)"
                )
            url = _parse_file_link_url(site_url, href, file_id=file_id, name=name, context=context)

            mime_elem = tds[1].find("span", recursive=False)
            mime_title = mime_elem.get("title") if isinstance(mime_elem, Tag) else None
            if mime_title is None:
                location = f"{context}, file: {name}" if context else f"for file: {name}"
                raise exceptions.NoElementException(
                    f"Page file MIME type title is not found {location} (id={file_id}, field=mime_type)"
                )
            mime_type = str(mime_title)

            size_text = tds[2].get_text().strip()
            if PageFileCollection._parse_size_value(size_text) is None:
                location = f"{context}, file: {name}" if context else f"for file: {name}"
                raise exceptions.NoElementException(
                    f"Page file size is malformed {location} (id={file_id}, field=size, value={size_text})"
                )
            size = PageFileCollection._parse_size(size_text)

            file_fields.append((file_id, name, url, mime_type, size))

        return file_fields

    @staticmethod
    def _build_page_files(page: "Page", file_fields: list[tuple[int, str, str, str, int]]) -> list["PageFile"]:
        return [
            PageFile(
                page=page,
                id=file_id,
                name=name,
                url=url,
                mime_type=mime_type,
                size=size,
            )
            for file_id, name, url, mime_type, size in file_fields
        ]

    @staticmethod
    def _parse_from_html(page: "Page", html: BeautifulSoup) -> list["PageFile"]:
        """
        Parse file information from HTML response

        Internal helper method used by acquire() and PageCollection._acquire_page_files().

        Parameters
        ----------
        page : Page
            The page the files belong to
        html : BeautifulSoup
            Parsed HTML response from files/PageFilesModule

        Returns
        -------
        list[PageFile]
            List of parsed PageFile objects
        """
        context = f"for site: {page.site.unix_name}, page: {page.fullname}"
        file_fields = PageFileCollection._parse_file_fields_from_html(page.site.url, html, context=context)
        return PageFileCollection._build_page_files(page, file_fields)

    @staticmethod
    def acquire(page: "Page") -> "PageFileCollection":
        """
        Get the list of files attached to a page

        Parameters
        ----------
        page : Page
            The page to retrieve files from

        Returns
        -------
        PageFileCollection
            Collection of files attached to the page
        """
        page = _validate_file_page(page)

        response = page.site.amc_request_with_retry(
            [
                {
                    "moduleName": "files/PageFilesModule",
                    "page_id": page.id,
                }
            ]
        )[0]
        if response is None:
            raise exceptions.UnexpectedException(
                f"Cannot retrieve page files for site: {page.site.unix_name}, page: {page.fullname}"
            )

        data = response.json()
        if not isinstance(data, dict):
            raise exceptions.NoElementException(
                "Page file list response payload is malformed "
                f"for site: {page.site.unix_name}, page: {page.fullname} "
                f"(expected=dict, actual={type(data).__name__})"
            )
        body = data.get("body")
        if body is None:
            raise exceptions.NoElementException(
                f"Page file list response body is not found for site: {page.site.unix_name}, page: {page.fullname}"
            )
        if not isinstance(body, str):
            raise exceptions.NoElementException(
                "Page file list response body is malformed "
                f"for site: {page.site.unix_name}, page: {page.fullname} "
                f"(field=body, expected=str, actual={type(body).__name__})"
            )

        html = BeautifulSoup(body, "lxml")
        files = PageFileCollection._parse_from_html(page, html)
        collection = PageFileCollection(page=page, files=files)
        page._files = collection

        return collection

    @staticmethod
    def check_exists(page: "Page", filename: str) -> bool:
        """
        Check whether a file with the given name exists on the page (FileAction/checkFileExists)

        Parameters
        ----------
        page : Page
            Page to check
        filename : str
            File name to check for

        Returns
        -------
        bool
            Whether the file exists
        """
        response = page.site.amc_request(
            [
                {
                    "action": "FileAction",
                    "event": "checkFileExists",
                    "moduleName": "Empty",
                    "filename": filename,
                    "pageId": page.id,
                }
            ]
        )[0]
        return bool(response.json().get("exists"))

    @staticmethod
    def get_upload_form(page: "Page") -> str:
        """
        Get the rendered file upload form for a page (files/FileUploadModule)

        Returns the HTML form only; the actual upload goes through the
        separate multipart endpoint (see PageFileCollection.upload),
        not this module.

        Parameters
        ----------
        page : Page
            Page to render the upload form for

        Returns
        -------
        str
            Rendered HTML body
        """
        response = page.site.amc_request([{"moduleName": "files/FileUploadModule", "pageId": page.id}])[0]
        return require_body(response, "files/FileUploadModule")

    @staticmethod
    def get_manager(page: "Page") -> str:
        """
        Get the rendered site-wide file manager summary (files/manager/FileManagerModule)

        Verified against live Wikidot (sandbox-for-codex.wikidot.com) on
        2026-12-22: Wikidot's own PageFilesModule.js calls this module with
        `{pageId: WIKIREQUEST.info.pageId}`, so this method sends `pageId`
        to match the live UI request. The live module ignores that parameter
        (identical body with pageId, page_id, or no parameter) and returns a
        site-wide storage summary (`div.file-manager-box` with total/used/
        storage-left and file count), not a page-scoped file list; use
        `PageFileCollection.acquire(page)` for a page's files. Returns the
        raw body, which callers can parse or use as-is.

        Parameters
        ----------
        page : Page
            Page providing the `pageId` sent in the request (the live
            module response itself is site-wide)

        Returns
        -------
        str
            Rendered HTML body
        """
        response = page.site.amc_request([{"moduleName": "files/manager/FileManagerModule", "pageId": page.id}])[0]
        return require_body(response, "files/manager/FileManagerModule")

    @staticmethod
    def upload(
        page: "Page",
        filename: str,
        content: bytes,
        *,
        multikey: str | None = None,
    ) -> dict[str, str]:
        """
        Upload a file to a page (multipart, /default--flow/files__UploadTarget)

        Verified against live Wikidot (sandbox-for-codex.wikidot.com) on
        2026-12-22. Does not go through site.amc_request(): this endpoint
        returns an HTML page rather than the AMC JSON envelope, so it uses
        a dedicated client method (AjaxModuleConnectorClient.upload_file),
        which sends the session's wikidot_token7 cookie value and lets httpx
        generate the multipart Content-Type boundary.

        Parameters
        ----------
        page : Page
            Page to attach the file to
        filename : str
            File name as it will appear on the page
        content : bytes
            File content
        multikey : str | None, default None
            Multi-file upload session key, required when uploading more
            than one file so Wikidot can group them for
            multi_upload_complete()

        Returns
        -------
        dict[str, str]
            Parsed response fields among "status" / "message" / "filename";
            status is always "ok"

        Raises
        ------
        ResponseDataException
            If the upload response has no non-empty status field
        ForbiddenException
            If Wikidot returns status "no_permission"
        WikidotStatusCodeException
            If Wikidot returns any other non-ok status (for example
            "size_error" or "zero_size"); `status_code` holds the server
            status and `response` holds the parsed fields including
            `message`
        WikidotTransportSecurityException
            If a session cookie would be sent over HTTP without the
            exact-site `allow_insecure_session_transport_for` opt-in
        """
        page.site.client.login_check()
        result = page.site.client.amc_client.upload_file(
            page_id=page.id,
            filename=filename,
            content=content,
            site_name=page.site.unix_name,
            site_ssl_supported=page.site.ssl_supported,
            multikey=multikey,
        )
        # A successful upload can add a new attachment; invalidate the
        # cached collection so the next page.files read refetches it.
        page._files = None
        return result

    @staticmethod
    def multi_upload_complete(page: "Page", multikey: str, filenames: list[str]) -> None:
        """
        Notify Wikidot that a batch of multipart uploads has finished (FileAction/multiUploadComplete)

        Parameters
        ----------
        page : Page
            Page the files were uploaded to
        multikey : str
            Multi-file upload session key shared by the uploads in this batch
        filenames : list[str]
            File names uploaded in this batch

        Raises
        ------
        LoginRequiredException
            When not logged in
        """
        page.site.client.login_check()
        page.site.amc_request(
            [
                {
                    "action": "FileAction",
                    "event": "multiUploadComplete",
                    "moduleName": "Empty",
                    "multikey": multikey,
                    "fnames": json.dumps(filenames),
                    "page_id": page.id,
                }
            ]
        )


@dataclass
class PageFile:
    """
    Class representing a Wikidot page attachment file

    Holds information about an individual file attached to a page.

    Attributes
    ----------
    page : Page
        The page the file is attached to
    id : int
        File ID
    name : str
        File name
    url : str
        File download URL
    mime_type : str
        File MIME type
    size : int
        File size in bytes
    """

    page: "Page"
    id: int
    name: str
    url: str
    mime_type: str
    size: int

    def __post_init__(self) -> None:
        self.page = _validate_file_page(self.page)
        self.id = _validate_file_id(self.id)
        self.name = _validate_file_name(self.name)
        self.url = _validate_file_text("url", self.url)
        self.mime_type = _validate_file_text("mime_type", self.mime_type)
        self.size = _validate_file_size(self.size)

    def __str__(self) -> str:
        """
        String representation of the object

        Returns
        -------
        str
            String representation of the file
        """
        return f"PageFile(id={self.id}, name={self.name}, url={self.url}, mime_type={self.mime_type}, size={self.size})"

    def get_rename_form(self) -> str:
        """
        Get the rendered rename form for this file (files/FileRenameWinModule)

        Returns
        -------
        str
            Rendered HTML body
        """
        response = self.page.site.amc_request([{"moduleName": "files/FileRenameWinModule", "file_id": self.id}])[0]
        return require_body(response, "files/FileRenameWinModule")

    def get_move_form(self) -> str:
        """
        Get the rendered move form for this file (files/FileMoveWinModule)

        Returns
        -------
        str
            Rendered HTML body
        """
        response = self.page.site.amc_request([{"moduleName": "files/FileMoveWinModule", "file_id": self.id}])[0]
        return require_body(response, "files/FileMoveWinModule")

    def get_info(self) -> str:
        """
        Get the rendered detail view for this file (files/FileInformationWinModule)

        Returns
        -------
        str
            Rendered HTML body
        """
        response = self.page.site.amc_request([{"moduleName": "files/FileInformationWinModule", "file_id": self.id}])[0]
        return require_body(response, "files/FileInformationWinModule")

    def rename(self, new_name: str, force: bool = False) -> "PageFile":
        """
        Rename this file (FileAction/renameFile)

        Parameters
        ----------
        new_name : str
            New file name
        force : bool, default False
            Whether to overwrite if a file with the new name already exists

        Returns
        -------
        PageFile
            Self (for method chaining)

        Raises
        ------
        LoginRequiredException
            When not logged in
        WikidotStatusCodeException
            When the rename fails. `status_code` is "file_exists" (a file
            with that name already exists; response carries `body`) or
            "name_error" (invalid name; response carries `message`)
        """
        self.page.site.client.login_check()
        self.page.site.amc_request(
            [
                {
                    "action": "FileAction",
                    "event": "renameFile",
                    "moduleName": "Empty",
                    "file_id": self.id,
                    "new_name": new_name,
                    **omit_falsy(force=flag(force)),
                }
            ]
        )
        self.name = new_name
        return self

    def move(self, destination_page_name: str, force: bool = False) -> None:
        """
        Move this file to another page (FileAction/moveFile)

        Parameters
        ----------
        destination_page_name : str
            Fullname of the destination page
        force : bool, default False
            Whether to overwrite if a file with the same name already
            exists on the destination page

        Raises
        ------
        LoginRequiredException
            When not logged in
        WikidotStatusCodeException
            When the move fails. `status_code` is "file_exists" /
            "no_destination" / "no_destination_permission"

        Notes
        -----
        After a successful move this object's `page` reference still
        points at the source page; re-fetch the file from the
        destination page if you need an up-to-date PageFile
        """
        self.page.site.client.login_check()
        self.page.site.amc_request(
            [
                {
                    "action": "FileAction",
                    "event": "moveFile",
                    "moduleName": "Empty",
                    "file_id": self.id,
                    "destination_page_name": destination_page_name,
                    **omit_falsy(force=flag(force)),
                }
            ]
        )

    def delete(self, confirm: bool = False) -> None:
        """
        Delete this file (FileAction/deleteFile)

        Parameters
        ----------
        confirm : bool, default False
            Must be explicitly set to True. This is a destructive,
            irreversible operation

        Raises
        ------
        ValueError
            When confirm is not True
        LoginRequiredException
            When not logged in
        """
        if not confirm:
            raise ValueError("delete() is destructive; pass confirm=True to proceed")
        self.page.site.client.login_check()
        self.page.site.amc_request(
            [
                {
                    "action": "FileAction",
                    "event": "deleteFile",
                    "moduleName": "Empty",
                    "file_id": self.id,
                }
            ]
        )
