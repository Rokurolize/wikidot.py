"""SiteToolsAccessorモジュールのユニットテスト"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest

from wikidot.common.exceptions import NoElementException
from wikidot.module.site_tools import SiteToolsAccessor

if TYPE_CHECKING:
    from wikidot.module.site import Site


def _mock_response(data: dict) -> MagicMock:
    response = MagicMock()
    response.json.return_value = data
    return response


class TestSiteToolsAccessorInit:
    """Site.toolsアクセサ経由での取得テスト"""

    def test_site_has_tools_accessor(self, mock_site_no_http: Site) -> None:
        assert isinstance(mock_site_no_http.tools, SiteToolsAccessor)
        assert mock_site_no_http.tools.site is mock_site_no_http


class TestSiteToolsSimpleViews:
    """パラメータなしのビュー取得系メソッドのテスト"""

    def test_get_overview(self, mock_site_no_http: Site) -> None:
        mock_site_no_http.amc_request = MagicMock(
            return_value=[_mock_response({"status": "ok", "body": "<div>overview</div>"})]
        )
        assert mock_site_no_http.tools.get_overview() == "<div>overview</div>"
        body = mock_site_no_http.amc_request.call_args[0][0][0]
        assert body["moduleName"] == "sitetools/SiteToolsModule"

    def test_get_orphaned_pages(self, mock_site_no_http: Site) -> None:
        mock_site_no_http.amc_request = MagicMock(
            return_value=[_mock_response({"status": "ok", "body": "<div>orphaned</div>"})]
        )
        assert mock_site_no_http.tools.get_orphaned_pages() == "<div>orphaned</div>"

    def test_get_drafts(self, mock_site_no_http: Site) -> None:
        mock_site_no_http.amc_request = MagicMock(
            return_value=[_mock_response({"status": "ok", "body": "<div>drafts</div>"})]
        )
        assert mock_site_no_http.tools.get_drafts() == "<div>drafts</div>"
        body = mock_site_no_http.amc_request.call_args[0][0][0]
        assert body["location"] == "sitetools"

    def test_get_categories(self, mock_site_no_http: Site) -> None:
        mock_site_no_http.amc_request = MagicMock(
            return_value=[_mock_response({"status": "ok", "body": "<div>categories</div>"})]
        )
        assert mock_site_no_http.tools.get_categories() == "<div>categories</div>"


class TestSiteToolsWantedPages:
    """get_wanted_pagesのテスト

    Fixtures are exact prefixes (through the table header) of live AMC
    responses captured 2026-12-30 from sandbox-for-codex.wikidot.com with
    sandbox account A. The full default and p=1 bodies were byte-identical
    (31,645 bytes); p=2 rendered page 2 of 453; embed="true" removed the
    heading, introduction, and div.wanted-pages-module wrapper while keeping
    the pager and table, including when combined with p=2.
    """

    @staticmethod
    def _get_wanted_pages(mock_site_no_http: Site, response: dict[str, Any], **kwargs: Any) -> tuple[str, MagicMock]:
        mock_request = MagicMock(return_value=[_mock_response(response)])
        mock_site_no_http.amc_request = mock_request
        return mock_site_no_http.tools.get_wanted_pages(**kwargs), mock_request

    def test_get_wanted_pages_default_live_shape(self, mock_site_no_http: Site, site_wanted_live_default: dict) -> None:
        body, mock_request = self._get_wanted_pages(mock_site_no_http, site_wanted_live_default)

        assert body == site_wanted_live_default["body"]
        assert "<h1>List of wanted pages</h1>" in body
        assert '<div class="wanted-pages-module">' in body
        assert '<span class="pager-no">page 1 of 453</span>' in body
        assert '<span class="current">1</span>' in body
        mock_request.assert_called_once_with([{"moduleName": "sitetools/WantedPagesModule"}])

    def test_get_wanted_pages_page_one_matches_default_live_shape(
        self, mock_site_no_http: Site, site_wanted_live_default: dict
    ) -> None:
        body, mock_request = self._get_wanted_pages(mock_site_no_http, site_wanted_live_default, page=1)

        assert body == site_wanted_live_default["body"]
        mock_request.assert_called_once_with([{"moduleName": "sitetools/WantedPagesModule", "p": 1}])

    def test_get_wanted_pages_page_two_live_shape(self, mock_site_no_http: Site, site_wanted_live_p2: dict) -> None:
        body, mock_request = self._get_wanted_pages(mock_site_no_http, site_wanted_live_p2, page=2)

        assert body == site_wanted_live_p2["body"]
        assert "<h1>List of wanted pages</h1>" in body
        assert '<span class="pager-no">page 2 of 453</span>' in body
        assert '<span class="current">2</span>' in body
        mock_request.assert_called_once_with([{"moduleName": "sitetools/WantedPagesModule", "p": 2}])

    def test_get_wanted_pages_embed_live_shape(self, mock_site_no_http: Site, site_wanted_live_embed: dict) -> None:
        body, mock_request = self._get_wanted_pages(mock_site_no_http, site_wanted_live_embed, embed=True)

        assert body == site_wanted_live_embed["body"]
        assert body.lstrip().startswith('<div class="pager">')
        assert "<h1>List of wanted pages</h1>" not in body
        assert "wanted-pages-module" not in body
        assert '<span class="pager-no">page 1 of 453</span>' in body
        mock_request.assert_called_once_with([{"moduleName": "sitetools/WantedPagesModule", "embed": "true"}])

    def test_get_wanted_pages_page_two_embed_live_shape(
        self, mock_site_no_http: Site, site_wanted_live_p2_embed: dict
    ) -> None:
        body, mock_request = self._get_wanted_pages(mock_site_no_http, site_wanted_live_p2_embed, page=2, embed=True)

        assert body == site_wanted_live_p2_embed["body"]
        assert body.lstrip().startswith('<div class="pager">')
        assert "<h1>List of wanted pages</h1>" not in body
        assert "wanted-pages-module" not in body
        assert '<span class="pager-no">page 2 of 453</span>' in body
        assert '<span class="current">2</span>' in body
        mock_request.assert_called_once_with([{"moduleName": "sitetools/WantedPagesModule", "p": 2, "embed": "true"}])


class TestSiteToolsExpandCategory:
    """expand_categoryのテスト"""

    def test_expand_category(self, mock_site_no_http: Site) -> None:
        mock_site_no_http.amc_request = MagicMock(
            return_value=[_mock_response({"status": "ok", "body": "<div>pages</div>", "categoryId": 5})]
        )
        result = mock_site_no_http.tools.expand_category(5)
        assert result == "<div>pages</div>"
        body = mock_site_no_http.amc_request.call_args[0][0][0]
        assert body["category_id"] == 5
        assert "includeHidden" not in body

    def test_expand_category_include_hidden(self, mock_site_no_http: Site) -> None:
        mock_site_no_http.amc_request = MagicMock(
            return_value=[_mock_response({"status": "ok", "body": "<div>pages</div>"})]
        )
        mock_site_no_http.tools.expand_category(5, include_hidden=True)
        body = mock_site_no_http.amc_request.call_args[0][0][0]
        assert body["includeHidden"] == "true"


class TestSiteToolsRecentChanges:
    """get_recent_changesのテスト"""

    def test_default_options_is_all(self, mock_site_no_http: Site) -> None:
        mock_site_no_http.amc_request = MagicMock(
            return_value=[_mock_response({"status": "ok", "body": "<div></div>"})]
        )
        mock_site_no_http.tools.get_recent_changes()
        body = mock_site_no_http.amc_request.call_args[0][0][0]
        assert json.loads(body["options"]) == {"all": True}
        assert "categoryId" not in body
        assert "pageId" not in body

    def test_category_and_page_filter(self, mock_site_no_http: Site) -> None:
        mock_site_no_http.amc_request = MagicMock(
            return_value=[_mock_response({"status": "ok", "body": "<div></div>"})]
        )
        mock_site_no_http.tools.get_recent_changes(category_id=3, page_id=99)
        body = mock_site_no_http.amc_request.call_args[0][0][0]
        assert body["categoryId"] == 3
        assert body["pageId"] == 99

    def test_parses_changes(self, mock_site_no_http: Site) -> None:
        printuser_html = (
            '<span class="printuser avatarhover">'
            '<a href="http://www.wikidot.com/user:info/test-user" '
            'onclick="WIKIDOT.page.listeners.userInfo(12345); return false;">test-user</a>'
            "</span>"
        )
        html = (
            '<div class="changes-list-item">'
            '<td class="title"><a href="/component:scp-173">SCP-173</a></td>'
            '<td class="revision-no">3</td>'
            f'<td class="mod-by">{printuser_html}</td>'
            '<td class="mod-date"><span class="odate time_1700000000">14 Nov 2023</span></td>'
            '<div class="comments">edit note</div>'
            '<td class="flags"><span>S</span></td>'
            "</div>"
        )
        mock_site_no_http.amc_request = MagicMock(return_value=[_mock_response({"status": "ok", "body": html})])

        changes = mock_site_no_http.tools.get_recent_changes()

        assert len(changes) == 1
        assert changes[0].page_fullname == "component:scp-173"
        assert changes[0].page_title == "SCP-173"
        assert changes[0].revision_no == 3
        assert changes[0].comment == "edit note"
        assert changes[0].flags == ["S"]

    def test_parses_live_sitechanges_shape(self, mock_site_no_http: Site) -> None:
        """live SiteChanges HTML (oracle-modules-3 capture wpr-bh-or3t-01, 2026-12-30)

        新規作成行は revision-no が "(new)"、編集コメントは table の後ろの
        div.comments、flags は span.spantip。旧fixtureの td.comments 前提では
        コメントが落ち、(new) 行で例外になっていた。
        """
        html = (
            '<div class="changes-list-item"><table><tr>'
            '<td class="title"><a href="/wpr-bh-or3t-01">modules/live-site</a></td>'
            '<td class="flags"> <span class="spantip" title="new page created">N</span> </td>'
            '<td class="mod-date"><span class="odate time_1798636189 format_%25e%20%25b%20%25Y%20-%20%25H%3A%25M%3A%25S%7Cagohover">30 Dec 2026 13:09</span></td>'
            '<td class="revision-no">(new)</td>'
            '<td class="mod-by"><span class="printuser"><a href="https://www.wikidot.com/user:info/scpaiueouiuiuiui" '
            'onclick="WIKIDOT.page.listeners.userInfo(8955132); return false;">scpaiueouiuiuiui</a></span></td>'
            "</tr></table>"
            '<div class="comments">automated parity capture</div></div>'
            '<div class="changes-list-item"><table><tr>'
            '<td class="title"><a href="/edited-page">Edited Page</a></td>'
            '<td class="flags"><span class="spantip" title="content source text changed">S</span></td>'
            '<td class="mod-date"><span class="odate time_1798636200">30 Dec 2026 13:10</span></td>'
            '<td class="revision-no">(rev. 3)</td>'
            '<td class="mod-by"><span class="printuser"><a href="https://www.wikidot.com/user:info/scpaiueouiuiuiui" '
            'onclick="WIKIDOT.page.listeners.userInfo(8955132); return false;">scpaiueouiuiuiui</a></span></td>'
            "</tr></table></div>"
        )
        mock_site_no_http.amc_request = MagicMock(return_value=[_mock_response({"status": "ok", "body": html})])

        changes = mock_site_no_http.tools.get_recent_changes()

        assert len(changes) == 2
        assert changes[0].page_fullname == "wpr-bh-or3t-01"
        assert changes[0].page_title == "modules/live-site"
        assert changes[0].revision_no == 0
        assert changes[0].flags == ["N"]
        assert changes[0].comment == "automated parity capture"
        assert changes[1].revision_no == 3
        assert changes[1].comment is None

    def test_empty_comment_normalizes_to_none(self, mock_site_no_http: Site) -> None:
        printuser_html = (
            '<span class="printuser avatarhover">'
            '<a href="http://www.wikidot.com/user:info/test-user" '
            'onclick="WIKIDOT.page.listeners.userInfo(12345); return false;">test-user</a>'
            "</span>"
        )
        html = (
            '<div class="changes-list-item">'
            '<td class="title"><a href="/component:scp-173">SCP-173</a></td>'
            '<td class="revision-no">3</td>'
            f'<td class="mod-by">{printuser_html}</td>'
            '<td class="mod-date"><span class="odate time_1700000000">14 Nov 2023</span></td>'
            '<div class="comments">   </div>'
            "</div>"
        )
        mock_site_no_http.amc_request = MagicMock(return_value=[_mock_response({"status": "ok", "body": html})])

        changes = mock_site_no_http.tools.get_recent_changes()

        assert changes[0].comment is None

    @staticmethod
    def _change_html(*, title: str, odate: str, revision: str, user: str, comment: str = "note") -> str:
        return (
            f'<div class="changes-list-item">{title}{revision}{user}{odate}<div class="comments">{comment}</div></div>'
        )

    def test_missing_required_elements_raise(self, mock_site_no_http: Site) -> None:
        printuser_html = (
            '<span class="printuser">'
            '<a onclick="WIKIDOT.page.listeners.userInfo(12345); return false;">test-user</a>'
            "</span>"
        )
        title = '<td class="title"><a href="/page">Page</a></td>'
        odate = '<td class="mod-date"><span class="odate time_1700000000">14 Nov 2023</span></td>'
        revision = '<td class="revision-no">3</td>'
        user = f'<td class="mod-by">{printuser_html}</td>'
        cases = [
            (
                self._change_html(title='<td class="title">no link</td>', odate=odate, revision=revision, user=user),
                "Title element is not found.",
            ),
            (
                self._change_html(title=title, odate='<td class="mod-date"></td>', revision=revision, user=user),
                "Odate element is not found.",
            ),
            (
                self._change_html(title=title, odate=odate, revision="", user=user),
                "Revision number element is not found.",
            ),
            (
                self._change_html(title=title, odate=odate, revision='<td class="revision-no">none</td>', user=user),
                "Revision number is not found.",
            ),
            (
                self._change_html(title=title, odate=odate, revision=revision, user='<td class="mod-by"></td>'),
                "User element is not found.",
            ),
        ]

        for html, message in cases:
            mock_site_no_http.amc_request = MagicMock(return_value=[_mock_response({"status": "ok", "body": html})])
            with pytest.raises(NoElementException, match=message):
                mock_site_no_http.tools.get_recent_changes()
