"""Siteモジュールのユニットテスト"""

import re
from datetime import datetime
from typing import Any, cast
from unittest.mock import MagicMock, PropertyMock, create_autospec, patch

import httpx
import pytest
from bs4 import BeautifulSoup, Tag
from pytest_httpx import HTTPXMock

import wikidot.module.site as site_module
from wikidot.common.exceptions import (
    ForbiddenException,
    LoginRequiredException,
    NoElementException,
    NotFoundException,
    TargetErrorException,
    UnexpectedException,
    WikidotStatusCodeException,
    WikidotTransportSecurityException,
)
from wikidot.connector.ajax import AjaxModuleConnectorConfig
from wikidot.module.client import Client
from wikidot.module.page import Page, PageCollection
from wikidot.module.page_source import PageSource
from wikidot.module.site import (
    PageCalendarMonth,
    PageCalendarYear,
    PagePublishResult,
    PageSourceResult,
    Site,
    SiteChange,
    _printuser_onclick_value,
    _require_site_amc_retry_response_count,
    _require_site_invitation_action_response_count,
    _require_site_invitation_action_status,
)
from wikidot.module.site_application import SiteApplication
from wikidot.module.site_member import SiteMember
from wikidot.module.user import User


def _mutate_retained_user_id(user: User, user_id: object) -> None:
    user.id = cast(Any, user_id)


def create_mock_client(is_logged_in: bool = True) -> MagicMock:
    """Clientクラスのモックを作成（isinstance()チェックを通過する）"""
    mock_client = create_autospec(Client, instance=True)
    mock_client.is_logged_in = is_logged_in
    if is_logged_in:
        mock_client.login_check.return_value = None
    else:
        mock_client.login_check.side_effect = LoginRequiredException("Login required")
    mock_client.amc_client = MagicMock()
    mock_client.amc_client.config = AjaxModuleConnectorConfig(
        request_timeout=30,
        retry_batch_size=50,
        retry_max_retries=3,
    )
    return mock_client


class TestSiteModuleHelpers:
    def test_printuser_onclick_value_falls_back_to_visible_text(self) -> None:
        html = BeautifulSoup('<span class="printuser"><a href="/user:info/test-user">test user</a></span>', "lxml")
        user_elem = html.find("span", class_="printuser")
        assert isinstance(user_elem, Tag)

        assert _printuser_onclick_value(user_elem) == "test user"

    def test_printuser_onclick_value_uses_span_text_without_link(self) -> None:
        html = BeautifulSoup('<span class="printuser">test user</span>', "lxml")
        user_elem = html.find("span", class_="printuser")
        assert isinstance(user_elem, Tag)

        assert _printuser_onclick_value(user_elem) == "test user"

    def test_invitation_action_status_rejects_non_ok_status(self, mock_site_no_http: Site) -> None:
        user = User(client=mock_site_no_http.client, id=123, name="test-user", unix_name="test-user")

        with pytest.raises(WikidotStatusCodeException, match="Failed to complete site invitation action"):
            _require_site_invitation_action_status(mock_site_no_http, user, "accept", {"status": "error"})

    def test_invitation_action_response_count_rejects_non_sequence(self, mock_site_no_http: Site) -> None:
        user = User(client=mock_site_no_http.client, id=123, name="test-user", unix_name="test-user")

        with pytest.raises(UnexpectedException, match="actual=RuntimeError"):
            _require_site_invitation_action_response_count(
                mock_site_no_http,
                user,
                "accept",
                RuntimeError("failed"),
                1,
            )

    def test_amc_retry_response_count_rejects_non_sequence(self) -> None:
        with pytest.raises(UnexpectedException, match="actual=RuntimeError"):
            _require_site_amc_retry_response_count(RuntimeError("failed"), 1, 2, 3)

    def test_recent_change_revision_number_rejects_too_large_integer(self, mock_site_no_http: Site) -> None:
        oversized_revision_no = "9" * 5000
        html = BeautifulSoup(f'<td class="revision-no">(rev. {oversized_revision_no})</td>', "lxml")
        rev_elem = html.find("td", class_="revision-no")
        assert isinstance(rev_elem, Tag)

        with pytest.raises(NoElementException) as exc_info:
            site_module._parse_recent_change_revision_no(mock_site_no_http, rev_elem, page_no=1, change_index=1)

        message = str(exc_info.value)
        assert "Revision number is malformed for site: test-site" in message
        assert "(page=1, change=1, field=revision_no" in message
        assert oversized_revision_no in message


class TestSiteDataclass:
    """Siteデータクラスのテスト"""

    def test_site_str(self, mock_site_no_http: Site) -> None:
        """__str__が正しい文字列を返す"""
        result = str(mock_site_no_http)

        assert "Site(" in result
        assert "id=123456" in result
        assert "title=Test Site" in result
        assert "unix_name=test-site" in result

    def test_site_url_with_ssl(self, mock_client_no_http: MagicMock) -> None:
        """SSL対応サイトのURLはhttps"""
        site = Site(
            client=mock_client_no_http,
            id=1,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        assert site.url == "https://test.wikidot.com"

    def test_site_url_without_ssl(self, mock_client_no_http: MagicMock) -> None:
        """SSL非対応サイトのURLはhttp"""
        site = Site(
            client=mock_client_no_http,
            id=1,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=False,
        )

        assert site.url == "http://test.wikidot.com"

    @pytest.mark.parametrize(
        ("site_id", "message"),
        [
            ("1", "id must be an integer"),
            (True, "id must be an integer"),
            (-1, "id must be non-negative"),
        ],
    )
    def test_site_id_validation(self, mock_client_no_http: MagicMock, site_id: Any, message: str) -> None:
        with pytest.raises(ValueError, match=message):
            Site(
                client=mock_client_no_http,
                id=site_id,
                title="Test",
                unix_name="test",
                domain="test.wikidot.com",
                ssl_supported=True,
            )

    def test_site_has_accessors(self, mock_site_no_http: Site) -> None:
        """Siteはpages/page/forumアクセサを持つ"""
        assert hasattr(mock_site_no_http, "pages")
        assert hasattr(mock_site_no_http, "page")
        assert hasattr(mock_site_no_http, "forum")

    def test_site_forum_categories_delegates_to_collection(self, mock_site_no_http: Site) -> None:
        expected = MagicMock()

        with patch("wikidot.module.site.ForumCategoryCollection.acquire_all", return_value=expected) as acquire_all:
            result = mock_site_no_http.forum.categories

        assert result is expected
        acquire_all.assert_called_once_with(mock_site_no_http)

    def test_site_applications_delegates_to_collection(self, mock_site_no_http: Site) -> None:
        expected = [MagicMock()]

        with patch.object(SiteApplication, "acquire_all", return_value=expected) as acquire_all:
            result = mock_site_no_http.applications

        assert result is expected
        acquire_all.assert_called_once_with(mock_site_no_http)

    def test_site_thread_helpers_delegate_to_forum_collections(self, mock_site_no_http: Site) -> None:
        thread = MagicMock()
        threads = MagicMock()

        with (
            patch("wikidot.module.site.ForumThread.get_from_id", return_value=thread) as get_from_id,
            patch("wikidot.module.site.ForumThreadCollection.acquire_from_thread_ids", return_value=threads) as acquire,
        ):
            single = mock_site_no_http.get_thread(123)
            multiple = mock_site_no_http.get_threads([123, 456])

        assert single is thread
        assert multiple is threads
        get_from_id.assert_called_once_with(mock_site_no_http, 123)
        acquire.assert_called_once_with(mock_site_no_http, [123, 456])

    def test_site_forum_activate_delegates(self, mock_site_no_http: Site) -> None:
        with patch("wikidot.module.site.activate_forum") as activate_forum:
            mock_site_no_http.forum.activate()

        activate_forum.assert_called_once_with(mock_site_no_http)

    def test_site_forum_set_default_nesting_delegates(self, mock_site_no_http: Site) -> None:
        with patch("wikidot.module.site.set_forum_default_nesting") as set_nesting:
            mock_site_no_http.forum.set_default_nesting(4)

        set_nesting.assert_called_once_with(mock_site_no_http, 4)

    def test_site_forum_get_layout_delegates(self, mock_site_no_http: Site) -> None:
        layout = MagicMock()
        with patch("wikidot.module.site.ForumLayout.fetch", return_value=layout) as fetch:
            result = mock_site_no_http.forum.get_layout()

        assert result is layout
        fetch.assert_called_once_with(mock_site_no_http)

    def test_site_forum_update_permissions_delegates(self, mock_site_no_http: Site) -> None:
        mutator = MagicMock()
        default_permissions = MagicMock()
        with patch("wikidot.module.site.update_forum_permissions") as update:
            mock_site_no_http.forum.update_permissions(mutator, default_permissions)

        update.assert_called_once_with(mock_site_no_http, mutator, default_permissions)

    def test_site_forum_create_page_discussion_thread_delegates(self, mock_site_no_http: Site) -> None:
        thread = MagicMock()
        with patch("wikidot.module.site.ForumThread.create_for_page", return_value=thread) as create:
            result = mock_site_no_http.forum.create_page_discussion_thread(777)

        assert result is thread
        create.assert_called_once_with(mock_site_no_http, 777)

    @pytest.mark.parametrize(
        ("property_name", "group"),
        [
            ("members", ""),
            ("moderators", "moderators"),
            ("admins", "admins"),
        ],
    )
    def test_site_member_properties_load_and_cache_groups(
        self, mock_site_no_http: Site, property_name: str, group: str
    ) -> None:
        member = SiteMember(
            site=mock_site_no_http,
            user=User(client=mock_site_no_http.client, id=1, name="tester", unix_name="tester"),
            joined_at=None,
        )

        with patch.object(SiteMember, "get", return_value=[member]) as mock_get:
            first = getattr(mock_site_no_http, property_name)
            second = getattr(mock_site_no_http, property_name)

        assert first == [member]
        assert second is first
        if group:
            mock_get.assert_called_once_with(mock_site_no_http, group)
        else:
            mock_get.assert_called_once_with(mock_site_no_http)


class TestSiteChangeDataclass:
    """SiteChangeデータクラスのテスト"""

    _UNSET = object()

    @staticmethod
    def _site_change(
        mock_site_no_http: Site,
        *,
        site: Any = _UNSET,
        flags: Any,
        page_fullname: Any = "test-page",
        page_title: Any = "Test Page",
        revision_no: Any = 1,
        changed_by: Any = _UNSET,
        changed_at: Any = _UNSET,
        comment: Any = None,
    ) -> SiteChange:
        if changed_by is TestSiteChangeDataclass._UNSET:
            changed_by = User(client=mock_site_no_http.client, id=1, name="tester", unix_name="tester")
        if changed_at is TestSiteChangeDataclass._UNSET:
            changed_at = datetime(2026, 6, 6)
        if site is TestSiteChangeDataclass._UNSET:
            site = mock_site_no_http

        return SiteChange(
            site=site,
            page_fullname=page_fullname,
            page_title=page_title,
            revision_no=revision_no,
            changed_by=changed_by,
            changed_at=changed_at,
            flags=flags,
            comment=comment,
        )

    @pytest.mark.parametrize("flags", [None, True, "S", ("S",), 1])
    def test_init_rejects_non_list_flags(self, mock_site_no_http: Site, flags: Any) -> None:
        """SiteChange初期化時のflagsはlistだけ受け付ける"""
        with pytest.raises(ValueError, match="flags must be a list"):
            self._site_change(mock_site_no_http, flags=flags)

    @pytest.mark.parametrize("flag", [None, True, 1, {"flag": "S"}])
    def test_init_rejects_non_string_flag_entries(self, mock_site_no_http: Site, flag: Any) -> None:
        """SiteChange初期化時のflags要素は文字列だけ受け付ける"""
        with pytest.raises(ValueError, match="flags list entries must be strings"):
            self._site_change(mock_site_no_http, flags=[flag])

    @pytest.mark.parametrize("site", [None, True, "test-site", {"unix_name": "test-site"}, object()])
    def test_init_rejects_malformed_site(self, mock_site_no_http: Site, site: Any) -> None:
        """SiteChange初期化時のsiteはSiteだけ受け付ける"""
        with pytest.raises(ValueError, match="site must be a Site"):
            self._site_change(mock_site_no_http, site=site, flags=["S"])

    def test_init_accepts_string_flags(self, mock_site_no_http: Site) -> None:
        """SiteChange初期化時の文字列flagsは保持する"""
        change = self._site_change(mock_site_no_http, flags=["S", "N"])

        assert change.flags == ["S", "N"]

    def test_str_representation_includes_key_fields(self, mock_site_no_http: Site) -> None:
        change = self._site_change(mock_site_no_http, flags=["S", "N"])

        assert str(change) == (
            "SiteChange(page_fullname=test-page, revision_no=1, "
            "changed_by=User(id=1, name=tester, unix_name=tester), "
            "changed_at=2026-06-06 00:00:00, flags=['S', 'N'])"
        )

    @pytest.mark.parametrize("revision_no", [None, True, False, "1", 1.0, []])
    def test_init_rejects_malformed_revision_numbers(self, mock_site_no_http: Site, revision_no: Any) -> None:
        """SiteChange初期化時のrevision_noは非bool整数だけ受け付ける"""
        with pytest.raises(ValueError, match="revision_no must be an integer"):
            self._site_change(mock_site_no_http, flags=["S"], revision_no=revision_no)

    @pytest.mark.parametrize("revision_no", [-1, -100])
    def test_init_rejects_negative_revision_numbers(self, mock_site_no_http: Site, revision_no: int) -> None:
        """SiteChange初期化時のrevision_noは負数を受け付けない"""
        with pytest.raises(ValueError, match="revision_no must be non-negative"):
            self._site_change(mock_site_no_http, flags=["S"], revision_no=revision_no)

    def test_init_accepts_zero_revision_number(self, mock_site_no_http: Site) -> None:
        """SiteChange初期化時のrevision_no=0は非負値として保持する"""
        change = self._site_change(mock_site_no_http, flags=["S"], revision_no=0)

        assert change.revision_no == 0

    @pytest.mark.parametrize(
        ("field", "value", "message"),
        [
            ("page_fullname", None, "page_fullname must be a string"),
            ("page_fullname", True, "page_fullname must be a string"),
            ("page_fullname", 1, "page_fullname must be a string"),
            ("page_fullname", [], "page_fullname must be a string"),
            ("page_title", None, "page_title must be a string"),
            ("page_title", True, "page_title must be a string"),
            ("page_title", 1, "page_title must be a string"),
            ("page_title", [], "page_title must be a string"),
            ("comment", True, "comment must be a string or None"),
            ("comment", 1, "comment must be a string or None"),
            ("comment", [], "comment must be a string or None"),
        ],
    )
    def test_init_rejects_malformed_text_fields(
        self, mock_site_no_http: Site, field: str, value: Any, message: str
    ) -> None:
        """SiteChange初期化時のテキスト項目は文字列型だけ受け付ける"""
        with pytest.raises(ValueError, match=message):
            self._site_change(mock_site_no_http, flags=["S"], **{field: value})

    @pytest.mark.parametrize("page_fullname", ["", "   "])
    def test_init_rejects_blank_page_fullnames(self, mock_site_no_http: Site, page_fullname: str) -> None:
        """SiteChange初期化時のpage_fullnameは空白だけの文字列を受け付けない"""
        with pytest.raises(ValueError, match="page_fullname must not be empty"):
            self._site_change(mock_site_no_http, flags=["S"], page_fullname=page_fullname)

    def test_init_allows_blank_page_title(self, mock_site_no_http: Site) -> None:
        """SiteChange初期化時のpage_titleは空文字を表示値として保持する"""
        change = self._site_change(mock_site_no_http, flags=["S"], page_title="")

        assert change.page_title == ""

    @pytest.mark.parametrize("comment", [None, "", "Updated source"])
    def test_init_accepts_optional_string_comment(self, mock_site_no_http: Site, comment: str | None) -> None:
        """SiteChange初期化時のcommentはNoneまたは文字列を保持する"""
        change = self._site_change(mock_site_no_http, flags=["S"], comment=comment)

        assert change.comment == comment

    @pytest.mark.parametrize("changed_by", [None, True, 1, "tester", {"id": 1}])
    def test_init_rejects_malformed_changed_by(self, mock_site_no_http: Site, changed_by: Any) -> None:
        """SiteChange初期化時のchanged_byはAbstractUserだけ受け付ける"""
        with pytest.raises(ValueError, match="changed_by must be an AbstractUser"):
            self._site_change(mock_site_no_http, flags=["S"], changed_by=changed_by)

    @pytest.mark.parametrize("retained_id", [True, False, "1", 1.0, []])
    def test_init_rejects_malformed_retained_changed_by_ids(self, mock_site_no_http: Site, retained_id: object) -> None:
        """SiteChange初期化時のchanged_by.idはNoneまたは非bool整数だけ受け付ける"""
        changed_by = User(client=mock_site_no_http.client, id=1, name="tester", unix_name="tester")
        _mutate_retained_user_id(changed_by, retained_id)

        with pytest.raises(ValueError, match="changed_by.id must be an integer or None"):
            self._site_change(mock_site_no_http, flags=["S"], changed_by=changed_by)

    @pytest.mark.parametrize("retained_id", [-1, -100])
    def test_init_rejects_negative_retained_changed_by_ids(self, mock_site_no_http: Site, retained_id: int) -> None:
        """SiteChange初期化時のchanged_by.idは負数を受け付けない"""
        changed_by = User(client=mock_site_no_http.client, id=1, name="tester", unix_name="tester")
        _mutate_retained_user_id(changed_by, retained_id)

        with pytest.raises(ValueError, match="changed_by.id must be non-negative or None"):
            self._site_change(mock_site_no_http, flags=["S"], changed_by=changed_by)

    @pytest.mark.parametrize("retained_id", [None, 0])
    def test_init_accepts_optional_retained_changed_by_ids(
        self, mock_site_no_http: Site, retained_id: int | None
    ) -> None:
        """SiteChange初期化時のchanged_by.idはNoneと0を互換値として保持する"""
        changed_by = User(client=mock_site_no_http.client, id=1, name="tester", unix_name="tester")
        _mutate_retained_user_id(changed_by, retained_id)

        change = self._site_change(mock_site_no_http, flags=["S"], changed_by=changed_by)

        assert change.changed_by.id == retained_id

    def test_init_rejects_changed_by_from_different_client(self, mock_site_no_http: Site) -> None:
        """SiteChange初期化時のchanged_byはsiteと同じClientだけ受け付ける"""
        other_client = create_mock_client()
        changed_by = User(client=other_client, id=1, name="tester", unix_name="tester")

        with pytest.raises(ValueError, match="changed_by must belong to the site"):
            self._site_change(mock_site_no_http, flags=["S"], changed_by=changed_by)

    @pytest.mark.parametrize("changed_at", [None, True, 1, "2026-06-06", []])
    def test_init_rejects_malformed_changed_at(self, mock_site_no_http: Site, changed_at: Any) -> None:
        """SiteChange初期化時のchanged_atはdatetimeだけ受け付ける"""
        with pytest.raises(ValueError, match="changed_at must be a datetime"):
            self._site_change(mock_site_no_http, flags=["S"], changed_at=changed_at)


class TestSitePagesAccessor:
    """Site.pagesアクセサのテスト"""

    @staticmethod
    def _page(site: Site, fullname: str, page_id: int) -> Page:
        category, name = fullname.split(":", 1) if ":" in fullname else ("_default", fullname)
        page = Page(
            site=site,
            fullname=fullname,
            name=name,
            category=category,
            title=fullname,
            children_count=0,
            comments_count=0,
            size=0,
            rating=0,
            votes_count=0,
            rating_percent=None,
            revisions_count=0,
            parent_fullname=None,
            tags=[],
            created_by=None,
            created_at=None,
            updated_by=None,
            updated_at=None,
            commented_by=None,
            commented_at=None,
        )
        page.id = page_id
        return page

    @staticmethod
    def _source_response(wiki_text: str) -> MagicMock:
        response = MagicMock()
        response.json.return_value = {"body": f'<div class="page-source">\n\t{wiki_text}\n</div>'}
        return response

    def test_iter_search_fetches_bounded_offset_pages(self, mock_site_no_http: Site) -> None:
        """iter_searchはlimit内でoffsetを進めながらページを逐次取得する"""
        search_calls = []

        def search_pages(site: Site, query) -> PageCollection:
            search_calls.append(query)
            pages = [
                self._page(site, f"page-{query.offset + index}", query.offset + index)
                for index in range(query.limit or 0)
            ]
            return PageCollection(site, pages)

        with patch.object(PageCollection, "search_pages", side_effect=search_pages):
            pages = list(
                mock_site_no_http.pages.iter_search(
                    category="_default",
                    tags="scp",
                    perPage=2,
                    limit=5,
                )
            )

        assert len(pages) == 5
        assert [query.offset for query in search_calls] == [0, 2, 4]
        assert [query.limit for query in search_calls] == [2, 2, 1]
        assert [query.perPage for query in search_calls] == [2, 2, 2]
        assert [query.category for query in search_calls] == ["_default", "_default", "_default"]
        assert [query.tags for query in search_calls] == ["scp", "scp", "scp"]

    @staticmethod
    def _count_response(data: dict[str, Any]) -> MagicMock:
        response = MagicMock()
        response.json.return_value = data
        return response

    def test_count_all_pages_live_shape(
        self, mock_site_no_http: Site, site_count_pages_live_all: dict[str, Any]
    ) -> None:
        """count()はlive CountPagesModule形状から全ページ数を返す (sandbox-for-codex, 2026-12-30 capture)"""
        mock_site_no_http.amc_request = MagicMock(return_value=[self._count_response(site_count_pages_live_all)])

        assert mock_site_no_http.pages.count() == 48453
        mock_site_no_http.amc_request.assert_called_once_with(
            [
                {
                    "moduleName": "list/CountPagesModule",
                    "module_body": "%%count%%",
                    "pagetype": "*",
                    "category": "*",
                }
            ]
        )

    def test_count_with_tags_live_shape(
        self, mock_site_no_http: Site, site_count_pages_live_tags_a: dict[str, Any]
    ) -> None:
        """count(tags=...)は選択条件だけを送り、live形状の件数を返す (sandbox-for-codex, 2026-12-30 capture)"""
        mock_site_no_http.amc_request = MagicMock(return_value=[self._count_response(site_count_pages_live_tags_a)])

        assert mock_site_no_http.pages.count(tags=["a"], limit=1, order="title asc") == 6
        mock_site_no_http.amc_request.assert_called_once_with(
            [
                {
                    "moduleName": "list/CountPagesModule",
                    "module_body": "%%count%%",
                    "pagetype": "*",
                    "category": "*",
                    "tags": "a",
                }
            ]
        )

    def test_count_zero_live_shape(self, mock_site_no_http: Site, site_count_pages_live_zero: dict[str, Any]) -> None:
        """存在しないタグのcountは0を返す (sandbox-for-codex, 2026-12-30 capture)"""
        mock_site_no_http.amc_request = MagicMock(return_value=[self._count_response(site_count_pages_live_zero)])

        assert mock_site_no_http.pages.count(tags="zzz-no-such-tag-xyz") == 0

    def test_count_rejects_unparseable_body(self, mock_site_no_http: Site) -> None:
        mock_site_no_http.amc_request = MagicMock(
            return_value=[self._count_response({"status": "ok", "body": '<div class="list-pages-box"></div>'})]
        )

        with pytest.raises(NoElementException, match="Page count is not found"):
            mock_site_no_http.pages.count()

    def test_calendar_bare_live_shape(
        self, mock_site_no_http: Site, site_page_calendar_live_bare: dict[str, Any]
    ) -> None:
        """calendar()はlive PageCalendarModule形状から年・月別件数を返す (sandbox-for-codex, 2026-12-30 capture)"""
        mock_site_no_http.amc_request = MagicMock(return_value=[self._count_response(site_page_calendar_live_bare)])

        assert mock_site_no_http.pages.calendar() == (
            PageCalendarYear(
                year=2026,
                count=47537,
                months=(
                    PageCalendarMonth(month=12, count=17075),
                    PageCalendarMonth(month=11, count=24431),
                    PageCalendarMonth(month=7, count=108),
                    PageCalendarMonth(month=6, count=26),
                    PageCalendarMonth(month=5, count=5897),
                ),
            ),
        )
        mock_site_no_http.amc_request.assert_called_once_with([{"moduleName": "list/PageCalendarModule"}])

    def test_calendar_category_star_live_shape(
        self, mock_site_no_http: Site, site_page_calendar_live_category_star: dict[str, Any]
    ) -> None:
        """calendar(category="*")は全カテゴリのlive形状を返す (sandbox-for-codex, 2026-12-30 capture)"""
        mock_site_no_http.amc_request = MagicMock(
            return_value=[self._count_response(site_page_calendar_live_category_star)]
        )

        result = mock_site_no_http.pages.calendar(category="*")

        assert result[0].count == 48397
        assert [(m.month, m.count) for m in result[0].months] == [
            (12, 17105),
            (11, 24770),
            (9, 5),
            (8, 3),
            (7, 162),
            (6, 26),
            (5, 6326),
        ]
        mock_site_no_http.amc_request.assert_called_once_with(
            [{"moduleName": "list/PageCalendarModule", "category": "*"}]
        )

    def test_calendar_category_list_live_shape(
        self, mock_site_no_http: Site, site_page_calendar_live_category_multi: dict[str, Any]
    ) -> None:
        """calendar(category="_default,system")はカテゴリ合算のlive形状を返す (sandbox-for-codex, 2026-12-30 capture)"""
        mock_site_no_http.amc_request = MagicMock(
            return_value=[self._count_response(site_page_calendar_live_category_multi)]
        )

        result = mock_site_no_http.pages.calendar(category="_default,system")

        assert result[0].count == 47542
        assert result[0].months[-1] == PageCalendarMonth(month=5, count=5902)

    @pytest.mark.parametrize("category", ["", "   ", 123])
    def test_calendar_rejects_invalid_category(self, mock_site_no_http: Site, category: Any) -> None:
        with pytest.raises(ValueError, match="category must be a non-empty string or None"):
            mock_site_no_http.pages.calendar(category=category)

    def test_calendar_empty_box_returns_no_years(self, mock_site_no_http: Site) -> None:
        mock_site_no_http.amc_request = MagicMock(
            return_value=[self._count_response({"status": "ok", "body": '<div class="page-calendar-box"></div>'})]
        )

        assert mock_site_no_http.pages.calendar() == ()

    def test_calendar_rejects_missing_box(self, mock_site_no_http: Site) -> None:
        mock_site_no_http.amc_request = MagicMock(
            return_value=[self._count_response({"status": "ok", "body": "<div></div>"})]
        )

        with pytest.raises(NoElementException, match="Page calendar is not found"):
            mock_site_no_http.pages.calendar()

    @pytest.mark.parametrize(
        "body",
        [
            '<div class="page-calendar-box"><ul><li>no link</li></ul></div>',
            '<div class="page-calendar-box"><ul><li><a href="//date/2026.12">December (1)</a></li></ul></div>',
            '<div class="page-calendar-box"><ul><li><a href="//other">2026 (1)</a></li></ul></div>',
            '<div class="page-calendar-box"><ul><li><a href="//date/2026">2026</a></li></ul></div>',
        ],
    )
    def test_calendar_rejects_unparseable_year(self, mock_site_no_http: Site, body: str) -> None:
        mock_site_no_http.amc_request = MagicMock(return_value=[self._count_response({"status": "ok", "body": body})])

        with pytest.raises(NoElementException, match="Page calendar year is not parseable"):
            mock_site_no_http.pages.calendar()

    @pytest.mark.parametrize(
        "month_item",
        [
            "<li>no link</li>",
            '<li><a href="//date/2026">2026 (1)</a></li>',
        ],
    )
    def test_calendar_rejects_unparseable_month(self, mock_site_no_http: Site, month_item: str) -> None:
        body = (
            '<div class="page-calendar-box"><ul><li><a href="//date/2026">2026 (1)</a>'
            f"<ul>{month_item}</ul></li></ul></div>"
        )
        mock_site_no_http.amc_request = MagicMock(return_value=[self._count_response({"status": "ok", "body": body})])

        with pytest.raises(NoElementException, match="Page calendar month is not parseable"):
            mock_site_no_http.pages.calendar()

    def test_search_delegates_to_page_collection(self, mock_site_no_http: Site) -> None:
        expected = PageCollection(mock_site_no_http, [])

        with patch.object(PageCollection, "search_pages", return_value=expected) as mock_search:
            result = mock_site_no_http.pages.search(category="_default", name="test-page")

        assert result is expected
        assert mock_search.call_args.args[0] is mock_site_no_http
        query = mock_search.call_args.args[1]
        assert query.category == "_default"
        assert query.name == "test-page"

    def test_iter_search_zero_limit_returns_without_search(self, mock_site_no_http: Site) -> None:
        with patch.object(PageCollection, "search_pages", return_value=PageCollection(mock_site_no_http, [])) as search:
            pages = list(mock_site_no_http.pages.iter_search(limit=0))

        assert pages == []
        search.assert_not_called()

    def test_iter_search_rejects_non_positive_per_page(self, mock_site_no_http: Site) -> None:
        with (
            patch.object(PageCollection, "search_pages", return_value=PageCollection(mock_site_no_http, [])) as search,
            pytest.raises(ValueError, match="perPage must be positive"),
        ):
            list(mock_site_no_http.pages.iter_search(perPage=0))

        search.assert_not_called()

    def test_positive_integer_validator_rejects_zero(self, mock_site_no_http: Site) -> None:
        with pytest.raises(ValueError, match="source_batch_size must be greater than 0"):
            mock_site_no_http.pages._validate_positive_integer("source_batch_size", 0)

    def test_iter_search_stops_after_short_page_without_limit(self, mock_site_no_http: Site) -> None:
        """limit未指定では最後の短いページで逐次取得を終了する"""
        search_calls = []
        counts_by_offset = {10: 2, 12: 2, 14: 1}

        def search_pages(site: Site, query) -> PageCollection:
            search_calls.append(query)
            pages = [
                self._page(site, f"page-{query.offset + index}", query.offset + index)
                for index in range(counts_by_offset[query.offset])
            ]
            return PageCollection(site, pages)

        with patch.object(PageCollection, "search_pages", side_effect=search_pages):
            pages = list(mock_site_no_http.pages.iter_search(parent="parent-page", offset=10, perPage=2))

        assert len(pages) == 5
        assert [query.offset for query in search_calls] == [10, 12, 14]
        assert [query.limit for query in search_calls] == [2, 2, 2]
        assert [query.parent for query in search_calls] == ["parent-page", "parent-page", "parent-page"]

    def test_iter_search_required_tags_filters_client_side(self, mock_site_no_http: Site) -> None:
        """iter_searchはListPagesの広いタグ結果を必要タグで絞り込める"""
        first_match = self._page(mock_site_no_http, "fr:scp-001", 101)
        first_match.tags = ["scp", "fr"]
        broad_only = self._page(mock_site_no_http, "scp-001", 102)
        broad_only.tags = ["scp"]
        second_match = self._page(mock_site_no_http, "fr:scp-002", 103)
        second_match.tags = ["scp", "fr", "translated"]
        search_calls = []

        def search_pages(site: Site, query) -> PageCollection:
            search_calls.append(query)
            if query.offset == 0:
                return PageCollection(site, [first_match, broad_only])
            if query.offset == 2:
                return PageCollection(site, [second_match])
            raise AssertionError(f"Unexpected offset: {query.offset}")

        with patch.object(PageCollection, "search_pages", side_effect=search_pages):
            pages = list(
                mock_site_no_http.pages.iter_search(
                    tags="scp",
                    required_tags=["scp", "fr"],
                    perPage=2,
                    limit=2,
                )
            )

        assert [page.fullname for page in pages] == ["fr:scp-001", "fr:scp-002"]
        assert [query.tags for query in search_calls] == ["scp", "scp"]
        assert [query.offset for query in search_calls] == [0, 2]
        assert [query.limit for query in search_calls] == [2, 2]

    def test_iter_search_required_tags_slices_filtered_batch_to_remaining_limit(
        self,
        mock_site_no_http: Site,
    ) -> None:
        """required_tags指定時もcallerのlimitを超えてyieldしない"""
        pages = [self._page(mock_site_no_http, f"fr:scp-{index}", index) for index in range(250)]
        for page in pages:
            page.tags = ["scp", "fr"]

        def search_pages(site: Site, query) -> PageCollection:
            assert query.limit == 250
            return PageCollection(site, pages)

        with patch.object(PageCollection, "search_pages", side_effect=search_pages):
            result = list(
                mock_site_no_http.pages.iter_search(
                    tags="scp",
                    required_tags=["scp", "fr"],
                    perPage=250,
                    limit=1,
                )
            )

        assert [page.fullname for page in result] == ["fr:scp-0"]

    def test_iter_search_required_tags_keeps_remote_chunk_size_after_skips(
        self,
        mock_site_no_http: Site,
    ) -> None:
        """iter_searchは必要タグの非一致を挟んでもremote chunkを縮めない"""
        first_match = self._page(mock_site_no_http, "fr:scp-001", 201)
        first_match.tags = ["scp", "fr"]
        first_broad_only = self._page(mock_site_no_http, "scp-001", 202)
        first_broad_only.tags = ["scp"]
        second_broad_only = self._page(mock_site_no_http, "scp-002", 203)
        second_broad_only.tags = ["scp"]
        second_match = self._page(mock_site_no_http, "fr:scp-002", 204)
        second_match.tags = ["scp", "fr"]
        broad_pages = [first_match, first_broad_only, second_broad_only, second_match]
        search_calls = []

        def search_pages(site: Site, query) -> PageCollection:
            search_calls.append(query)
            limit = query.limit or 0
            return PageCollection(site, broad_pages[query.offset : query.offset + limit])

        with patch.object(PageCollection, "search_pages", side_effect=search_pages):
            pages = list(
                mock_site_no_http.pages.iter_search(
                    tags="scp",
                    required_tags=["scp", "fr"],
                    perPage=2,
                    limit=2,
                )
            )

        assert [page.fullname for page in pages] == ["fr:scp-001", "fr:scp-002"]
        assert [query.offset for query in search_calls] == [0, 2]
        assert [query.limit for query in search_calls] == [2, 2]

    def test_iter_search_required_tags_list_requires_strings(self, mock_site_no_http: Site) -> None:
        """required_tagsのリスト要素は文字列だけ受け付ける"""
        invalid_tags: list[Any] = ["scp", 3]

        with (
            patch.object(
                PageCollection, "search_pages", return_value=PageCollection(mock_site_no_http, [])
            ) as search_pages,
            pytest.raises(ValueError, match="required_tags list entries must be strings"),
        ):
            list(mock_site_no_http.pages.iter_search(required_tags=invalid_tags, limit=1))

        search_pages.assert_not_called()

    @pytest.mark.parametrize(
        "invalid_tags",
        [
            123,
            True,
            ("scp",),
            {"scp": True},
            object(),
        ],
    )
    def test_iter_search_required_tags_must_be_string_list_or_none(
        self,
        mock_site_no_http: Site,
        invalid_tags: Any,
    ) -> None:
        """required_tagsは文字列、リスト、Noneだけ受け付ける"""
        with (
            patch.object(
                PageCollection, "search_pages", return_value=PageCollection(mock_site_no_http, [])
            ) as search_pages,
            pytest.raises(ValueError, match="required_tags must be a string, list, or None"),
        ):
            list(mock_site_no_http.pages.iter_search(required_tags=invalid_tags, limit=1))

        search_pages.assert_not_called()

    def test_iter_sources_source_batch_size_must_be_integer(self, mock_site_no_http: Site) -> None:
        """source_batch_sizeは検索前に整数として検証する"""
        invalid_sizes: tuple[Any, ...] = ("2", 1.5)
        for invalid_size in invalid_sizes:
            with (
                patch.object(
                    PageCollection, "search_pages", return_value=PageCollection(mock_site_no_http, [])
                ) as search_pages,
                pytest.raises(ValueError, match="source_batch_size must be an integer"),
            ):
                list(mock_site_no_http.pages.iter_sources(limit=1, source_batch_size=invalid_size))

            search_pages.assert_not_called()

    def test_iter_sources_fallback_batch_size_must_be_integer(self, mock_site_no_http: Site) -> None:
        """fallback_batch_sizeは検索前に整数として検証する"""
        invalid_sizes: tuple[Any, ...] = ("1", 1.5)
        for invalid_size in invalid_sizes:
            with (
                patch.object(
                    PageCollection, "search_pages", return_value=PageCollection(mock_site_no_http, [])
                ) as search_pages,
                pytest.raises(ValueError, match="fallback_batch_size must be an integer"),
            ):
                list(mock_site_no_http.pages.iter_sources(limit=1, fallback_batch_size=invalid_size))

            search_pages.assert_not_called()

    @pytest.mark.parametrize(
        ("kwargs", "message"),
        [
            ({"source_batch_size": True}, "source_batch_size must be an integer"),
            ({"source_batch_size": False}, "source_batch_size must be an integer"),
            ({"fallback_batch_size": True}, "fallback_batch_size must be an integer"),
            ({"fallback_batch_size": False}, "fallback_batch_size must be an integer"),
        ],
    )
    def test_iter_sources_batch_sizes_reject_booleans_before_search(
        self, mock_site_no_http: Site, kwargs: dict[str, Any], message: str
    ) -> None:
        """iter_sourcesのバッチサイズはboolを整数として受け入れない"""
        with (
            patch.object(
                PageCollection, "search_pages", return_value=PageCollection(mock_site_no_http, [])
            ) as search_pages,
            pytest.raises(ValueError, match=message),
        ):
            list(mock_site_no_http.pages.iter_sources(limit=1, **kwargs))

        search_pages.assert_not_called()

    def test_iter_sources_yields_sources_in_search_order(self, mock_site_no_http: Site) -> None:
        """iter_sourcesは検索順を保ったままsourceを分割取得して結果を返す"""
        pages = [
            self._page(mock_site_no_http, "page-one", 101),
            self._page(mock_site_no_http, "page-two", 102),
            self._page(mock_site_no_http, "page-three", 103),
        ]

        def search_pages(site: Site, query) -> PageCollection:
            assert query.tags == "scp"
            assert query.limit == 3
            assert query.perPage == 3
            return PageCollection(site, pages)

        def source_responses(request_bodies: list[dict[str, Any]]) -> tuple[MagicMock, ...]:
            return tuple(self._source_response(f"source {body['page_id']}") for body in request_bodies)

        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(side_effect=source_responses)

        with patch.object(PageCollection, "search_pages", side_effect=search_pages):
            results = list(
                mock_site_no_http.pages.iter_sources(
                    tags="scp",
                    perPage=3,
                    limit=3,
                    source_batch_size=2,
                )
            )

        assert [result.ok for result in results] == [True, True, True]
        assert [result.page for result in results] == pages
        assert [result.source.wiki_text if result.source is not None else None for result in results] == [
            "source 101",
            "source 102",
            "source 103",
        ]
        assert [result.error for result in results] == [None, None, None]
        assert [len(call.args[0]) for call in mock_site_no_http.amc_request_with_retry.call_args_list] == [2, 1]
        mock_site_no_http.amc_request.assert_not_called()

    def test_iter_sources_required_tags_skips_source_fetch_for_nonmatching_pages(self, mock_site_no_http: Site) -> None:
        """iter_sourcesの必要タグ絞り込みは非一致ページのsource取得を避ける"""
        matching_page = self._page(mock_site_no_http, "fr:scp-001", 101)
        matching_page.tags = ["scp", "fr"]
        broad_only = self._page(mock_site_no_http, "scp-001", 102)
        broad_only.tags = ["scp"]
        search_calls = []

        def search_pages(site: Site, query) -> PageCollection:
            search_calls.append(query)
            if query.offset == 0:
                return PageCollection(site, [matching_page, broad_only])
            if query.offset == 2:
                return PageCollection(site, [])
            raise AssertionError(f"Unexpected offset: {query.offset}")

        def source_responses(request_bodies: list[dict[str, Any]]) -> tuple[MagicMock, ...]:
            return tuple(self._source_response(f"source {body['page_id']}") for body in request_bodies)

        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(side_effect=source_responses)

        with patch.object(PageCollection, "search_pages", side_effect=search_pages):
            results = list(
                mock_site_no_http.pages.iter_sources(
                    tags="scp",
                    required_tags="scp fr",
                    perPage=2,
                    source_batch_size=2,
                )
            )

        assert [result.page.fullname for result in results] == ["fr:scp-001"]
        assert [result.wiki_text for result in results] == ["source 101"]
        request_bodies = mock_site_no_http.amc_request_with_retry.call_args.args[0]
        assert [body["page_id"] for body in request_bodies] == [101]
        assert [query.offset for query in search_calls] == [0, 2]
        mock_site_no_http.amc_request.assert_not_called()

    def test_iter_sources_falls_back_and_reports_page_failures(self, mock_site_no_http: Site) -> None:
        """iter_sourcesはbatch失敗分だけ小さいbatchで再試行しページ単位の失敗を返す"""
        pages = [
            self._page(mock_site_no_http, "page-one", 201),
            self._page(mock_site_no_http, "page-two", 202),
            self._page(mock_site_no_http, "page-three", 203),
        ]
        requested_page_ids = []

        def search_pages(site: Site, query) -> PageCollection:
            return PageCollection(site, pages)

        def source_responses(request_bodies: list[dict[str, Any]]) -> tuple[MagicMock | None, ...]:
            page_ids = [body["page_id"] for body in request_bodies]
            requested_page_ids.append(page_ids)
            if page_ids == [201, 202, 203]:
                return (self._source_response("source 201"), None, None)
            if page_ids == [202]:
                return (self._source_response("source 202 fallback"),)
            if page_ids == [203]:
                return (None,)
            raise AssertionError(f"Unexpected source request ids: {page_ids}")

        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(side_effect=source_responses)

        with patch.object(PageCollection, "search_pages", side_effect=search_pages):
            results = list(
                mock_site_no_http.pages.iter_sources(
                    limit=3,
                    perPage=3,
                    source_batch_size=3,
                    fallback_batch_size=1,
                )
            )

        assert requested_page_ids == [[201, 202, 203], [202], [203]]
        assert [result.page for result in results] == pages
        assert [result.ok for result in results] == [True, True, False]
        assert [result.source.wiki_text if result.source is not None else None for result in results] == [
            "source 201",
            "source 202 fallback",
            None,
        ]
        assert isinstance(results[2].error, NotFoundException)
        assert "page-three" in str(results[2].error)
        mock_site_no_http.amc_request.assert_not_called()

    def test_iter_sources_splits_failed_fallback_batches_to_single_pages(self, mock_site_no_http: Site) -> None:
        pages = [
            self._page(mock_site_no_http, "page-one", 701),
            self._page(mock_site_no_http, "page-two", 702),
        ]

        def search_pages(site: Site, query) -> PageCollection:
            return PageCollection(site, pages)

        responses = [
            UnexpectedException("batch failed"),
            UnexpectedException("fallback batch failed"),
            (self._source_response("source 701"),),
            UnexpectedException("single page failed"),
        ]
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(side_effect=responses)

        with patch.object(PageCollection, "search_pages", side_effect=search_pages):
            results = list(
                mock_site_no_http.pages.iter_sources(
                    limit=2,
                    perPage=2,
                    source_batch_size=2,
                    fallback_batch_size=2,
                )
            )

        assert [result.ok for result in results] == [True, False]
        assert results[0].wiki_text == "source 701"
        assert results[1].error_message == "single page failed"
        assert [len(call.args[0]) for call in mock_site_no_http.amc_request_with_retry.call_args_list] == [2, 2, 1, 1]

    def test_iter_sources_clears_batch_error_when_single_page_fallback_succeeds(self, mock_site_no_http: Site) -> None:
        page = self._page(mock_site_no_http, "page-one", 703)

        def search_pages(site: Site, query) -> PageCollection:
            return PageCollection(site, [page])

        responses = [
            UnexpectedException("batch failed"),
            (self._source_response("source 703"),),
        ]
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(side_effect=responses)

        with patch.object(PageCollection, "search_pages", side_effect=search_pages):
            results = list(
                mock_site_no_http.pages.iter_sources(
                    limit=1,
                    perPage=1,
                    source_batch_size=1,
                    fallback_batch_size=1,
                )
            )

        assert [result.ok for result in results] == [True]
        assert results[0].wiki_text == "source 703"

    def test_source_results_skips_page_populated_during_failed_multi_page_fallback(
        self, mock_site_no_http: Site
    ) -> None:
        pages = [
            self._page(mock_site_no_http, "page-one", 704),
            self._page(mock_site_no_http, "page-two", 705),
        ]
        call_no = 0

        def get_page_sources_error(batch: list[Page]) -> Exception:
            nonlocal call_no
            call_no += 1
            if call_no == 2:
                batch[0]._source = PageSource(page=batch[0], wiki_text="source 704")
            return UnexpectedException(f"failed {call_no}")

        with patch.object(mock_site_no_http.pages, "_get_page_sources_error", side_effect=get_page_sources_error):
            results = list(mock_site_no_http.pages._source_results(pages, fallback_batch_size=2))

        assert [result.ok for result in results] == [True, False]
        assert results[0].wiki_text == "source 704"
        assert results[1].error_message == "failed 3"

    def test_iter_sources_retries_missing_pages_when_fallback_batch_is_large(self, mock_site_no_http: Site) -> None:
        """fallback_batch_sizeが大きくても未取得ページは再試行する"""
        pages = [
            self._page(mock_site_no_http, "page-one", 301),
            self._page(mock_site_no_http, "page-two", 302),
        ]
        requested_page_ids = []

        def search_pages(site: Site, query) -> PageCollection:
            return PageCollection(site, pages)

        def source_responses(request_bodies: list[dict[str, Any]]) -> tuple[MagicMock | None, ...]:
            page_ids = [body["page_id"] for body in request_bodies]
            requested_page_ids.append(page_ids)
            if page_ids == [301, 302]:
                return (self._source_response("source 301"), None)
            if page_ids == [302]:
                return (self._source_response("source 302 fallback"),)
            raise AssertionError(f"Unexpected source request ids: {page_ids}")

        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(side_effect=source_responses)

        with patch.object(PageCollection, "search_pages", side_effect=search_pages):
            results = list(
                mock_site_no_http.pages.iter_sources(
                    limit=2,
                    perPage=2,
                    source_batch_size=2,
                    fallback_batch_size=10,
                )
            )

        assert requested_page_ids == [[301, 302], [302]]
        assert [result.ok for result in results] == [True, True]
        assert [result.source.wiki_text if result.source is not None else None for result in results] == [
            "source 301",
            "source 302 fallback",
        ]
        mock_site_no_http.amc_request.assert_not_called()

    def test_iter_sources_result_exposes_wiki_text(self, mock_site_no_http: Site) -> None:
        """PageSourceResultからsource本文を直接読める"""
        pages = [
            self._page(mock_site_no_http, "page-one", 351),
            self._page(mock_site_no_http, "page-two", 352),
        ]

        def search_pages(site: Site, query) -> PageCollection:
            return PageCollection(site, pages)

        def source_responses(request_bodies: list[dict[str, Any]]) -> tuple[MagicMock | None, ...]:
            page_ids = [body["page_id"] for body in request_bodies]
            if page_ids == [351, 352]:
                return (self._source_response("source 351"), None)
            if page_ids == [352]:
                return (None,)
            raise AssertionError(f"Unexpected source request ids: {page_ids}")

        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(side_effect=source_responses)

        with patch.object(PageCollection, "search_pages", side_effect=search_pages):
            results = list(
                mock_site_no_http.pages.iter_sources(
                    limit=2,
                    perPage=2,
                    source_batch_size=2,
                    fallback_batch_size=1,
                )
            )

        assert [result.wiki_text for result in results] == ["source 351", None]
        mock_site_no_http.amc_request.assert_not_called()

    def test_iter_sources_result_exposes_page_context(self, mock_site_no_http: Site) -> None:
        """PageSourceResultからページ名とエラーテキストを直接読める"""
        pages = [
            self._page(mock_site_no_http, "page-one", 361),
            self._page(mock_site_no_http, "page-two", 362),
        ]

        def search_pages(site: Site, query) -> PageCollection:
            return PageCollection(site, pages)

        def source_responses(request_bodies: list[dict[str, Any]]) -> tuple[MagicMock | None, ...]:
            page_ids = [body["page_id"] for body in request_bodies]
            if page_ids == [361, 362]:
                return (self._source_response("source 361"), None)
            if page_ids == [362]:
                return (None,)
            raise AssertionError(f"Unexpected source request ids: {page_ids}")

        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(side_effect=source_responses)

        with patch.object(PageCollection, "search_pages", side_effect=search_pages):
            results = list(
                mock_site_no_http.pages.iter_sources(
                    limit=2,
                    perPage=2,
                    source_batch_size=2,
                    fallback_batch_size=1,
                )
            )

        assert [result.fullname for result in results] == ["page-one", "page-two"]
        assert results[0].error_message is None
        assert results[0].error_type is None
        assert results[1].error_message == "Cannot find page source for site: test-site, page: page-two"
        assert results[1].error_type == "NotFoundException"
        mock_site_no_http.amc_request.assert_not_called()

    def test_source_result_exposes_url_without_lookup(self, mock_site_no_http: Site) -> None:
        """PageSourceResult.urlは通信せずページURLを公開する"""
        page = self._page(mock_site_no_http, "page-one", 371)
        page._id = None
        mock_site_no_http.amc_request = MagicMock()

        result = PageSourceResult(page=page, source=None, error=NotFoundException("missing"))

        with patch.object(PageCollection, "get_page_ids") as get_page_ids:
            assert result.url == "https://test-site.wikidot.com/page-one"

        get_page_ids.assert_not_called()
        mock_site_no_http.amc_request.assert_not_called()

    def test_source_result_page_id_does_not_trigger_lookup(self, mock_site_no_http: Site) -> None:
        """PageSourceResult.page_idは未取得IDを通信で補完しない"""
        page = self._page(mock_site_no_http, "page-one", 371)
        page._id = None
        mock_site_no_http.amc_request = MagicMock()

        result = PageSourceResult(page=page, source=None, error=NotFoundException("missing"))

        assert result.page_id is None
        mock_site_no_http.amc_request.assert_not_called()

    @pytest.mark.parametrize("page_id", [True, False, "371", 371.0, []])
    def test_source_result_page_id_rejects_malformed_retained_page_ids(
        self, mock_site_no_http: Site, page_id: Any
    ) -> None:
        """PageSourceResult.page_idは壊れた保持済みIDをそのまま返さない"""
        page = self._page(mock_site_no_http, "page-one", 371)
        page._id = page_id
        mock_site_no_http.amc_request = MagicMock()

        result = PageSourceResult(page=page, source=None, error=NotFoundException("missing"))

        with (
            patch.object(PageCollection, "get_page_ids") as get_page_ids,
            pytest.raises(ValueError, match="page_id must be an integer or None"),
        ):
            _ = result.as_dict()

        get_page_ids.assert_not_called()
        mock_site_no_http.amc_request.assert_not_called()

    def test_source_result_page_id_rejects_negative_retained_page_id(self, mock_site_no_http: Site) -> None:
        """PageSourceResult.page_idは負の保持済みIDをそのまま返さない"""
        page = self._page(mock_site_no_http, "page-one", 371)
        page._id = -1
        mock_site_no_http.amc_request = MagicMock()

        result = PageSourceResult(page=page, source=None, error=NotFoundException("missing"))

        with (
            patch.object(PageCollection, "get_page_ids") as get_page_ids,
            pytest.raises(ValueError, match="page_id must be non-negative or None"),
        ):
            _ = result.as_dict()

        get_page_ids.assert_not_called()
        mock_site_no_http.amc_request.assert_not_called()

    def test_source_result_page_id_accepts_zero_retained_page_id(self, mock_site_no_http: Site) -> None:
        """PageSourceResult.page_idはゼロID互換性を維持する"""
        page = self._page(mock_site_no_http, "page-one", 0)
        result = PageSourceResult(page=page, source=None, error=NotFoundException("missing"))

        assert result.page_id == 0
        assert result.as_dict()["page_id"] == 0

    @pytest.mark.parametrize("page", [None, True, "test-page", {"fullname": "test-page"}, object()])
    def test_source_result_rejects_malformed_pages(self, page: Any) -> None:
        """PageSourceResultのpageはPageだけ受け付ける"""
        with pytest.raises(ValueError, match="page must be a Page"):
            PageSourceResult(page=page, source=None, error=NotFoundException("missing"))

    def test_source_result_rejects_malformed_result_page_site(self, mock_site_no_http: Site) -> None:
        """PageSourceResultのpage.siteはSiteだけ受け付ける"""
        page = self._page(mock_site_no_http, "page-one", 371)
        page.site = cast(Any, {"unix_name": "test-site"})
        mock_site_no_http.amc_request = MagicMock()

        with pytest.raises(ValueError, match="page\\.site must be a Site"):
            PageSourceResult(page=page, source=None, error=NotFoundException("missing"))

        mock_site_no_http.amc_request.assert_not_called()

    def test_source_result_rejects_malformed_result_page_fullname(self, mock_site_no_http: Site) -> None:
        """PageSourceResultのpage.fullnameは文字列だけ受け付ける"""
        page = self._page(mock_site_no_http, "page-one", 371)
        page.fullname = cast(Any, 371)
        mock_site_no_http.amc_request = MagicMock()

        with pytest.raises(ValueError, match="page\\.fullname must be a string"):
            PageSourceResult(page=page, source=None, error=NotFoundException("missing"))

        mock_site_no_http.amc_request.assert_not_called()

    @pytest.mark.parametrize("source", ["source", True, object()])
    def test_source_result_rejects_malformed_source(self, mock_site_no_http: Site, source: Any) -> None:
        """PageSourceResultのsourceはPageSourceまたはNoneだけ受け付ける"""
        page = self._page(mock_site_no_http, "page-one", 371)

        with pytest.raises(ValueError, match="source must be PageSource or None"):
            PageSourceResult(page=page, source=source, error=NotFoundException("missing"))

    def test_source_result_rejects_source_from_different_page(self, mock_site_no_http: Site) -> None:
        """PageSourceResultのsourceは結果ページに属するPageSourceだけ受け付ける"""
        page = self._page(mock_site_no_http, "page-one", 371)
        other_page = self._page(mock_site_no_http, "page-two", 372)
        source = PageSource(page=other_page, wiki_text="source 372")

        with pytest.raises(ValueError, match="source must belong to the result page"):
            PageSourceResult(page=page, source=source)

    def test_source_result_rejects_source_from_different_fullname_when_ids_are_missing(
        self, mock_site_no_http: Site
    ) -> None:
        page = self._page(mock_site_no_http, "page-one", 371)
        page._id = None
        source_page = self._page(mock_site_no_http, "page-two", 372)
        source_page._id = None
        source = PageSource(page=source_page, wiki_text="source")

        with pytest.raises(ValueError, match="source must belong to the result page"):
            PageSourceResult(page=page, source=source)

    def test_source_result_rejects_source_with_malformed_page(self, mock_site_no_http: Site) -> None:
        page = self._page(mock_site_no_http, "page-one", 371)
        source_page = self._page(mock_site_no_http, "page-one", 371)
        source = PageSource(page=source_page, wiki_text="source 371")
        source.page = cast(Any, {"fullname": "page-one"})

        with pytest.raises(ValueError, match="source must belong to the result page"):
            PageSourceResult(page=page, source=source)

    def test_source_result_rejects_source_from_different_site(self, mock_site_no_http: Site) -> None:
        other_site = Site(
            client=mock_site_no_http.client,
            id=987,
            title="Other",
            unix_name="other",
            domain="other.wikidot.com",
            ssl_supported=True,
        )
        page = self._page(mock_site_no_http, "page-one", 371)
        source_page = self._page(other_site, "page-one", 371)
        source = PageSource(page=source_page, wiki_text="source 371")

        with pytest.raises(ValueError, match="source must belong to the result page"):
            PageSourceResult(page=page, source=source)

    def test_source_result_accepts_same_retained_id_despite_renamed_source_fullname(
        self, mock_site_no_http: Site
    ) -> None:
        page = self._page(mock_site_no_http, "page-one", 371)
        source_page = self._page(mock_site_no_http, "renamed-page-one", 371)
        source = PageSource(page=source_page, wiki_text="source 371")

        result = PageSourceResult(page=page, source=source)

        assert result.source is source

    def test_source_result_accepts_source_from_same_logical_page(self, mock_site_no_http: Site) -> None:
        """PageSourceResultのsourceは同一論理ページの別Pageオブジェクトを受け付ける"""
        page = self._page(mock_site_no_http, "page-one", 371)
        source_page = self._page(mock_site_no_http, "page-one", 371)
        source = PageSource(page=source_page, wiki_text="source 371")

        result = PageSourceResult(page=page, source=source)

        assert result.source is source
        assert result.wiki_text == "source 371"

    def test_source_result_accepts_source_from_same_fullname_when_ids_are_missing(
        self, mock_site_no_http: Site
    ) -> None:
        page = self._page(mock_site_no_http, "page-one", 371)
        page._id = None
        source_page = self._page(mock_site_no_http, "page-one", 372)
        source_page._id = None
        source = PageSource(page=source_page, wiki_text="source")

        result = PageSourceResult(page=page, source=source)

        assert result.source is source

    def test_source_result_rejects_malformed_retained_source_page_fullname(self, mock_site_no_http: Site) -> None:
        """PageSourceResultは壊れたsourceページ名を所有判定に使わない"""
        page = self._page(mock_site_no_http, "page-one", 371)
        source_page = self._page(mock_site_no_http, "page-one", 371)
        source_page.fullname = cast(Any, 371)
        source = PageSource(page=source_page, wiki_text="source 371")
        mock_site_no_http.amc_request = MagicMock()

        with (
            patch.object(PageCollection, "get_page_ids") as get_page_ids,
            pytest.raises(ValueError, match="source\\.page\\.fullname must be a string"),
        ):
            PageSourceResult(page=page, source=source)

        get_page_ids.assert_not_called()
        mock_site_no_http.amc_request.assert_not_called()

    @pytest.mark.parametrize(
        ("result_cached_id", "source_cached_id"),
        [
            (True, 1),
            (False, 0),
            ("371", 371),
            (371.0, 371),
            ([], 371),
        ],
    )
    def test_source_result_rejects_malformed_retained_result_page_ids(
        self, mock_site_no_http: Site, result_cached_id: Any, source_cached_id: int
    ) -> None:
        """PageSourceResultは壊れた結果ページIDをsource所有判定に使わない"""
        page = self._page(mock_site_no_http, "page-one", 371)
        page._id = result_cached_id
        source_page = self._page(mock_site_no_http, "page-two", source_cached_id)
        source = PageSource(page=source_page, wiki_text="source 371")
        mock_site_no_http.amc_request = MagicMock()

        with (
            patch.object(PageCollection, "get_page_ids") as get_page_ids,
            pytest.raises(ValueError, match="page.id must be an integer or None"),
        ):
            PageSourceResult(page=page, source=source)

        get_page_ids.assert_not_called()
        mock_site_no_http.amc_request.assert_not_called()

    def test_source_result_rejects_negative_retained_result_page_id(self, mock_site_no_http: Site) -> None:
        """PageSourceResultは負の結果ページIDをsource所有判定に使わない"""
        page = self._page(mock_site_no_http, "page-one", 371)
        page._id = -1
        source_page = self._page(mock_site_no_http, "page-two", 371)
        source = PageSource(page=source_page, wiki_text="source 371")
        mock_site_no_http.amc_request = MagicMock()

        with (
            patch.object(PageCollection, "get_page_ids") as get_page_ids,
            pytest.raises(ValueError, match="page.id must be non-negative or None"),
        ):
            PageSourceResult(page=page, source=source)

        get_page_ids.assert_not_called()
        mock_site_no_http.amc_request.assert_not_called()

    @pytest.mark.parametrize(
        ("result_cached_id", "source_cached_id"),
        [
            (1, True),
            (0, False),
            (371, "371"),
            (371, 371.0),
            (371, []),
        ],
    )
    def test_source_result_rejects_malformed_retained_source_page_ids(
        self, mock_site_no_http: Site, result_cached_id: int, source_cached_id: Any
    ) -> None:
        """PageSourceResultは壊れたsourceページIDをsource所有判定に使わない"""
        page = self._page(mock_site_no_http, "page-one", result_cached_id)
        source_page = self._page(mock_site_no_http, "page-two", 371)
        source_page._id = source_cached_id
        source = PageSource(page=source_page, wiki_text="source 371")
        mock_site_no_http.amc_request = MagicMock()

        with (
            patch.object(PageCollection, "get_page_ids") as get_page_ids,
            pytest.raises(ValueError, match="page.id must be an integer or None"),
        ):
            PageSourceResult(page=page, source=source)

        get_page_ids.assert_not_called()
        mock_site_no_http.amc_request.assert_not_called()

    def test_source_result_rejects_negative_retained_source_page_id(self, mock_site_no_http: Site) -> None:
        """PageSourceResultは負のsourceページIDをsource所有判定に使わない"""
        page = self._page(mock_site_no_http, "page-one", 371)
        source_page = self._page(mock_site_no_http, "page-two", 371)
        source_page._id = -1
        source = PageSource(page=source_page, wiki_text="source 371")
        mock_site_no_http.amc_request = MagicMock()

        with (
            patch.object(PageCollection, "get_page_ids") as get_page_ids,
            pytest.raises(ValueError, match="page.id must be non-negative or None"),
        ):
            PageSourceResult(page=page, source=source)

        get_page_ids.assert_not_called()
        mock_site_no_http.amc_request.assert_not_called()

    def test_source_result_accepts_zero_retained_source_page_ids(self, mock_site_no_http: Site) -> None:
        """PageSourceResultのsource所有判定はゼロID互換性を維持する"""
        page = self._page(mock_site_no_http, "page-one", 0)
        source_page = self._page(mock_site_no_http, "page-one", 0)
        source = PageSource(page=source_page, wiki_text="source zero")

        result = PageSourceResult(page=page, source=source)

        assert result.source is source
        assert result.wiki_text == "source zero"

    @pytest.mark.parametrize("error", ["missing", True, object()])
    def test_source_result_rejects_malformed_error(self, mock_site_no_http: Site, error: Any) -> None:
        """PageSourceResultのerrorはExceptionまたはNoneだけ受け付ける"""
        page = self._page(mock_site_no_http, "page-one", 371)

        with pytest.raises(ValueError, match="error must be an Exception or None"):
            PageSourceResult(page=page, source=None, error=error)

    @pytest.mark.parametrize(
        ("source", "error"),
        [
            (None, None),
            ("valid-source", NotFoundException("also failed")),
        ],
    )
    def test_source_result_rejects_ambiguous_outcomes(
        self, mock_site_no_http: Site, source: str | None, error: Exception | None
    ) -> None:
        """PageSourceResultは成功sourceか失敗errorのどちらか一方だけを保持する"""
        page = self._page(mock_site_no_http, "page-one", 371)
        source_object = PageSource(page=page, wiki_text=source) if source is not None else None

        with pytest.raises(ValueError, match="source and error must describe exactly one outcome"):
            PageSourceResult(page=page, source=source_object, error=error)

    def test_iter_sources_result_exports_ledger_record(self, mock_site_no_http: Site) -> None:
        """PageSourceResultは永続化しやすい辞書形式に変換できる"""
        pages = [
            self._page(mock_site_no_http, "page-one", 371),
            self._page(mock_site_no_http, "page-two", 372),
        ]

        def search_pages(site: Site, query) -> PageCollection:
            return PageCollection(site, pages)

        def source_responses(request_bodies: list[dict[str, Any]]) -> tuple[MagicMock | None, ...]:
            page_ids = [body["page_id"] for body in request_bodies]
            if page_ids == [371, 372]:
                return (self._source_response("source 371"), None)
            if page_ids == [372]:
                return (None,)
            raise AssertionError(f"Unexpected source request ids: {page_ids}")

        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(side_effect=source_responses)

        with patch.object(PageCollection, "search_pages", side_effect=search_pages):
            results = list(
                mock_site_no_http.pages.iter_sources(
                    limit=2,
                    perPage=2,
                    source_batch_size=2,
                    fallback_batch_size=1,
                )
            )

        assert [result.as_dict() for result in results] == [
            {
                "site": "test-site",
                "fullname": "page-one",
                "url": "https://test-site.wikidot.com/page-one",
                "page_id": 371,
                "ok": True,
                "wiki_text": "source 371",
                "error_type": None,
                "error_message": None,
            },
            {
                "site": "test-site",
                "fullname": "page-two",
                "url": "https://test-site.wikidot.com/page-two",
                "page_id": 372,
                "ok": False,
                "wiki_text": None,
                "error_type": "NotFoundException",
                "error_message": "Cannot find page source for site: test-site, page: page-two",
            },
        ]
        mock_site_no_http.amc_request.assert_not_called()

    def test_iter_sources_reports_parse_failures_without_losing_other_pages(self, mock_site_no_http: Site) -> None:
        """source解析失敗はページ単位の失敗にし、同じ検索内の他ページは継続する"""
        pages = [
            self._page(mock_site_no_http, "page-one", 401),
            self._page(mock_site_no_http, "page-two", 402),
            self._page(mock_site_no_http, "page-three", 403),
        ]
        requested_page_ids = []

        def search_pages(site: Site, query) -> PageCollection:
            return PageCollection(site, pages)

        malformed_response = MagicMock()
        malformed_response.json.return_value = {"body": "<div>missing source wrapper</div>"}

        def source_responses(request_bodies: list[dict[str, Any]]) -> tuple[MagicMock, ...]:
            page_ids = [body["page_id"] for body in request_bodies]
            requested_page_ids.append(page_ids)
            if page_ids == [401, 402, 403]:
                return (self._source_response("source 401"), malformed_response, self._source_response("source 403"))
            if page_ids == [402]:
                return (malformed_response,)
            raise AssertionError(f"Unexpected source request ids: {page_ids}")

        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(side_effect=source_responses)

        with patch.object(PageCollection, "search_pages", side_effect=search_pages):
            results = list(
                mock_site_no_http.pages.iter_sources(
                    limit=3,
                    perPage=3,
                    source_batch_size=3,
                    fallback_batch_size=1,
                )
            )

        assert requested_page_ids == [[401, 402, 403], [402]]
        assert [result.ok for result in results] == [True, False, True]
        assert [result.source.wiki_text if result.source is not None else None for result in results] == [
            "source 401",
            None,
            "source 403",
        ]
        assert isinstance(results[1].error, NoElementException)
        assert "page-two" in str(results[1].error)
        mock_site_no_http.amc_request.assert_not_called()


class TestSitePageAccessor:
    """Site.pageアクセサのテスト"""

    @staticmethod
    def _page(site: Site, fullname: str = "test-page", page_id: int = 12345) -> Page:
        return TestSitePagesAccessor._page(site, fullname, page_id)

    @staticmethod
    def _publishable_page(
        site: Site,
        fullname: str = "test-page",
        page_id: int = 12345,
        *,
        wiki_text: str = "Saved source",
    ) -> Page:
        page = TestSitePageAccessor._page(site, fullname, page_id)
        page_mock: Any = page
        page_mock.set_metadata = MagicMock()
        page_mock.refresh_source = MagicMock(return_value=PageSource(page=page, wiki_text=wiki_text))
        return page

    def test_get_falls_back_to_default_category_name(
        self,
        mock_site_no_http: Site,
        mock_page_no_http,
    ) -> None:
        """fullname APIではなく_default/name検索でページを取得する"""
        with patch.object(
            PageCollection,
            "search_pages",
            return_value=PageCollection(mock_site_no_http, [mock_page_no_http]),
        ) as mock_search:
            page = mock_site_no_http.page.get("test-page")

        assert page is mock_page_no_http
        query = mock_search.call_args_list[0].args[1]
        assert query.category == "_default"
        assert query.name == "test-page"

    def test_get_falls_back_to_direct_page_id_when_listpages_is_stale(self, mock_site_no_http: Site) -> None:
        """ListPagesにまだ出ないページは直接URLのpageIdで取得する"""

        def acquire_ids(_site: Site, pages: list) -> list:
            pages[0].id = 12345
            return pages

        with (
            patch.object(PageCollection, "search_pages", return_value=PageCollection(mock_site_no_http, [])),
            patch.object(PageCollection, "_acquire_page_ids", side_effect=acquire_ids),
        ):
            page = mock_site_no_http.page.get("new-page")

        assert page is not None
        assert page.fullname == "new-page"
        assert page.name == "new-page"
        assert page.category == "_default"
        assert page.id == 12345

    def test_get_returns_none_when_direct_page_id_probe_is_404(self, mock_site_no_http: Site) -> None:
        """ListPagesにも直接URLにもないページはNoneを返す"""
        request = httpx.Request("GET", "https://test-site.wikidot.com/missing")
        response = httpx.Response(404, request=request)
        not_found = httpx.HTTPStatusError("not found", request=request, response=response)

        with (
            patch.object(PageCollection, "search_pages", return_value=PageCollection(mock_site_no_http, [])),
            patch.object(PageCollection, "_acquire_page_ids", side_effect=not_found),
        ):
            page = mock_site_no_http.page.get("missing", raise_when_not_found=False)

        assert page is None

    def test_get_direct_page_id_probe_handles_category_fullname(self, mock_site_no_http: Site) -> None:
        with (
            patch.object(PageCollection, "search_pages", return_value=PageCollection(mock_site_no_http, [])),
            patch.object(Page, "id", new_callable=PropertyMock, return_value=123),
        ):
            page = mock_site_no_http.page.get("category:name")

        assert page is not None
        assert page.category == "category"
        assert page.name == "name"

    @pytest.mark.parametrize(
        "unsafe_fullname",
        [".", "..", "missing/../victim", "missing?template=other", "missing#frag", "bad\\name", "bad\nname"],
    )
    def test_get_direct_page_id_probe_rejects_url_control_fullnames(
        self, mock_site_no_http: Site, unsafe_fullname: str
    ) -> None:
        """URL routing syntax in direct fallback fullnames is treated as not found."""
        with (
            patch.object(PageCollection, "search_pages", return_value=PageCollection(mock_site_no_http, [])),
            patch.object(Page, "id", new_callable=PropertyMock, return_value=123) as page_id,
        ):
            page = mock_site_no_http.page.get(unsafe_fullname, raise_when_not_found=False)

        assert page is None
        page_id.assert_not_called()

    def test_get_direct_page_id_probe_reraises_non_404_http_errors(self, mock_site_no_http: Site) -> None:
        request = httpx.Request("GET", "https://test-site.wikidot.com/direct-page")
        response = httpx.Response(500, request=request)
        error = httpx.HTTPStatusError("server error", request=request, response=response)

        with (
            patch.object(PageCollection, "search_pages", return_value=PageCollection(mock_site_no_http, [])),
            patch.object(Page, "id", new_callable=PropertyMock, side_effect=error),
            pytest.raises(httpx.HTTPStatusError),
        ):
            mock_site_no_http.page.get("direct-page")

    def test_get_direct_page_id_probe_returns_none_for_not_found_exception(self, mock_site_no_http: Site) -> None:
        with (
            patch.object(PageCollection, "search_pages", return_value=PageCollection(mock_site_no_http, [])),
            patch.object(Page, "id", new_callable=PropertyMock, side_effect=NotFoundException("missing")),
        ):
            page = mock_site_no_http.page.get("direct-page", raise_when_not_found=False)

        assert page is None

    def test_get_not_found_raises_with_site_context(self, mock_site_no_http: Site) -> None:
        """ListPagesにも直接URLにもないページの例外はサイト名とページ名を含む"""
        request = httpx.Request("GET", "https://test-site.wikidot.com/missing")
        response = httpx.Response(404, request=request)
        not_found = httpx.HTTPStatusError("not found", request=request, response=response)

        with (
            patch.object(PageCollection, "search_pages", return_value=PageCollection(mock_site_no_http, [])),
            patch.object(PageCollection, "_acquire_page_ids", side_effect=not_found),
            pytest.raises(
                NotFoundException,
                match="Page is not found for site: test-site, page: missing",
            ),
        ):
            mock_site_no_http.page.get("missing")

    @pytest.mark.parametrize("raise_when_not_found", [None, "false", 0, 1])
    def test_get_rejects_non_bool_raise_when_not_found_before_lookup(
        self, mock_site_no_http: Site, raise_when_not_found: Any
    ) -> None:
        """page.getのraise_when_not_foundは検索前に真偽値として検証する"""
        with (
            patch.object(PageCollection, "search_pages", return_value=PageCollection(mock_site_no_http, [])) as search,
            patch.object(mock_site_no_http.page, "_get_by_direct_page_id", return_value=None) as direct_lookup,
            pytest.raises(ValueError, match="raise_when_not_found must be a boolean"),
        ):
            mock_site_no_http.page.get("missing", raise_when_not_found=raise_when_not_found)

        search.assert_not_called()
        direct_lookup.assert_not_called()

    @pytest.mark.parametrize("bad_fullname", [None, True, 123, 1.0])
    def test_get_rejects_non_string_fullnames_before_lookup(
        self, mock_site_no_http: Site, bad_fullname: object
    ) -> None:
        """page.getのfullnameは検索前に文字列として検証する"""
        bad_fullname_value: Any = bad_fullname

        with (
            patch.object(PageCollection, "search_pages", return_value=PageCollection(mock_site_no_http, [])) as search,
            patch.object(mock_site_no_http.page, "_get_by_direct_page_id", return_value=None) as direct_lookup,
            pytest.raises(ValueError, match="fullname must be a string"),
        ):
            mock_site_no_http.page.get(bad_fullname_value)

        search.assert_not_called()
        direct_lookup.assert_not_called()

    def test_get_surfaces_unexpected_direct_page_id_probe_errors(self, mock_site_no_http: Site) -> None:
        """直接pageId取得の構造エラーはページ欠落として隠さない"""
        direct_error = UnexpectedException("Unexpected response type for page: stale-page")

        with (
            patch.object(PageCollection, "search_pages", return_value=PageCollection(mock_site_no_http, [])),
            patch.object(PageCollection, "_acquire_page_ids", side_effect=direct_error),
            pytest.raises(UnexpectedException, match="Unexpected response type for page: stale-page"),
        ):
            mock_site_no_http.page.get("stale-page", raise_when_not_found=False)

    def test_create_force_edit_updates_existing_page(self, mock_site_no_http: Site) -> None:
        """force_edit=Trueでは既存ページを編集する"""
        existing_page = MagicMock()
        existing_page.edit.return_value = existing_page
        login_check = MagicMock()
        mock_site_no_http.client.login_check = login_check
        mock_site_no_http.page.get = MagicMock(return_value=existing_page)

        page = mock_site_no_http.page.create(
            "test-page",
            title="Updated Title",
            source="Updated source",
            comment="Overwrite",
            force_edit=True,
        )

        assert page is existing_page
        login_check.assert_called_once()
        existing_page.edit.assert_called_once_with(
            title="Updated Title",
            source="Updated source",
            comment="Overwrite",
            force_edit=True,
        )

    def test_create_delegates_without_force_edit_lookup(self, mock_site_no_http: Site) -> None:
        created_page = self._page(mock_site_no_http, "new-page", 801)
        mock_site_no_http.page.get = MagicMock()

        with patch.object(Page, "create_or_edit", return_value=created_page) as create_or_edit:
            result = mock_site_no_http.page.create(
                "new-page",
                title="New",
                source="source",
                comment="comment",
                force_edit=False,
            )

        assert result is created_page
        mock_site_no_http.page.get.assert_not_called()
        create_or_edit.assert_called_once()

    def test_create_force_edit_delegates_when_existing_page_is_missing(self, mock_site_no_http: Site) -> None:
        created_page = self._page(mock_site_no_http, "new-page", 802)
        mock_site_no_http.page.get = MagicMock(return_value=None)

        with patch.object(Page, "create_or_edit", return_value=created_page) as create_or_edit:
            result = mock_site_no_http.page.create("new-page", source="source", force_edit=True)

        assert result is created_page
        mock_site_no_http.page.get.assert_called_once_with("new-page", raise_when_not_found=False)
        create_or_edit.assert_called_once()

    def test_create_rejects_non_string_source_before_login(self, mock_site_no_http: Site) -> None:
        """createのsourceはログインや既存ページ確認より前に文字列として検証する"""
        invalid_source: Any = 3
        mock_site_no_http.client.login_check = MagicMock()
        mock_site_no_http.page.get = MagicMock()

        with (
            patch.object(Page, "create_or_edit") as create_or_edit,
            pytest.raises(ValueError, match="source must be a string"),
        ):
            mock_site_no_http.page.create("test-page", source=invalid_source)

        mock_site_no_http.client.login_check.assert_not_called()
        mock_site_no_http.page.get.assert_not_called()
        create_or_edit.assert_not_called()

    @pytest.mark.parametrize(
        ("kwargs", "message"),
        [
            ({"title": 3}, "title must be a string"),
            ({"comment": 3}, "comment must be a string"),
        ],
    )
    def test_create_rejects_non_string_text_inputs_before_login(
        self, mock_site_no_http: Site, kwargs: dict[str, Any], message: str
    ) -> None:
        """createのtitle/commentはログインや既存ページ確認より前に文字列として検証する"""
        mock_site_no_http.client.login_check = MagicMock()
        mock_site_no_http.page.get = MagicMock()

        with (
            patch.object(Page, "create_or_edit") as create_or_edit,
            pytest.raises(ValueError, match=message),
        ):
            mock_site_no_http.page.create("test-page", **kwargs)

        mock_site_no_http.client.login_check.assert_not_called()
        mock_site_no_http.page.get.assert_not_called()
        create_or_edit.assert_not_called()

    def test_create_rejects_non_bool_force_edit_before_login(self, mock_site_no_http: Site) -> None:
        """createのforce_editはログインや既存ページ確認より前に真偽値として検証する"""
        invalid_force_edit: Any = "yes"
        mock_site_no_http.client.login_check = MagicMock()
        mock_site_no_http.page.get = MagicMock(return_value=None)

        with (
            patch.object(Page, "create_or_edit") as create_or_edit,
            pytest.raises(ValueError, match="force_edit must be a boolean"),
        ):
            mock_site_no_http.page.create("test-page", force_edit=invalid_force_edit)

        mock_site_no_http.client.login_check.assert_not_called()
        mock_site_no_http.page.get.assert_not_called()
        create_or_edit.assert_not_called()

    @pytest.mark.parametrize("bad_fullname", [None, True, 123, 1.0])
    def test_create_rejects_non_string_fullnames_before_login(
        self, mock_site_no_http: Site, bad_fullname: object
    ) -> None:
        """createのfullnameはログインや既存ページ確認より前に文字列として検証する"""
        bad_fullname_value: Any = bad_fullname
        mock_site_no_http.client.login_check = MagicMock()
        mock_site_no_http.page.get = MagicMock()

        with (
            patch.object(Page, "create_or_edit") as create_or_edit,
            pytest.raises(ValueError, match="fullname must be a string"),
        ):
            mock_site_no_http.page.create(bad_fullname_value)

        mock_site_no_http.client.login_check.assert_not_called()
        mock_site_no_http.page.get.assert_not_called()
        create_or_edit.assert_not_called()

    def test_create_not_logged_in_raises_before_lookup(self, mock_site_no_http: Site) -> None:
        """未ログイン時はforce_editでもページ検索前に拒否する"""
        mock_site_no_http.client.login_check = MagicMock(side_effect=LoginRequiredException("Login required"))
        mock_site_no_http.page.get = MagicMock()

        with pytest.raises(LoginRequiredException):
            mock_site_no_http.page.create("test-page", force_edit=True)

        mock_site_no_http.page.get.assert_not_called()

    def test_create_rejects_malformed_accessor_site_before_login(self, mock_site_no_http: Site) -> None:
        """create時のアクセサsite型異常はログインや保存前に拒否する"""
        malformed_site = MagicMock()
        malformed_site.client.login_check = MagicMock()
        malformed_site.amc_request = MagicMock()
        mock_site_no_http.page.site = cast(Any, malformed_site)
        mock_site_no_http.page.get = MagicMock()

        with (
            patch.object(Page, "create_or_edit") as create_or_edit,
            pytest.raises(ValueError, match="site must be a Site"),
        ):
            mock_site_no_http.page.create("test-page")

        malformed_site.client.login_check.assert_not_called()
        malformed_site.amc_request.assert_not_called()
        mock_site_no_http.page.get.assert_not_called()
        create_or_edit.assert_not_called()

    def test_create_rejects_mutated_site_client_before_login(self, mock_site_no_http: Site) -> None:
        """createは保持Siteのclient差し替えをログインや保存前に拒否する"""
        malformed_client = MagicMock()
        mock_site_no_http.client = cast(Any, malformed_client)
        mock_site_no_http.page.get = MagicMock()

        with (
            patch.object(Page, "create_or_edit") as create_or_edit,
            pytest.raises(ValueError, match="client must be a Client"),
        ):
            mock_site_no_http.page.create("test-page")

        malformed_client.login_check.assert_not_called()
        mock_site_no_http.page.get.assert_not_called()
        create_or_edit.assert_not_called()

    def test_publish_edits_existing_page_sets_metadata_and_verifies_source(self, mock_site_no_http: Site) -> None:
        """既存ページの保存、メタデータ更新、ソース検証を一つのpublish操作で実行する"""
        mock_site_no_http.client.login_check = MagicMock()
        saved_page = self._publishable_page(mock_site_no_http, wiki_text="Saved source")
        saved_page_mock: Any = saved_page
        existing_page = MagicMock()
        existing_page.edit.return_value = saved_page
        mock_site_no_http.page.get = MagicMock(return_value=existing_page)

        result = mock_site_no_http.page.publish(
            "test-page",
            title="Updated Title",
            source="Saved source",
            comment="Automated publish",
            tags=["published", "_hidden"],
            parent_fullname="parent-page",
            metas={"codex-source": "demo"},
            force_edit=True,
            verify_source=True,
        )

        mock_site_no_http.client.login_check.assert_called_once()
        existing_page.edit.assert_called_once_with(
            title="Updated Title",
            source="Saved source",
            comment="Automated publish",
            force_edit=True,
        )
        saved_page_mock.set_metadata.assert_called_once_with(
            tags=["published", "_hidden"],
            parent_fullname="parent-page",
            metas={"codex-source": "demo"},
        )
        saved_page_mock.refresh_source.assert_called_once_with()
        assert result.page is saved_page
        assert result.page_id == 12345
        assert result.source_matches is True
        assert result.tags_updated is True
        assert result.parent_updated is True
        assert result.metas_updated is True

    def test_publish_creates_missing_page_without_optional_steps(self, mock_site_no_http: Site) -> None:
        """未作成ページは作成し、任意のメタデータ更新やソース検証は省略できる"""
        mock_site_no_http.client.login_check = MagicMock()
        created_page = self._publishable_page(mock_site_no_http, "new-page", 67890, wiki_text="New source")
        created_page_mock: Any = created_page
        mock_site_no_http.page.get = MagicMock(return_value=None)

        with patch.object(Page, "create_or_edit", return_value=created_page) as mock_create_or_edit:
            result = mock_site_no_http.page.publish(
                "new-page",
                title="New Title",
                source="New source",
                comment="Initial publish",
            )

        mock_create_or_edit.assert_called_once_with(
            site=mock_site_no_http,
            fullname="new-page",
            title="New Title",
            source="New source",
            comment="Initial publish",
            force_edit=False,
            raise_on_exists=True,
        )
        created_page_mock.set_metadata.assert_not_called()
        created_page_mock.refresh_source.assert_not_called()
        assert result.page is created_page
        assert result.page_id == 67890
        assert result.source_matches is None
        assert result.tags_updated is False
        assert result.parent_updated is False
        assert result.metas_updated is False

    def test_publish_updates_tags_without_parent_metadata(self, mock_site_no_http: Site) -> None:
        mock_site_no_http.client.login_check = MagicMock()
        saved_page = self._publishable_page(mock_site_no_http, wiki_text="Saved source")
        saved_page_mock: Any = saved_page
        existing_page = MagicMock()
        existing_page.edit.return_value = saved_page
        mock_site_no_http.page.get = MagicMock(return_value=existing_page)

        result = mock_site_no_http.page.publish(
            "test-page",
            source="Saved source",
            tags=["published"],
            verify_source=False,
            force_edit=True,
        )

        saved_page_mock.set_metadata.assert_called_once_with(tags=["published"], metas=None)
        assert result.tags_updated is True
        assert result.parent_updated is False
        assert result.metas_updated is False

    def test_publish_rejects_malformed_accessor_site_before_save(self, mock_site_no_http: Site) -> None:
        """publish時のアクセサsite型異常はログインや保存前に拒否する"""
        malformed_site = MagicMock()
        malformed_site.client.login_check = MagicMock()
        malformed_site.amc_request = MagicMock()
        mock_site_no_http.page.site = cast(Any, malformed_site)
        mock_site_no_http.page.get = MagicMock(return_value=None)

        with (
            patch.object(Page, "create_or_edit") as create_or_edit,
            pytest.raises(ValueError, match="site must be a Site"),
        ):
            mock_site_no_http.page.publish("test-page")

        malformed_site.client.login_check.assert_not_called()
        malformed_site.amc_request.assert_not_called()
        mock_site_no_http.page.get.assert_not_called()
        create_or_edit.assert_not_called()

    def test_publish_rejects_mutated_site_client_before_save(self, mock_site_no_http: Site) -> None:
        """publishは保持Siteのclient差し替えをログインや保存前に拒否する"""
        malformed_client = MagicMock()
        mock_site_no_http.client = cast(Any, malformed_client)
        mock_site_no_http.page.get = MagicMock(return_value=None)

        with (
            patch.object(Page, "create_or_edit") as create_or_edit,
            pytest.raises(ValueError, match="client must be a Client"),
        ):
            mock_site_no_http.page.publish("test-page")

        malformed_client.login_check.assert_not_called()
        mock_site_no_http.page.get.assert_not_called()
        create_or_edit.assert_not_called()

    def test_publish_result_reports_create_or_edit_outcome(self, mock_site_no_http: Site) -> None:
        """publishの戻り値は新規作成か既存編集かを判別できる"""
        mock_site_no_http.client.login_check = MagicMock()

        edited_page = self._publishable_page(mock_site_no_http, "existing-page", 11111)
        existing_page = MagicMock()
        existing_page.edit.return_value = edited_page
        mock_site_no_http.page.get = MagicMock(return_value=existing_page)

        edited_result = mock_site_no_http.page.publish("existing-page")

        assert edited_result.created is False
        assert edited_result.operation == "edit"

        created_page = self._publishable_page(mock_site_no_http, "new-page", 22222)
        mock_site_no_http.page.get = MagicMock(return_value=None)

        with patch.object(Page, "create_or_edit", return_value=created_page):
            created_result = mock_site_no_http.page.publish("new-page")

        assert created_result.created is True
        assert created_result.operation == "create"

    def test_publish_result_exposes_aggregate_operation_statuses(self, mock_site_no_http: Site) -> None:
        """publishの戻り値は集約した後続処理ステータスも判別できる"""
        verified_page = self._page(mock_site_no_http, "verified-page", 12345)
        skipped_page = self._page(mock_site_no_http, "skipped-page", 67890)
        failed_page = self._page(mock_site_no_http, "failed-page", 13579)

        verified_with_metadata = PagePublishResult(
            page=verified_page,
            page_id=12345,
            source_matches=True,
            tags_updated=False,
            parent_updated=True,
            metas_updated=False,
        )
        skipped_optional_steps = PagePublishResult(
            page=skipped_page,
            page_id=67890,
            source_matches=None,
            tags_updated=False,
            parent_updated=False,
            metas_updated=False,
        )
        failed_source_check = PagePublishResult(
            page=failed_page,
            page_id=13579,
            source_matches=False,
            tags_updated=False,
            parent_updated=False,
            metas_updated=True,
        )

        assert verified_with_metadata.metadata_updated is True
        assert verified_with_metadata.metadata_update_count == 1
        assert verified_with_metadata.source_verification_requested is True
        assert verified_with_metadata.source_verified is True
        assert verified_with_metadata.source_verification_status == "matched"
        assert skipped_optional_steps.metadata_updated is False
        assert skipped_optional_steps.metadata_update_count == 0
        assert skipped_optional_steps.source_verification_requested is False
        assert skipped_optional_steps.source_verified is False
        assert skipped_optional_steps.source_verification_status == "skipped"
        assert failed_source_check.metadata_updated is True
        assert failed_source_check.metadata_update_count == 1
        assert failed_source_check.source_verification_requested is True
        assert failed_source_check.source_verified is False
        assert failed_source_check.source_verification_status == "mismatched"

    def test_publish_result_exports_audit_record(self, mock_site_no_http: Site) -> None:
        """PagePublishResultは監査ledger向けの辞書形式に変換できる"""
        page = self._page(mock_site_no_http, "test-page", 12345)
        result = PagePublishResult(
            page=page,
            page_id=12345,
            source_matches=True,
            tags_updated=True,
            parent_updated=False,
            metas_updated=True,
            created=False,
        )

        assert result.fullname == "test-page"
        assert result.url == "https://test-site.wikidot.com/test-page"
        assert result.site == "test-site"
        assert result.source_verification_requested is True
        assert result.as_dict() == {
            "site": "test-site",
            "fullname": "test-page",
            "url": "https://test-site.wikidot.com/test-page",
            "page_id": 12345,
            "created": False,
            "operation": "edit",
            "source_matches": True,
            "source_verification_requested": True,
            "source_verification_status": "matched",
            "source_verified": True,
            "tags_updated": True,
            "parent_updated": False,
            "metas_updated": True,
            "metadata_update_count": 2,
            "metadata_updated": True,
        }

    @pytest.mark.parametrize("page", [None, True, "test-page", {"fullname": "test-page"}, object()])
    def test_publish_result_rejects_malformed_pages(self, page: Any) -> None:
        """PagePublishResultのpageはPageだけ受け付ける"""
        with pytest.raises(ValueError, match="page must be a Page"):
            PagePublishResult(
                page=page,
                page_id=12345,
                source_matches=None,
                tags_updated=False,
                parent_updated=False,
                metas_updated=False,
            )

    def test_publish_result_rejects_malformed_result_page_site(self, mock_site_no_http: Site) -> None:
        """PagePublishResultのpage.siteはSiteだけ受け付ける"""
        page = self._page(mock_site_no_http, "test-page", 12345)
        page.site = cast(Any, {"unix_name": "test-site"})
        mock_site_no_http.amc_request = MagicMock()

        with pytest.raises(ValueError, match="page\\.site must be a Site"):
            PagePublishResult(
                page=page,
                page_id=12345,
                source_matches=None,
                tags_updated=False,
                parent_updated=False,
                metas_updated=False,
            )

        mock_site_no_http.amc_request.assert_not_called()

    def test_publish_result_rejects_malformed_result_page_fullname(self, mock_site_no_http: Site) -> None:
        """PagePublishResultのpage.fullnameは文字列だけ受け付ける"""
        page = self._page(mock_site_no_http, "test-page", 12345)
        page.fullname = cast(Any, 12345)
        mock_site_no_http.amc_request = MagicMock()

        with pytest.raises(ValueError, match="page\\.fullname must be a string"):
            PagePublishResult(
                page=page,
                page_id=12345,
                source_matches=None,
                tags_updated=False,
                parent_updated=False,
                metas_updated=False,
            )

        mock_site_no_http.amc_request.assert_not_called()

    @pytest.mark.parametrize("source_matches", ["false", 0, 1, []])
    def test_publish_result_rejects_malformed_source_matches(
        self, mock_site_no_http: Site, source_matches: Any
    ) -> None:
        """PagePublishResultのsource_matchesはboolまたはNoneだけ受け付ける"""
        page = self._page(mock_site_no_http)

        with pytest.raises(ValueError, match="source_matches must be a boolean or None"):
            PagePublishResult(
                page=page,
                page_id=12345,
                source_matches=source_matches,
                tags_updated=False,
                parent_updated=False,
                metas_updated=False,
            )

    @pytest.mark.parametrize("page_id", [None, True, False, "12345", 12345.0, []])
    def test_publish_result_rejects_malformed_page_ids(self, mock_site_no_http: Site, page_id: Any) -> None:
        """PagePublishResultのpage_idは非bool整数だけ受け付ける"""
        page = self._page(mock_site_no_http)

        with pytest.raises(ValueError, match="page_id must be an integer"):
            PagePublishResult(
                page=page,
                page_id=page_id,
                source_matches=None,
                tags_updated=False,
                parent_updated=False,
                metas_updated=False,
            )

    @pytest.mark.parametrize("page_id", [-1, -100])
    def test_publish_result_rejects_negative_page_ids(self, mock_site_no_http: Site, page_id: int) -> None:
        """PagePublishResultのpage_idは負数を受け付けない"""
        page = self._page(mock_site_no_http, "test-page", 12345)
        page._id = None
        mock_site_no_http.amc_request = MagicMock()

        with pytest.raises(ValueError, match="page_id must be non-negative"):
            PagePublishResult(
                page=page,
                page_id=page_id,
                source_matches=None,
                tags_updated=False,
                parent_updated=False,
                metas_updated=False,
            )

        assert page._id is None
        mock_site_no_http.amc_request.assert_not_called()

    def test_publish_result_accepts_zero_page_id(self, mock_site_no_http: Site) -> None:
        """PagePublishResultのpage_idはゼロ互換性を維持する"""
        page = self._page(mock_site_no_http, "test-page", 0)

        result = PagePublishResult(
            page=page,
            page_id=0,
            source_matches=None,
            tags_updated=False,
            parent_updated=False,
            metas_updated=False,
        )

        assert result.page_id == 0
        assert result.as_dict()["page_id"] == 0

    def test_publish_result_rejects_page_id_that_does_not_match_page(self, mock_site_no_http: Site) -> None:
        """PagePublishResultのpage_idは取得済みページIDと一致する必要がある"""
        page = self._page(mock_site_no_http, "test-page", 12345)

        with pytest.raises(ValueError, match="page_id must match the result page"):
            PagePublishResult(
                page=page,
                page_id=67890,
                source_matches=None,
                tags_updated=False,
                parent_updated=False,
                metas_updated=False,
            )

    @pytest.mark.parametrize(
        ("cached_id", "page_id"),
        [
            (True, 1),
            (False, 0),
            ("12345", 12345),
            (12345.0, 12345),
            ([], 12345),
        ],
    )
    def test_publish_result_rejects_malformed_retained_page_ids(
        self, mock_site_no_http: Site, cached_id: Any, page_id: int
    ) -> None:
        """PagePublishResultは壊れた保持済みページIDを整合性判定に使わない"""
        page = self._page(mock_site_no_http, "test-page", page_id)
        page._id = cached_id
        mock_site_no_http.amc_request = MagicMock()

        with (
            patch.object(PageCollection, "get_page_ids") as get_page_ids,
            pytest.raises(ValueError, match="page.id must be an integer or None"),
        ):
            PagePublishResult(
                page=page,
                page_id=page_id,
                source_matches=None,
                tags_updated=False,
                parent_updated=False,
                metas_updated=False,
            )

        get_page_ids.assert_not_called()
        mock_site_no_http.amc_request.assert_not_called()

    def test_publish_result_rejects_negative_retained_page_id(self, mock_site_no_http: Site) -> None:
        """PagePublishResultは負の保持済みページIDを整合性判定に使わない"""
        page = self._page(mock_site_no_http, "test-page", 12345)
        page._id = -1
        mock_site_no_http.amc_request = MagicMock()

        with (
            patch.object(PageCollection, "get_page_ids") as get_page_ids,
            pytest.raises(ValueError, match="page.id must be non-negative or None"),
        ):
            PagePublishResult(
                page=page,
                page_id=12345,
                source_matches=None,
                tags_updated=False,
                parent_updated=False,
                metas_updated=False,
            )

        get_page_ids.assert_not_called()
        mock_site_no_http.amc_request.assert_not_called()

    def test_publish_result_accepts_page_id_when_page_id_is_unloaded(self, mock_site_no_http: Site) -> None:
        """PagePublishResultのpage_idは未取得Pageに対して通信なしで保持できる"""
        page = self._page(mock_site_no_http, "test-page", 12345)
        page._id = None
        mock_site_no_http.amc_request = MagicMock()

        result = PagePublishResult(
            page=page,
            page_id=12345,
            source_matches=None,
            tags_updated=False,
            parent_updated=False,
            metas_updated=False,
        )

        assert result.page_id == 12345
        assert page._id is None
        mock_site_no_http.amc_request.assert_not_called()

    @pytest.mark.parametrize("field_name", ["tags_updated", "parent_updated", "metas_updated", "created"])
    @pytest.mark.parametrize("value", [None, "false", 0, 1])
    def test_publish_result_rejects_malformed_boolean_status_fields(
        self, mock_site_no_http: Site, field_name: str, value: Any
    ) -> None:
        """PagePublishResultの状態フラグはboolだけ受け付ける"""
        page = self._page(mock_site_no_http)
        kwargs: dict[str, Any] = {
            "page": page,
            "page_id": 12345,
            "source_matches": None,
            "tags_updated": False,
            "parent_updated": False,
            "metas_updated": False,
            "created": False,
        }
        kwargs[field_name] = value

        with pytest.raises(ValueError, match=f"{field_name} must be a boolean"):
            PagePublishResult(**kwargs)

    def test_publish_raises_when_verified_source_mismatches(self, mock_site_no_http: Site) -> None:
        """保存後のViewSourceModule取得結果が入力sourceと違う場合は例外にする"""
        mock_site_no_http.client.login_check = MagicMock()
        saved_page = MagicMock()
        saved_page.refresh_source.return_value.wiki_text = "Remote source"
        existing_page = MagicMock()
        existing_page.edit.return_value = saved_page
        mock_site_no_http.page.get = MagicMock(return_value=existing_page)

        with pytest.raises(
            UnexpectedException,
            match="Saved source verification failed for site: test-site, page: test-page",
        ):
            mock_site_no_http.page.publish(
                "test-page",
                title="Updated Title",
                source="Expected source",
                verify_source=True,
            )

        saved_page.set_metadata.assert_not_called()
        saved_page.refresh_source.assert_called_once_with()

    def test_publish_skips_metadata_when_source_verification_fails(self, mock_site_no_http: Site) -> None:
        """source検証に失敗したpublishはタグ・親・メタを更新しない"""
        mock_site_no_http.client.login_check = MagicMock()
        saved_page = MagicMock()
        saved_page.id = 12345
        saved_page.refresh_source.return_value.wiki_text = "Remote source"
        existing_page = MagicMock()
        existing_page.edit.return_value = saved_page
        mock_site_no_http.page.get = MagicMock(return_value=existing_page)

        with pytest.raises(
            UnexpectedException,
            match="Saved source verification failed for site: test-site, page: test-page",
        ):
            mock_site_no_http.page.publish(
                "test-page",
                title="Updated Title",
                source="Expected source",
                tags=["published"],
                parent_fullname="parent-page",
                metas={"codex-source": "demo"},
                verify_source=True,
            )

        saved_page.refresh_source.assert_called_once_with()
        saved_page.set_metadata.assert_not_called()

    def test_publish_verifies_source_with_custom_normalizer(self, mock_site_no_http: Site) -> None:
        """呼び出し側の正規化ルールで保存後ソースを検証できる"""
        mock_site_no_http.client.login_check = MagicMock()
        saved_page = self._publishable_page(mock_site_no_http, wiki_text="\nSaved source\n")
        saved_page_mock: Any = saved_page
        existing_page = MagicMock()
        existing_page.edit.return_value = saved_page
        mock_site_no_http.page.get = MagicMock(return_value=existing_page)

        def normalize_source(text: str) -> str:
            return "\n".join(line.rstrip() for line in text.strip().splitlines())

        result = mock_site_no_http.page.publish(
            "test-page",
            title="Updated Title",
            source="Saved source   \n\n",
            verify_source=True,
            source_normalizer=normalize_source,
        )

        saved_page_mock.refresh_source.assert_called_once_with()
        assert result.source_matches is True

    def test_publish_rejects_non_callable_source_normalizer_before_save(self, mock_site_no_http: Site) -> None:
        """verify_source時のsource_normalizerは保存前にcallableとして検証する"""
        invalid_normalizer: Any = "strip"
        mock_site_no_http.client.login_check = MagicMock()
        mock_site_no_http.page.get = MagicMock(return_value=None)
        created_page = MagicMock()
        created_page.id = 12345
        created_page.refresh_source.return_value.wiki_text = "Saved source"

        with (
            patch.object(Page, "create_or_edit", return_value=created_page) as create_or_edit,
            pytest.raises(ValueError, match="source_normalizer must be callable or None"),
        ):
            mock_site_no_http.page.publish("new-page", verify_source=True, source_normalizer=invalid_normalizer)

        mock_site_no_http.client.login_check.assert_not_called()
        mock_site_no_http.page.get.assert_not_called()
        create_or_edit.assert_not_called()

    def test_publish_rejects_non_string_parent_before_save(self, mock_site_no_http: Site) -> None:
        """publishのparent_fullnameは保存前に文字列またはNoneへ制限する"""
        invalid_parent: Any = 3
        mock_site_no_http.client.login_check = MagicMock()
        mock_site_no_http.page.get = MagicMock()

        with (
            patch.object(Page, "create_or_edit") as create_or_edit,
            pytest.raises(ValueError, match="parent_fullname must be a string or None"),
        ):
            mock_site_no_http.page.publish("new-page", parent_fullname=invalid_parent)

        mock_site_no_http.client.login_check.assert_not_called()
        mock_site_no_http.page.get.assert_not_called()
        create_or_edit.assert_not_called()

    @pytest.mark.parametrize(
        ("invalid_tags", "message"),
        [
            (3, "tags must be a list"),
            ("tag-one tag-two", "tags must be a list"),
            (("tag-one",), "tags must be a list"),
            (["tag-one", 3], "tags list entries must be strings"),
        ],
    )
    def test_publish_rejects_invalid_tags_before_save(
        self,
        mock_site_no_http: Site,
        invalid_tags: Any,
        message: str,
    ) -> None:
        """publishのtagsは保存前に文字列リストとして検証する"""
        mock_site_no_http.client.login_check = MagicMock()
        mock_site_no_http.page.get = MagicMock()

        with (
            patch.object(Page, "create_or_edit") as create_or_edit,
            pytest.raises(ValueError, match=message),
        ):
            mock_site_no_http.page.publish("new-page", tags=invalid_tags)

        mock_site_no_http.client.login_check.assert_not_called()
        mock_site_no_http.page.get.assert_not_called()
        create_or_edit.assert_not_called()

    def test_publish_rejects_invalid_metas_before_save(self, mock_site_no_http: Site) -> None:
        """publishのmetasは保存前に文字列キーと文字列値の辞書として検証する"""
        invalid_metas: dict[str, Any] = {"description": 3}
        mock_site_no_http.client.login_check = MagicMock()
        mock_site_no_http.page.get = MagicMock()

        with (
            patch.object(Page, "create_or_edit") as create_or_edit,
            pytest.raises(ValueError, match="metas values must be strings"),
        ):
            mock_site_no_http.page.publish("new-page", metas=invalid_metas)

        mock_site_no_http.client.login_check.assert_not_called()
        mock_site_no_http.page.get.assert_not_called()
        create_or_edit.assert_not_called()

    def test_publish_rejects_non_string_source_before_save(self, mock_site_no_http: Site) -> None:
        """publishのsourceは保存前に文字列として検証する"""
        invalid_source: Any = 3
        mock_site_no_http.client.login_check = MagicMock()
        mock_site_no_http.page.get = MagicMock()

        with (
            patch.object(Page, "create_or_edit") as create_or_edit,
            pytest.raises(ValueError, match="source must be a string"),
        ):
            mock_site_no_http.page.publish("new-page", source=invalid_source)

        mock_site_no_http.client.login_check.assert_not_called()
        mock_site_no_http.page.get.assert_not_called()
        create_or_edit.assert_not_called()

    @pytest.mark.parametrize(
        ("kwargs", "message"),
        [
            ({"title": 3}, "title must be a string"),
            ({"comment": 3}, "comment must be a string"),
        ],
    )
    def test_publish_rejects_non_string_text_inputs_before_save(
        self, mock_site_no_http: Site, kwargs: dict[str, Any], message: str
    ) -> None:
        """publishのtitle/commentは保存前に文字列として検証する"""
        mock_site_no_http.client.login_check = MagicMock()
        mock_site_no_http.page.get = MagicMock()

        with (
            patch.object(Page, "create_or_edit") as create_or_edit,
            pytest.raises(ValueError, match=message),
        ):
            mock_site_no_http.page.publish("new-page", **kwargs)

        mock_site_no_http.client.login_check.assert_not_called()
        mock_site_no_http.page.get.assert_not_called()
        create_or_edit.assert_not_called()

    @pytest.mark.parametrize("bad_fullname", [None, True, 123, 1.0])
    def test_publish_rejects_non_string_fullnames_before_save(
        self, mock_site_no_http: Site, bad_fullname: object
    ) -> None:
        """publishのfullnameは保存前に文字列として検証する"""
        bad_fullname_value: Any = bad_fullname
        mock_site_no_http.client.login_check = MagicMock()
        mock_site_no_http.page.get = MagicMock(return_value=None)
        created_page = self._publishable_page(mock_site_no_http, "new-page", 12345)

        with (
            patch.object(Page, "create_or_edit", return_value=created_page) as create_or_edit,
            pytest.raises(ValueError, match="fullname must be a string"),
        ):
            mock_site_no_http.page.publish(bad_fullname_value)

        mock_site_no_http.client.login_check.assert_not_called()
        mock_site_no_http.page.get.assert_not_called()
        create_or_edit.assert_not_called()

    @pytest.mark.parametrize(
        ("kwargs", "message"),
        [
            ({"force_edit": "yes"}, "force_edit must be a boolean"),
            ({"verify_source": "false"}, "verify_source must be a boolean"),
        ],
    )
    def test_publish_rejects_non_bool_controls_before_save(
        self, mock_site_no_http: Site, kwargs: dict[str, Any], message: str
    ) -> None:
        """publishのbool制御は保存前に真偽値として検証する"""
        mock_site_no_http.client.login_check = MagicMock()
        mock_site_no_http.page.get = MagicMock(return_value=None)
        created_page = MagicMock()
        created_page.id = 12345
        created_page.refresh_source.return_value.wiki_text = ""

        with (
            patch.object(Page, "create_or_edit", return_value=created_page) as create_or_edit,
            pytest.raises(ValueError, match=message),
        ):
            mock_site_no_http.page.publish("new-page", **kwargs)

        mock_site_no_http.client.login_check.assert_not_called()
        mock_site_no_http.page.get.assert_not_called()
        create_or_edit.assert_not_called()
        created_page.refresh_source.assert_not_called()

    def test_publish_post_save_visibility_attempts_must_be_integer_before_save(self, mock_site_no_http: Site) -> None:
        """publishのvisibility再試行回数は保存前に整数として検証する"""
        invalid_attempts: tuple[Any, ...] = ("2", 1.5)
        for invalid_attempt in invalid_attempts:
            mock_site_no_http.client.login_check = MagicMock()
            mock_site_no_http.page.get = MagicMock()

            with (
                patch.object(Page, "create_or_edit") as create_or_edit,
                pytest.raises(ValueError, match="post_save_visibility_attempts must be an integer"),
            ):
                mock_site_no_http.page.publish("new-page", post_save_visibility_attempts=invalid_attempt)

            mock_site_no_http.client.login_check.assert_not_called()
            mock_site_no_http.page.get.assert_not_called()
            create_or_edit.assert_not_called()

    def test_publish_post_save_visibility_interval_must_be_number_before_save(self, mock_site_no_http: Site) -> None:
        """publishのvisibility待機間隔は保存前に数値として検証する"""
        invalid_intervals: tuple[Any, ...] = ("0", None)
        for invalid_interval in invalid_intervals:
            mock_site_no_http.client.login_check = MagicMock()
            mock_site_no_http.page.get = MagicMock()

            with (
                patch.object(Page, "create_or_edit") as create_or_edit,
                pytest.raises(ValueError, match="post_save_visibility_interval must be a number"),
            ):
                mock_site_no_http.page.publish("new-page", post_save_visibility_interval=invalid_interval)

            mock_site_no_http.client.login_check.assert_not_called()
            mock_site_no_http.page.get.assert_not_called()
            create_or_edit.assert_not_called()

    @pytest.mark.parametrize("invalid_interval", [float("nan"), float("inf")])
    def test_publish_post_save_visibility_interval_must_be_finite_before_save(
        self, mock_site_no_http: Site, invalid_interval: float
    ) -> None:
        """publishのvisibility待機間隔は保存前に有限値として検証する"""
        mock_site_no_http.client.login_check = MagicMock()
        mock_site_no_http.page.get = MagicMock()

        with (
            patch.object(Page, "create_or_edit") as create_or_edit,
            pytest.raises(ValueError, match="post_save_visibility_interval must be non-negative"),
        ):
            mock_site_no_http.page.publish("new-page", post_save_visibility_interval=invalid_interval)

        mock_site_no_http.client.login_check.assert_not_called()
        mock_site_no_http.page.get.assert_not_called()
        create_or_edit.assert_not_called()

    @pytest.mark.parametrize(
        ("kwargs", "message"),
        [
            ({"post_save_visibility_attempts": 0}, "post_save_visibility_attempts must be at least 1"),
            ({"post_save_visibility_attempts": True}, "post_save_visibility_attempts must be an integer"),
            ({"post_save_visibility_attempts": False}, "post_save_visibility_attempts must be an integer"),
            ({"post_save_visibility_interval": True}, "post_save_visibility_interval must be a number"),
            ({"post_save_visibility_interval": False}, "post_save_visibility_interval must be a number"),
        ],
    )
    def test_publish_rejects_boolean_visibility_controls_before_save(
        self, mock_site_no_http: Site, kwargs: dict[str, Any], message: str
    ) -> None:
        """publishのvisibility制御はboolを数値として受け入れない"""
        mock_site_no_http.client.login_check = MagicMock()
        mock_site_no_http.page.get = MagicMock()

        with (
            patch.object(Page, "create_or_edit") as create_or_edit,
            pytest.raises(ValueError, match=message),
        ):
            mock_site_no_http.page.publish("new-page", **kwargs)

        mock_site_no_http.client.login_check.assert_not_called()
        mock_site_no_http.page.get.assert_not_called()
        create_or_edit.assert_not_called()

    def test_publish_retries_post_save_visibility_before_returning_page_id(self, mock_site_no_http: Site) -> None:
        """保存直後のページID取得が一時的に失敗したら指定回数だけ再試行する"""
        mock_site_no_http.client.login_check = MagicMock()
        mock_site_no_http.page.get = MagicMock(return_value=None)

        created_page = self._publishable_page(mock_site_no_http, "new-page", 24680, wiki_text="New source")
        created_page._id = None
        id_attempts = 0

        def acquire_ids(_site: Site, pages: list[Page]) -> list[Page]:
            nonlocal id_attempts
            id_attempts += 1
            if id_attempts == 1:
                raise UnexpectedException("Cannot find page id: new-page")
            pages[0].id = 24680
            return pages

        with (
            patch.object(Page, "create_or_edit", return_value=created_page),
            patch.object(PageCollection, "_acquire_page_ids", side_effect=acquire_ids),
        ):
            result = mock_site_no_http.page.publish(
                "new-page",
                title="New Title",
                source="New source",
                post_save_visibility_attempts=3,
                post_save_visibility_interval=0,
            )

        assert id_attempts == 2
        assert result.page is created_page
        assert result.page_id == 24680

    def test_resolve_post_save_page_id_rejects_zero_attempts(self, mock_site_no_http: Site) -> None:
        page = self._publishable_page(mock_site_no_http, "new-page", 24680)

        with pytest.raises(ValueError, match="attempts must be at least 1"):
            mock_site_no_http.page._resolve_post_save_page_id(page, attempts=0, interval=0)

    def test_publish_sleeps_between_post_save_visibility_attempts(self, mock_site_no_http: Site) -> None:
        mock_site_no_http.client.login_check = MagicMock()
        mock_site_no_http.page.get = MagicMock(return_value=None)
        created_page = self._publishable_page(mock_site_no_http, "new-page", 24680, wiki_text="New source")
        created_page._id = None
        id_attempts = 0

        def acquire_ids(_site: Site, pages: list[Page]) -> list[Page]:
            nonlocal id_attempts
            id_attempts += 1
            if id_attempts == 1:
                raise NotFoundException("not visible yet")
            pages[0].id = 24680
            return pages

        with (
            patch.object(Page, "create_or_edit", return_value=created_page),
            patch.object(PageCollection, "_acquire_page_ids", side_effect=acquire_ids),
            patch("wikidot.module.site.time.sleep") as sleep,
        ):
            result = mock_site_no_http.page.publish(
                "new-page",
                title="New Title",
                source="New source",
                post_save_visibility_attempts=2,
                post_save_visibility_interval=0.25,
            )

        assert result.page_id == 24680
        sleep.assert_called_once_with(0.25)

    def test_publish_reports_context_when_post_save_visibility_404_exhausts(
        self,
        mock_site_no_http: Site,
    ) -> None:
        """保存後の直接pageId取得が404のまま尽きたらサイト・ページ文脈付きで失敗する"""
        mock_site_no_http.client.login_check = MagicMock()
        mock_site_no_http.page.get = MagicMock(return_value=None)

        class NeverVisiblePage:
            def __init__(self) -> None:
                self.site = mock_site_no_http
                self.fullname = "new-page"
                self.id_attempts = 0
                self.set_metadata = MagicMock()
                self.refresh_source = MagicMock()

            @property
            def id(self) -> int:
                self.id_attempts += 1
                request = httpx.Request("GET", "https://test-site.wikidot.com/new-page")
                response = httpx.Response(404, request=request)
                raise httpx.HTTPStatusError("not found", request=request, response=response)

        created_page = NeverVisiblePage()

        with (
            patch.object(Page, "create_or_edit", return_value=created_page),
            pytest.raises(
                NotFoundException,
                match="Cannot resolve published page id for site: test-site, page: new-page after 2 attempts",
            ),
        ):
            mock_site_no_http.page.publish(
                "new-page",
                title="New Title",
                source="New source",
                post_save_visibility_attempts=2,
                post_save_visibility_interval=0,
            )

        assert created_page.id_attempts == 2
        created_page.set_metadata.assert_not_called()
        created_page.refresh_source.assert_not_called()

    def test_publish_reraises_not_found_when_post_save_visibility_attempts_exhaust(
        self,
        mock_site_no_http: Site,
    ) -> None:
        mock_site_no_http.client.login_check = MagicMock()
        mock_site_no_http.page.get = MagicMock(return_value=None)

        class NeverResolvedPage:
            def __init__(self) -> None:
                self.site = mock_site_no_http
                self.fullname = "new-page"
                self.id_attempts = 0
                self.set_metadata = MagicMock()
                self.refresh_source = MagicMock()

            @property
            def id(self) -> int:
                self.id_attempts += 1
                raise NotFoundException("not visible yet")

        created_page = NeverResolvedPage()

        with (
            patch.object(Page, "create_or_edit", return_value=created_page),
            pytest.raises(NotFoundException, match="not visible yet"),
        ):
            mock_site_no_http.page.publish(
                "new-page",
                source="New source",
                post_save_visibility_attempts=2,
                post_save_visibility_interval=0,
            )

        assert created_page.id_attempts == 2

    def test_publish_surfaces_non_404_post_save_visibility_http_errors(self, mock_site_no_http: Site) -> None:
        """保存後のpageId取得で404以外のHTTP失敗はvisibility lagとして隠さない"""
        mock_site_no_http.client.login_check = MagicMock()
        mock_site_no_http.page.get = MagicMock(return_value=None)

        class ServerErrorPage:
            def __init__(self) -> None:
                self.id_attempts = 0
                self.set_metadata = MagicMock()
                self.refresh_source = MagicMock()

            @property
            def id(self) -> int:
                self.id_attempts += 1
                request = httpx.Request("GET", "https://test-site.wikidot.com/new-page")
                response = httpx.Response(500, request=request)
                raise httpx.HTTPStatusError("server error", request=request, response=response)

        created_page = ServerErrorPage()

        with (
            patch.object(Page, "create_or_edit", return_value=created_page),
            pytest.raises(httpx.HTTPStatusError, match="server error"),
        ):
            mock_site_no_http.page.publish(
                "new-page",
                title="New Title",
                source="New source",
                post_save_visibility_attempts=2,
                post_save_visibility_interval=0,
            )

        assert created_page.id_attempts == 1
        created_page.set_metadata.assert_not_called()
        created_page.refresh_source.assert_not_called()


class TestSiteFromUnixName:
    """Site.from_unix_name のテスト"""

    def test_from_unix_name_ssl_site(self, httpx_mock: HTTPXMock) -> None:
        """SSL対応サイトはHTTPSを優先して正しく取得できる"""
        client = create_mock_client()
        html = """
        <html>
        <head><title>Test Site Title</title></head>
        <body>
        <script>
            WIKIREQUEST.info.siteId = 123456;
            WIKIREQUEST.info.siteUnixName = "test-site";
            WIKIREQUEST.info.domain = "test-site.wikidot.com";
        </script>
        </body>
        </html>
        """
        httpx_mock.add_response(
            url="https://test-site.wikidot.com",
            text=html,
        )

        site = Site.from_unix_name(client, "test-site")

        assert site.id == 123456
        assert site.title == "Test Site Title"
        assert site.unix_name == "test-site"
        assert site.domain == "test-site.wikidot.com"
        assert site.ssl_supported is True
        assert [str(request.url) for request in httpx_mock.get_requests()] == ["https://test-site.wikidot.com"]

    def test_from_unix_name_non_ssl_site(self, httpx_mock: HTTPXMock) -> None:
        """SSL非対応サイトを正しく取得できる"""
        client = create_mock_client()
        html = """
        <html>
        <head><title>Old Site</title></head>
        <body>
        <script>
            WIKIREQUEST.info.siteId = 999;
            WIKIREQUEST.info.siteUnixName = "old-site";
            WIKIREQUEST.info.domain = "old-site.wikidot.com";
        </script>
        </body>
        </html>
        """
        httpx_mock.add_response(
            url="https://old-site.wikidot.com",
            status_code=301,
            headers={"Location": "http://old-site.wikidot.com"},
        )
        httpx_mock.add_response(
            url="http://old-site.wikidot.com",
            text=html,
        )

        site = Site.from_unix_name(client, "old-site")

        assert site.id == 999
        assert site.ssl_supported is False

    def test_from_unix_name_falls_back_to_http_when_https_fails(self, httpx_mock: HTTPXMock) -> None:
        """HTTPS接続が失敗した場合のみHTTPへフォールバックして取得する"""
        client = create_mock_client()
        client.amc_client.config = AjaxModuleConnectorConfig(attempt_limit=1, retry_interval=0)
        html = """
        <html>
        <head><title>Legacy HTTP Site</title></head>
        <body>
        <script>
            WIKIREQUEST.info.siteId = 999;
            WIKIREQUEST.info.siteUnixName = "legacy-http";
            WIKIREQUEST.info.domain = "legacy-http.wikidot.com";
        </script>
        </body>
        </html>
        """
        httpx_mock.add_exception(
            httpx.ConnectError("TLS handshake failed"),
            url="https://legacy-http.wikidot.com",
        )
        httpx_mock.add_response(
            url="http://legacy-http.wikidot.com",
            text=html,
        )

        site = Site.from_unix_name(client, "legacy-http")

        assert site.id == 999
        assert site.unix_name == "legacy-http"
        assert site.ssl_supported is False
        assert [str(request.url) for request in httpx_mock.get_requests()] == [
            "https://legacy-http.wikidot.com",
            "http://legacy-http.wikidot.com",
        ]

    def test_from_unix_name_rejects_http_discovery_unix_name_mismatch(self, httpx_mock: HTTPXMock) -> None:
        """HTTP discovery metadata cannot redirect the authenticated target site name."""
        client = create_mock_client()
        client.amc_client.config = AjaxModuleConnectorConfig(attempt_limit=1, retry_interval=0)
        html = """
        <html>
        <head><title>Spoofed Site</title></head>
        <body>
        <script>
            WIKIREQUEST.info.siteId = 999;
            WIKIREQUEST.info.siteUnixName = "legacy-site";
            WIKIREQUEST.info.domain = "legacy-site.wikidot.com";
        </script>
        </body>
        </html>
        """
        httpx_mock.add_exception(
            httpx.ConnectError("TLS unavailable"),
            url="https://victim-site.wikidot.com",
        )
        httpx_mock.add_response(url="http://victim-site.wikidot.com", text=html)

        with pytest.raises(WikidotTransportSecurityException, match="unauthenticated HTTP discovery"):
            Site.from_unix_name(client, "victim-site")

    def test_from_unix_name_allows_https_discovery_unix_name_mismatch(self, httpx_mock: HTTPXMock) -> None:
        """HTTPS discovery may still return Wikidot's canonical site UNIX name."""
        client = create_mock_client()
        html = """
        <html>
        <head><title>Canonical Site</title></head>
        <body>
        <script>
            WIKIREQUEST.info.siteId = 123456;
            WIKIREQUEST.info.siteUnixName = "canonical-site";
            WIKIREQUEST.info.domain = "canonical-site.wikidot.com";
        </script>
        </body>
        </html>
        """
        httpx_mock.add_response(
            url="https://alias-site.wikidot.com",
            status_code=301,
            headers={"Location": "https://canonical-site.wikidot.com"},
        )
        httpx_mock.add_response(url="https://canonical-site.wikidot.com", text=html)

        site = Site.from_unix_name(client, "alias-site")

        assert site.unix_name == "canonical-site"
        assert site.ssl_supported is True

    def test_from_unix_name_private_non_ssl_site(self, httpx_mock: HTTPXMock) -> None:
        """Privateサイトのjoinページが404でも埋め込みサイト識別情報から取得できる"""
        client = create_mock_client()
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
            status_code=301,
            headers={"Location": "http://private-site.wikidot.com"},
        )
        httpx_mock.add_response(
            url="http://private-site.wikidot.com",
            status_code=404,
            text=html,
        )

        site = Site.from_unix_name(client, "private-site")

        assert site.id == 5301522
        assert site.title == "Private Site"
        assert site.unix_name == "private-site"
        assert site.domain == "private-site.wikidot.com"
        assert site.ssl_supported is False

    def test_from_unix_name_private_ssl_site(self, httpx_mock: HTTPXMock) -> None:
        """HTTPS Privateサイトのjoinページが404でも埋め込みサイト識別情報から取得できる"""
        client = create_mock_client()
        html = """
        <html>
        <head><title>Private SSL Site</title></head>
        <body>
        <script>
            WIKIREQUEST.info.siteId = 5301522;
            WIKIREQUEST.info.siteUnixName = "private-ssl-site";
            WIKIREQUEST.info.domain = "private-ssl-site.wikidot.com";
            WIKIREQUEST.info.requestPageName = "system:join";
        </script>
        </body>
        </html>
        """
        httpx_mock.add_response(
            url="https://private-ssl-site.wikidot.com",
            status_code=404,
            text=html,
        )

        site = Site.from_unix_name(client, "private-ssl-site")

        assert site.id == 5301522
        assert site.title == "Private SSL Site"
        assert site.unix_name == "private-ssl-site"
        assert site.domain == "private-ssl-site.wikidot.com"
        assert site.ssl_supported is True

    def test_from_unix_name_404_with_different_site_identity_is_not_found(self, httpx_mock: HTTPXMock) -> None:
        """別サイトの識別情報を含む404はNotFoundException"""
        client = create_mock_client()
        html = """
        <html>
        <head><title>Different Site</title></head>
        <body>
        <script>
            WIKIREQUEST.info.siteId = 123456;
            WIKIREQUEST.info.siteUnixName = "different-site";
            WIKIREQUEST.info.domain = "different-site.wikidot.com";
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
            Site.from_unix_name(client, "requested-site")

    def test_from_unix_name_uses_explicit_local_base_url(self, httpx_mock: HTTPXMock) -> None:
        """明示されたローカルベースURLからサイトメタデータを取得する"""
        client = create_mock_client()
        client.amc_client.config = AjaxModuleConnectorConfig(local_base_url="http://127.0.0.1:4173/")
        html = """
        <html>
        <head><title>Local Wikijump</title></head>
        <body>
        <script>
            WIKIREQUEST.info.siteId = 4173;
            WIKIREQUEST.info.siteUnixName = "local-site";
            WIKIREQUEST.info.domain = "127.0.0.1:4173";
        </script>
        </body>
        </html>
        """
        httpx_mock.add_response(url="http://127.0.0.1:4173/", text=html)

        site = Site.from_unix_name(client, "local-site")

        assert site.id == 4173
        assert site.title == "Local Wikijump"
        assert site.unix_name == "local-site"
        assert site.domain == "127.0.0.1:4173"
        assert site.ssl_supported is False
        assert site.url == "http://127.0.0.1:4173"
        assert [str(request.url) for request in httpx_mock.get_requests()] == ["http://127.0.0.1:4173/"]

    def test_from_unix_name_not_found(self, httpx_mock: HTTPXMock) -> None:
        """存在しないサイトはNotFoundException"""
        client = create_mock_client()
        httpx_mock.add_response(
            url="https://nonexistent.wikidot.com",
            status_code=404,
        )

        with pytest.raises(NotFoundException):
            Site.from_unix_name(client, "nonexistent")

    def test_from_unix_name_invalid_name_rejected_before_request(self, httpx_mock: HTTPXMock) -> None:
        """ホストを逸脱し得るunix_nameはリクエスト前に拒否する"""
        client = create_mock_client()

        with pytest.raises(ValueError, match="Invalid Wikidot site UNIX name"):
            Site.from_unix_name(client, "127.0.0.1:8000#")

        assert httpx_mock.get_requests() == []

    def test_from_unix_name_non_string_name_rejected_before_request(self, httpx_mock: HTTPXMock) -> None:
        """文字列以外のunix_nameはリクエスト前に拒否する"""
        client = create_mock_client()
        bad_unix_name: Any = {"site": "test-site"}

        with pytest.raises(ValueError, match="site_name must be a string"):
            Site.from_unix_name(client, bad_unix_name)

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize("client", [None, True, "test-client", {"site": "test-site"}, object()])
    def test_from_unix_name_rejects_malformed_client_before_config(self, httpx_mock: HTTPXMock, client: object) -> None:
        """直接サイト取得はClient以外の親を設定参照前に拒否する"""
        bad_client: Any = client

        with pytest.raises(ValueError, match="client must be a Client"):
            Site.from_unix_name(bad_client, "test-site")

        assert httpx_mock.get_requests() == []

    @pytest.mark.parametrize("config", [None, object(), {}, "config", True])
    def test_from_unix_name_rejects_invalid_config_object_before_request(
        self, httpx_mock: HTTPXMock, config: Any
    ) -> None:
        """サイト取得リクエスト前に不正な設定オブジェクトを拒否する"""
        client = create_mock_client()
        client.amc_client.config = config

        with pytest.raises(ValueError, match="config must be AjaxModuleConnectorConfig"):
            Site.from_unix_name(client, "test-site")

        assert httpx_mock.get_requests() == []

    def test_from_unix_name_missing_site_id(self, httpx_mock: HTTPXMock) -> None:
        """siteIdがない場合はUnexpectedException"""
        client = create_mock_client()
        html = """
        <html>
        <head><title>Bad Site</title></head>
        <body>
        <script>
            WIKIREQUEST.info.siteUnixName = "bad-site";
            WIKIREQUEST.info.domain = "bad-site.wikidot.com";
        </script>
        </body>
        </html>
        """
        httpx_mock.add_response(
            url="https://bad-site.wikidot.com",
            text=html,
        )

        with pytest.raises(UnexpectedException) as exc_info:
            Site.from_unix_name(client, "bad-site")

        assert "site id" in str(exc_info.value).lower()

    def test_from_unix_name_malformed_site_id_includes_raw_value_context(self, httpx_mock: HTTPXMock) -> None:
        """siteIdが非数値の場合は値を含むNoElementException"""
        client = create_mock_client()
        html = """
        <html>
        <head><title>Bad Site</title></head>
        <body>
        <script>
            WIKIREQUEST.info.siteId = latest;
            WIKIREQUEST.info.siteUnixName = "bad-site";
            WIKIREQUEST.info.domain = "bad-site.wikidot.com";
        </script>
        </body>
        </html>
        """
        httpx_mock.add_response(
            url="https://bad-site.wikidot.com",
            text=html,
        )

        with pytest.raises(
            NoElementException,
            match=r"Site ID is malformed for site: bad-site\.wikidot\.com \(field=site_id, value=latest\)",
        ):
            Site.from_unix_name(client, "bad-site")

    def test_from_unix_name_oversized_site_id_raises_no_element_exception(self, httpx_mock: HTTPXMock) -> None:
        """過大なsiteIdはraw ValueErrorではなくNoElementExceptionに変換する"""
        client = create_mock_client()
        site_id_text = "9" * 5000
        html = f"""
        <html>
        <head><title>Bad Site</title></head>
        <body>
        <script>
            WIKIREQUEST.info.siteId = {site_id_text};
            WIKIREQUEST.info.siteUnixName = "bad-site";
            WIKIREQUEST.info.domain = "bad-site.wikidot.com";
        </script>
        </body>
        </html>
        """
        httpx_mock.add_response(
            url="https://bad-site.wikidot.com",
            text=html,
        )

        with pytest.raises(NoElementException) as exc_info:
            Site.from_unix_name(client, "bad-site")

        assert "Site ID is malformed for site: bad-site.wikidot.com" in str(exc_info.value)
        assert "(field=site_id," in str(exc_info.value)

    @pytest.mark.parametrize("site_id_text", ["-1", "+123"])
    def test_from_unix_name_signed_site_id_includes_raw_value_context(
        self, httpx_mock: HTTPXMock, site_id_text: str
    ) -> None:
        """siteIdが符号付きの場合は値を含むNoElementException"""
        client = create_mock_client()
        html = f"""
        <html>
        <head><title>Bad Site</title></head>
        <body>
        <script>
            WIKIREQUEST.info.siteId = {site_id_text};
            WIKIREQUEST.info.siteUnixName = "bad-site";
            WIKIREQUEST.info.domain = "bad-site.wikidot.com";
        </script>
        </body>
        </html>
        """
        httpx_mock.add_response(
            url="https://bad-site.wikidot.com",
            text=html,
        )

        with pytest.raises(NoElementException) as exc_info:
            Site.from_unix_name(client, "bad-site")

        assert str(exc_info.value) == (
            f"Site ID is malformed for site: bad-site.wikidot.com (field=site_id, value={site_id_text})"
        )

    def test_from_unix_name_missing_title(self, httpx_mock: HTTPXMock) -> None:
        """titleがない場合はUnexpectedException"""
        client = create_mock_client()
        html = """
        <html>
        <head></head>
        <body>
        <script>
            WIKIREQUEST.info.siteId = 123;
            WIKIREQUEST.info.siteUnixName = "no-title";
            WIKIREQUEST.info.domain = "no-title.wikidot.com";
        </script>
        </body>
        </html>
        """
        httpx_mock.add_response(
            url="https://no-title.wikidot.com",
            text=html,
        )

        with pytest.raises(UnexpectedException) as exc_info:
            Site.from_unix_name(client, "no-title")

        assert "title" in str(exc_info.value).lower()

    def test_from_unix_name_missing_unix_name(self, httpx_mock: HTTPXMock) -> None:
        """siteUnixNameがない場合はUnexpectedException"""
        client = create_mock_client()
        html = """
        <html>
        <head><title>Site</title></head>
        <body>
        <script>
            WIKIREQUEST.info.siteId = 123;
            WIKIREQUEST.info.domain = "site.wikidot.com";
        </script>
        </body>
        </html>
        """
        httpx_mock.add_response(
            url="https://site.wikidot.com",
            text=html,
        )

        with pytest.raises(UnexpectedException) as exc_info:
            Site.from_unix_name(client, "site")

        assert "unix_name" in str(exc_info.value).lower()

    def test_from_unix_name_blank_parsed_unix_name(self, httpx_mock: HTTPXMock) -> None:
        """siteUnixNameがblankの場合はSiteを返さない"""
        client = create_mock_client()
        html = """
        <html>
        <head><title>Site</title></head>
        <body>
        <script>
            WIKIREQUEST.info.siteId = 123;
            WIKIREQUEST.info.siteUnixName = "";
            WIKIREQUEST.info.domain = "site.wikidot.com";
        </script>
        </body>
        </html>
        """
        httpx_mock.add_response(
            url="https://site.wikidot.com",
            text=html,
        )

        with pytest.raises(ValueError, match="unix_name must not be empty"):
            Site.from_unix_name(client, "site")

    def test_from_unix_name_missing_domain(self, httpx_mock: HTTPXMock) -> None:
        """domainがない場合はUnexpectedException"""
        client = create_mock_client()
        html = """
        <html>
        <head><title>Site</title></head>
        <body>
        <script>
            WIKIREQUEST.info.siteId = 123;
            WIKIREQUEST.info.siteUnixName = "site";
        </script>
        </body>
        </html>
        """
        httpx_mock.add_response(
            url="https://site.wikidot.com",
            text=html,
        )

        with pytest.raises(UnexpectedException) as exc_info:
            Site.from_unix_name(client, "site")

        assert "domain" in str(exc_info.value).lower()

    def test_from_unix_name_blank_parsed_domain(self, httpx_mock: HTTPXMock) -> None:
        """domainがblankの場合はSiteを返さない"""
        client = create_mock_client()
        html = """
        <html>
        <head><title>Site</title></head>
        <body>
        <script>
            WIKIREQUEST.info.siteId = 123;
            WIKIREQUEST.info.siteUnixName = "site";
            WIKIREQUEST.info.domain = "";
        </script>
        </body>
        </html>
        """
        httpx_mock.add_response(
            url="https://site.wikidot.com",
            text=html,
        )

        with pytest.raises(ValueError, match="domain must not be empty"):
            Site.from_unix_name(client, "site")


class TestSiteAmcRequest:
    """Site.amc_request のテスト"""

    def test_amc_request_delegates_to_client(self, mock_client_no_http: MagicMock) -> None:
        """amc_requestはクライアントのAMCクライアントに委譲する"""
        site = Site(
            client=mock_client_no_http,
            id=1,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        mock_client_no_http.amc_client.request = MagicMock(return_value=(MagicMock(),))

        site.amc_request([{"moduleName": "Test"}])

        mock_client_no_http.amc_client.request.assert_called_once()
        call_args = mock_client_no_http.amc_client.request.call_args
        assert call_args[0][0] == [{"moduleName": "Test"}]
        assert call_args[0][2] == "test"  # site_name
        assert call_args[0][3] is True  # ssl_supported

    @pytest.mark.parametrize("return_exceptions", [False, True])
    def test_amc_request_empty_bodies_returns_empty_without_client_request(self, return_exceptions: bool) -> None:
        """空AMC batchはclient requestに触れず空tupleを返す"""

        class ClientWithoutAmc(Client):
            @property
            def amc_client(self):
                raise AssertionError("empty AMC batches should not read amc_client")

        client_without_amc: Any = object.__new__(ClientWithoutAmc)
        site = Site(
            client=client_without_amc,
            id=1,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        if return_exceptions:
            result = site.amc_request([], return_exceptions=True)
        else:
            result = site.amc_request([])

        assert result == ()

    @pytest.mark.parametrize("return_exceptions", [None, "false", 0, 1])
    def test_amc_request_rejects_non_bool_return_exceptions_before_empty_batch(self, return_exceptions: Any) -> None:
        """return_exceptionsは空batchの短絡前に真偽値として検証する"""

        class ClientWithoutAmc(Client):
            @property
            def amc_client(self):
                raise AssertionError("malformed return_exceptions should not read amc_client")

        client_without_amc: Any = object.__new__(ClientWithoutAmc)
        site = Site(
            client=client_without_amc,
            id=1,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        with pytest.raises(ValueError, match="return_exceptions must be a boolean"):
            site.amc_request([], return_exceptions=return_exceptions)

    @pytest.mark.parametrize("bodies", [None, {}, (), "abc"])
    def test_amc_request_rejects_non_list_bodies_before_client_request(self, bodies: Any) -> None:
        """Site.amc_requestのbodiesはlistだけ受け付ける"""

        class ClientWithoutAmc(Client):
            @property
            def amc_client(self):
                raise AssertionError("malformed bodies should not read amc_client")

        client_without_amc: Any = object.__new__(ClientWithoutAmc)
        site = Site(
            client=client_without_amc,
            id=1,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        with pytest.raises(ValueError, match="bodies must be a list of dictionaries"):
            site.amc_request(bodies)

    @pytest.mark.parametrize(
        ("bodies", "message"), [([123], "bodies\\[0\\]"), ([{"moduleName": "Test"}, 123], "bodies\\[1\\]")]
    )
    def test_amc_request_rejects_non_dict_body_entries_before_client_request(self, bodies: Any, message: str) -> None:
        """Site.amc_requestのbody要素はdictだけ受け付ける"""

        class ClientWithoutAmc(Client):
            @property
            def amc_client(self):
                raise AssertionError("malformed body entries should not read amc_client")

        client_without_amc: Any = object.__new__(ClientWithoutAmc)
        site = Site(
            client=client_without_amc,
            id=1,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        with pytest.raises(ValueError, match=message):
            site.amc_request(bodies)

    @pytest.mark.parametrize(
        ("field_name", "bad_value", "message"),
        [
            ("client", object(), "client must be a Client"),
            ("unix_name", True, "unix_name must be a string"),
            ("unix_name", " ", "unix_name must not be empty"),
            ("ssl_supported", "true", "ssl_supported must be a boolean"),
        ],
    )
    def test_amc_request_rejects_mutated_request_state_before_client_request(
        self,
        field_name: str,
        bad_value: object,
        message: str,
    ) -> None:
        """AMC requestは変更されたSite request stateを委譲前に拒否する"""
        mock_client = create_mock_client()
        mock_client.amc_client.request.return_value = (MagicMock(),)
        site = Site(
            client=mock_client,
            id=1,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        setattr(site, field_name, cast(Any, bad_value))

        with pytest.raises(ValueError, match=message):
            site.amc_request([{"moduleName": "Test"}])

        mock_client.amc_client.request.assert_not_called()

    @pytest.mark.parametrize(
        ("field_name", "bad_value", "message"),
        [
            ("client", object(), "client must be a Client"),
            ("unix_name", True, "unix_name must be a string"),
            ("unix_name", " ", "unix_name must not be empty"),
            ("ssl_supported", "true", "ssl_supported must be a boolean"),
        ],
    )
    def test_amc_request_with_retry_rejects_mutated_request_state_before_client_request(
        self,
        field_name: str,
        bad_value: object,
        message: str,
    ) -> None:
        """AMC retry helperも変更されたSite request stateをrequest前に拒否する"""
        mock_client = create_mock_client()
        mock_client.amc_client.request.return_value = (MagicMock(),)
        site = Site(
            client=mock_client,
            id=1,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        setattr(site, field_name, cast(Any, bad_value))

        with pytest.raises(ValueError, match=message):
            site.amc_request_with_retry([{"moduleName": "Test"}])

        mock_client.amc_client.request.assert_not_called()

    def test_amc_request_with_retry_empty_bodies_returns_empty_without_config(self) -> None:
        """空AMC retry batchはclient configに触れず空tupleを返す"""

        class ClientWithoutAmc(Client):
            @property
            def amc_client(self):
                raise AssertionError("empty retry batches should not read amc_client")

        client_without_amc: Any = object.__new__(ClientWithoutAmc)
        site = Site(
            client=client_without_amc,
            id=1,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        assert site.amc_request_with_retry([]) == ()

    @pytest.mark.parametrize("bodies", [None, {}, (), "abc"])
    def test_amc_request_with_retry_rejects_non_list_bodies_before_config(self, bodies: Any) -> None:
        """Site.amc_request_with_retryのbodiesはlistだけ受け付ける"""

        class ClientWithoutAmc(Client):
            @property
            def amc_client(self):
                raise AssertionError("malformed bodies should not read amc_client")

        client_without_amc: Any = object.__new__(ClientWithoutAmc)
        site = Site(
            client=client_without_amc,
            id=1,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        with pytest.raises(ValueError, match="bodies must be a list of dictionaries"):
            site.amc_request_with_retry(bodies)

    @pytest.mark.parametrize(
        ("bodies", "message"), [([123], "bodies\\[0\\]"), ([{"moduleName": "Test"}, 123], "bodies\\[1\\]")]
    )
    def test_amc_request_with_retry_rejects_non_dict_body_entries_before_config(
        self, bodies: Any, message: str
    ) -> None:
        """Site.amc_request_with_retryのbody要素はdictだけ受け付ける"""

        class ClientWithoutAmc(Client):
            @property
            def amc_client(self):
                raise AssertionError("malformed body entries should not read amc_client")

        client_without_amc: Any = object.__new__(ClientWithoutAmc)
        site = Site(
            client=client_without_amc,
            id=1,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        with pytest.raises(ValueError, match=message):
            site.amc_request_with_retry(bodies)

    def test_amc_request_with_retry_empty_bodies_still_validates_explicit_batch_size(
        self,
        mock_site_no_http: Site,
    ) -> None:
        """空AMC retry batchでも明示的な不正batch_sizeは拒否する"""
        with pytest.raises(ValueError, match="batch_size must be positive"):
            mock_site_no_http.amc_request_with_retry([], batch_size=0)

    @pytest.mark.parametrize("return_exceptions", [None, 0, 1, "true"])
    def test_amc_request_with_retry_rejects_non_boolean_return_exceptions(
        self, mock_site_no_http: Site, return_exceptions: Any
    ) -> None:
        """例外返却modeはboolだけを受け付ける"""
        with pytest.raises(ValueError, match="return_exceptions must be a boolean"):
            mock_site_no_http.amc_request_with_retry([], return_exceptions=return_exceptions)

    @pytest.mark.parametrize("config", [None, object(), {}, "config", True])
    def test_amc_request_with_retry_rejects_invalid_config_object_before_request(
        self,
        config: Any,
    ) -> None:
        """AMC retry helperは置換されたconfig objectをrequest前に拒否する"""
        mock_client = create_mock_client()
        mock_client.amc_client.config = config
        site = Site(
            client=mock_client,
            id=1,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        with pytest.raises(ValueError, match="config must be AjaxModuleConnectorConfig"):
            site.amc_request_with_retry([{"moduleName": "Test"}])

        mock_client.amc_client.request.assert_not_called()

    @pytest.mark.parametrize("batch_size", [None, True, False, "2", 0, -1, 1.5])
    def test_amc_request_with_retry_rejects_invalid_config_batch_size_before_request(
        self,
        batch_size: Any,
    ) -> None:
        """config由来のbatch_size異常はAMC request前に安定したValueErrorで拒否する"""
        mock_client = create_mock_client()
        mock_client.amc_client.config.retry_batch_size = batch_size
        site = Site(
            client=mock_client,
            id=1,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        with pytest.raises(ValueError, match="batch_size must be positive"):
            site.amc_request_with_retry([{"moduleName": "Test"}])

        mock_client.amc_client.request.assert_not_called()

    @pytest.mark.parametrize("batch_size", [True, False, "2", 0, -1, 1.5])
    def test_amc_request_with_retry_rejects_invalid_explicit_batch_size_before_request(
        self,
        batch_size: Any,
    ) -> None:
        """明示batch_size異常はAMC request前に安定したValueErrorで拒否する"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=1,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        with pytest.raises(ValueError, match="batch_size must be positive"):
            site.amc_request_with_retry([{"moduleName": "Test"}], batch_size=batch_size)

        mock_client.amc_client.request.assert_not_called()

    @pytest.mark.parametrize("max_retries", [None, True, False, "1", -1, 1.5])
    def test_amc_request_with_retry_rejects_invalid_config_max_retries_before_request(
        self,
        max_retries: Any,
    ) -> None:
        """config由来のmax_retries異常はAMC request前に安定したValueErrorで拒否する"""
        mock_client = create_mock_client()
        mock_client.amc_client.config.retry_max_retries = max_retries
        site = Site(
            client=mock_client,
            id=1,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        with pytest.raises(ValueError, match="max_retries must be non-negative"):
            site.amc_request_with_retry([{"moduleName": "Test"}])

        mock_client.amc_client.request.assert_not_called()

    @pytest.mark.parametrize("max_retries", [True, False, "1", -1, 1.5])
    def test_amc_request_with_retry_rejects_invalid_explicit_max_retries_before_request(
        self,
        max_retries: Any,
    ) -> None:
        """明示max_retries異常はAMC request前に安定したValueErrorで拒否する"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=1,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        with pytest.raises(ValueError, match="max_retries must be non-negative"):
            site.amc_request_with_retry([{"moduleName": "Test"}], max_retries=max_retries)

        mock_client.amc_client.request.assert_not_called()

    def test_amc_request_with_retry_rejects_initial_response_count_mismatch(self) -> None:
        """初回AMC retry batchの応答数が要求数と異なる場合は位置対応前に拒否する"""
        mock_client = create_mock_client()
        mock_response = MagicMock()
        mock_client.amc_client.request.return_value = (mock_response,)
        site = Site(
            client=mock_client,
            id=1,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        with pytest.raises(
            UnexpectedException,
            match=(
                r"Site AMC retry response count mismatch "
                r"\(expected=2, actual=1, batch_start=0, attempt=0\)"
            ),
        ):
            site.amc_request_with_retry([{"moduleName": "First"}, {"moduleName": "Second"}], batch_size=2)

    def test_amc_request_with_retry_rejects_retry_response_count_mismatch(self) -> None:
        """再試行AMC batchの応答数が失敗要求数と異なる場合は位置対応前に拒否する"""
        mock_client = create_mock_client()
        mock_response = MagicMock()
        mock_client.amc_client.request.side_effect = [
            (RuntimeError("temporary-1"), RuntimeError("temporary-2")),
            (mock_response,),
        ]
        site = Site(
            client=mock_client,
            id=1,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        with pytest.raises(
            UnexpectedException,
            match=(
                r"Site AMC retry response count mismatch "
                r"\(expected=2, actual=1, batch_start=0, attempt=1\)"
            ),
        ):
            site.amc_request_with_retry(
                [{"moduleName": "First"}, {"moduleName": "Second"}], batch_size=2, max_retries=1
            )

    def test_amc_request_with_retry_raises_permanent_permission_errors_without_retry(self) -> None:
        """no_permissionなど恒久的なAMC例外はNoneに丸めず即時に返す"""
        mock_client = create_mock_client()
        permission_error = ForbiddenException("no permission")
        mock_client.amc_client.request.return_value = (permission_error,)
        site = Site(
            client=mock_client,
            id=1,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        with pytest.raises(ForbiddenException, match="no permission"):
            site.amc_request_with_retry([{"moduleName": "Protected"}], max_retries=3)

        mock_client.amc_client.request.assert_called_once()

    def test_amc_request_with_retry_can_return_permanent_errors_in_request_order(self) -> None:
        """呼出側が要求した場合は恒久的なAMC例外を同じ要求位置へ返す"""
        mock_client = create_mock_client()
        permission_error = ForbiddenException("no permission")
        live_response = MagicMock()
        mock_client.amc_client.request.return_value = (permission_error, live_response)
        site = Site(
            client=mock_client,
            id=1,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        result = site.amc_request_with_retry(
            [{"moduleName": "Protected"}, {"moduleName": "Public"}],
            return_exceptions=True,
        )

        assert result == (permission_error, live_response)
        mock_client.amc_client.request.assert_called_once()

    def test_amc_request_with_retry_raises_transport_security_errors_without_retry(self) -> None:
        """transport policy違反はNoneに丸めず再試行もしない"""
        mock_client = create_mock_client()
        transport_error = WikidotTransportSecurityException("redirect refused")
        mock_client.amc_client.request.return_value = (transport_error,)
        site = Site(
            client=mock_client,
            id=1,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        with pytest.raises(WikidotTransportSecurityException, match="redirect refused"):
            site.amc_request_with_retry([{"moduleName": "Protected"}], max_retries=3)

        mock_client.amc_client.request.assert_called_once()

    def test_amc_request_with_retry_retries_try_again_status_errors(self) -> None:
        """try_againステータスは一時エラーとして再試行する"""
        mock_client = create_mock_client()
        first_error = WikidotStatusCodeException("try again", "try_again")
        retry_response = MagicMock()
        mock_client.amc_client.request.side_effect = [(first_error,), (retry_response,)]
        site = Site(
            client=mock_client,
            id=1,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        result = site.amc_request_with_retry([{"moduleName": "Transient"}], max_retries=1)

        assert result == (retry_response,)
        assert mock_client.amc_client.request.call_count == 2

    def test_amc_request_with_retry_raises_permanent_error_returned_by_retry(self) -> None:
        """再試行で恒久エラーになった場合はNoneにせず即時に返す"""
        mock_client = create_mock_client()
        mock_client.amc_client.request.side_effect = [
            (RuntimeError("temporary"),),
            (ForbiddenException("no permission"),),
        ]
        site = Site(
            client=mock_client,
            id=1,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        with pytest.raises(ForbiddenException, match="no permission"):
            site.amc_request_with_retry([{"moduleName": "Protected"}], max_retries=1)

        assert mock_client.amc_client.request.call_count == 2

    def test_amc_request_with_retry_can_return_permanent_error_from_retry(self) -> None:
        """再試行中に恒久エラーへ変わっても要求位置を保って返す"""
        mock_client = create_mock_client()
        permission_error = ForbiddenException("no permission")
        mock_client.amc_client.request.side_effect = [
            (RuntimeError("temporary"),),
            (permission_error,),
        ]
        site = Site(
            client=mock_client,
            id=1,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        result = site.amc_request_with_retry(
            [{"moduleName": "Protected"}],
            max_retries=1,
            return_exceptions=True,
        )

        assert result == (permission_error,)
        assert mock_client.amc_client.request.call_count == 2

    def test_amc_request_with_retry_returns_none_for_entries_still_failed_after_retries(self) -> None:
        mock_client = create_mock_client()
        first_response = MagicMock()
        retried_response = MagicMock()
        mock_client.amc_client.request.side_effect = [
            (first_response, RuntimeError("temporary-1"), RuntimeError("temporary-2")),
            (retried_response, RuntimeError("still failing")),
        ]
        site = Site(
            client=mock_client,
            id=1,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        result = site.amc_request_with_retry(
            [{"moduleName": "First"}, {"moduleName": "Second"}, {"moduleName": "Third"}],
            batch_size=3,
            max_retries=1,
        )

        assert result == (first_response, retried_response, None)


class TestSiteInviteUser:
    """Site.invite_user のテスト"""

    def test_invite_user_rejects_non_string_text_before_login(self) -> None:
        """招待文が文字列でなければログイン確認前に拒否する"""
        mock_client = create_mock_client(is_logged_in=True)
        mock_client.login_check = MagicMock()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok"}
        mock_client.amc_client.request.return_value = (mock_response,)

        mock_user = User(client=mock_client, id=12345, name="test-user")
        invalid_text: Any = 3

        with pytest.raises(ValueError, match="text must be a string"):
            site.invite_user(mock_user, invalid_text)

        mock_client.login_check.assert_not_called()
        mock_client.amc_client.request.assert_not_called()

    def test_invite_user_rejects_non_user_before_login(self) -> None:
        """招待先がUserでなければログイン確認前に拒否する"""
        mock_client = create_mock_client(is_logged_in=True)
        mock_client.login_check = MagicMock()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok"}
        mock_client.amc_client.request.return_value = (mock_response,)

        bad_user: Any = {"id": 12345, "name": "test-user"}

        with pytest.raises(ValueError, match="user must be a User"):
            site.invite_user(bad_user, "Welcome message")

        mock_client.login_check.assert_not_called()
        mock_client.amc_client.request.assert_not_called()

    @pytest.mark.parametrize(
        ("user_kwargs", "message"),
        [
            ({"id": None, "name": "test-user"}, "user.id must be an integer"),
            ({"id": True, "name": "test-user"}, "user.id must be an integer"),
            ({"id": 12345, "name": None}, "user.name must be a string"),
        ],
    )
    def test_invite_user_rejects_malformed_user_before_login(self, user_kwargs: dict[str, Any], message: str) -> None:
        """招待先Userの必須フィールドが壊れていればログイン確認前に拒否する"""
        mock_client = create_mock_client(is_logged_in=True)
        mock_client.login_check = MagicMock()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok"}
        mock_client.amc_client.request.return_value = (mock_response,)

        bad_user = User(client=mock_client, id=12345, name="test-user")
        for field, value in user_kwargs.items():
            setattr(bad_user, field, value)

        with pytest.raises(ValueError, match=message):
            site.invite_user(bad_user, "Welcome message")

        mock_client.login_check.assert_not_called()
        mock_client.amc_client.request.assert_not_called()

    def test_invite_user_rejects_user_from_different_client_before_login(self) -> None:
        """招待先UserはSiteと同じClientに属する必要がある"""
        mock_client = create_mock_client(is_logged_in=True)
        mock_client.login_check = MagicMock()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok"}
        mock_client.amc_client.request.return_value = (mock_response,)

        other_client = create_mock_client(is_logged_in=True)
        other_user = User(client=other_client, id=12345, name="test-user")

        with pytest.raises(ValueError, match="user must belong to the site"):
            site.invite_user(other_user, "Welcome message")

        mock_client.login_check.assert_not_called()
        mock_client.amc_client.request.assert_not_called()

    def test_invite_user_rejects_mutated_site_client_before_login(self) -> None:
        """Site.clientがClientでなければ招待ログイン確認前に拒否する"""
        mock_client = create_mock_client(is_logged_in=True)
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        mock_user = User(client=mock_client, id=12345, name="test-user")
        malformed_client = MagicMock()
        malformed_client.login_check = MagicMock()
        malformed_client.amc_client = MagicMock()
        site.client = malformed_client
        mock_user.client = malformed_client

        with pytest.raises(ValueError, match="client must be a Client"):
            site.invite_user(mock_user, "Welcome message")

        malformed_client.login_check.assert_not_called()
        malformed_client.amc_client.request.assert_not_called()

    @pytest.mark.parametrize("user_id", [-1, -100])
    def test_invite_user_rejects_negative_user_id_before_login(self, user_id: int) -> None:
        """招待先Userの保持済みIDが負数の場合はログイン確認やAMCリクエスト前に拒否する"""
        mock_client = create_mock_client(is_logged_in=True)
        mock_client.login_check = MagicMock()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        bad_user = User(client=mock_client, id=12345, name="test-user")
        bad_user.id = user_id
        mock_client.amc_client.request = MagicMock()

        with pytest.raises(ValueError, match="user.id must be non-negative"):
            site.invite_user(bad_user, "Welcome message")

        mock_client.login_check.assert_not_called()
        mock_client.amc_client.request.assert_not_called()

    def test_invite_user_success(self, site_invite_member_success: dict[str, Any]) -> None:
        """ユーザー招待成功"""
        mock_client = create_mock_client(is_logged_in=True)
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        mock_response = MagicMock()
        mock_response.json.return_value = site_invite_member_success
        mock_client.amc_client.request.return_value = (mock_response,)

        mock_user = User(client=mock_client, id=12345, name="test-user")

        site.invite_user(mock_user, "Welcome message")

        mock_client.amc_client.request.assert_called_once()
        call_args = mock_client.amc_client.request.call_args[0][0][0]
        assert call_args["action"] == "ManageSiteMembershipAction"
        assert call_args["event"] == "inviteMember"
        assert call_args["user_id"] == 12345

    def test_invite_user_accepts_zero_user_id(self, site_invite_member_success: dict[str, Any]) -> None:
        """ゼロの招待先ユーザーIDは招待payloadにそのまま使える"""
        mock_client = create_mock_client(is_logged_in=True)
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        mock_response = MagicMock()
        mock_response.json.return_value = site_invite_member_success
        mock_client.amc_client.request.return_value = (mock_response,)

        mock_user = User(client=mock_client, id=0, name="zero-user")

        site.invite_user(mock_user, "Welcome message")

        call_args = mock_client.amc_client.request.call_args[0][0][0]
        assert call_args["user_id"] == 0

    def test_invite_user_missing_action_status_includes_site_user_event_and_field_context(self) -> None:
        """招待応答のstatus欠落は文脈付きNoElementException"""
        mock_client = create_mock_client(is_logged_in=True)
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        mock_response = MagicMock()
        mock_response.json.return_value = {}
        mock_client.amc_client.request.return_value = (mock_response,)

        mock_user = User(client=mock_client, id=12345, name="test-user")

        with pytest.raises(
            NoElementException,
            match=(
                r"Site invitation action response is malformed for site: test, user: test-user "
                r"\(id=12345, event=inviteMember, field=status\)"
            ),
        ):
            site.invite_user(mock_user, "Welcome message")

        assert mock_response.json.call_count == 1

    def test_invite_user_malformed_action_status_type_includes_site_user_event_and_type_context(self) -> None:
        """招待応答のstatus型不正は文脈付きNoElementException"""
        mock_client = create_mock_client(is_logged_in=True)
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        mock_response = MagicMock()
        mock_response.json.return_value = {"status": ["not-ok"]}
        mock_client.amc_client.request.return_value = (mock_response,)

        mock_user = User(client=mock_client, id=12345, name="test-user")

        with pytest.raises(
            NoElementException,
            match=(
                r"Site invitation action response is malformed for site: test, user: test-user "
                r"\(id=12345, event=inviteMember, field=status, expected=str, actual=list\)"
            ),
        ):
            site.invite_user(mock_user, "Welcome message")

        assert mock_response.json.call_count == 1

    def test_invite_user_malformed_action_response_type_includes_site_user_event_and_type_context(self) -> None:
        """招待応答のpayload型不正は文脈付きNoElementException"""
        mock_client = create_mock_client(is_logged_in=True)
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        mock_response = MagicMock()
        mock_response.json.return_value = ["not-ok"]
        mock_client.amc_client.request.return_value = (mock_response,)

        mock_user = User(client=mock_client, id=12345, name="test-user")

        with pytest.raises(
            NoElementException,
            match=(
                r"Site invitation action response is malformed for site: test, user: test-user "
                r"\(id=12345, event=inviteMember, expected=dict, actual=list\)"
            ),
        ):
            site.invite_user(mock_user, "Welcome message")

        assert mock_response.json.call_count == 1

    def test_invite_user_rejects_response_count_mismatch_before_parsing(self) -> None:
        """招待actionの応答件数不一致はpayload解析前に文脈付きUnexpectedException"""
        mock_client = create_mock_client(is_logged_in=True)
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        mock_client.amc_client.request.return_value = ()
        mock_user = User(client=mock_client, id=12345, name="test-user")

        with pytest.raises(
            UnexpectedException,
            match=(
                r"Site invitation action response count mismatch for site: test, user: test-user "
                r"\(id=12345, event=inviteMember, expected=1, actual=0\)"
            ),
        ):
            site.invite_user(mock_user, "Welcome message")

    def test_invite_user_already_invited(self, site_invite_member_already_invited: dict[str, Any]) -> None:
        """既に招待済みでTargetErrorException"""
        mock_client = create_mock_client(is_logged_in=True)
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        mock_user = User(client=mock_client, id=12345, name="test-user")

        with patch.object(site, "amc_request") as mock_amc_request:
            mock_amc_request.side_effect = WikidotStatusCodeException(
                site_invite_member_already_invited["message"],
                "already_invited",
            )

            with pytest.raises(TargetErrorException, match="already invited"):
                site.invite_user(mock_user, "Welcome")

    def test_invite_user_already_member(self, site_invite_member_already_member: dict[str, Any]) -> None:
        """既にメンバーでTargetErrorException"""
        mock_client = create_mock_client(is_logged_in=True)
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        mock_user = User(client=mock_client, id=12345, name="test-user")

        with patch.object(site, "amc_request") as mock_amc_request:
            mock_amc_request.side_effect = WikidotStatusCodeException(
                site_invite_member_already_member["message"],
                "already_member",
            )

            with pytest.raises(TargetErrorException, match="already a member"):
                site.invite_user(mock_user, "Welcome")

    def test_invite_user_not_logged_in(self) -> None:
        """未ログインでLoginRequiredException"""
        mock_client = create_mock_client(is_logged_in=False)
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        mock_user = User(client=mock_client, id=12345, name="test-user")

        with pytest.raises(LoginRequiredException):
            site.invite_user(mock_user, "Welcome")

    def test_invite_user_other_error_reraises(self) -> None:
        """その他のエラーは再送出"""
        mock_client = create_mock_client(is_logged_in=True)
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        mock_user = User(client=mock_client, id=12345, name="test-user")

        with patch.object(site, "amc_request") as mock_amc_request:
            mock_amc_request.side_effect = WikidotStatusCodeException(
                "Some other error",
                "other_error",
            )

            with pytest.raises(WikidotStatusCodeException) as exc_info:
                site.invite_user(mock_user, "Welcome")

            assert exc_info.value.status_code == "other_error"


class TestSiteMemberLookup:
    """Site.member_lookup のテスト"""

    def test_member_lookup_found(self, quickmodule_member_lookup: dict[str, Any]) -> None:
        """メンバーが見つかる場合"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        with patch("wikidot.module.site.QuickModule.member_lookup") as mock_lookup:
            from wikidot.util.quick_module import QMCUser

            mock_lookup.return_value = [
                QMCUser(id=12345, name="test-user"),
                QMCUser(id=67890, name="test-user-2"),
            ]

            result = site.member_lookup("test-user")

            assert result is True
            mock_lookup.assert_called_once_with(123456, "test-user")

    def test_member_lookup_not_found(self, quickmodule_member_lookup_empty: dict[str, Any]) -> None:
        """メンバーが見つからない場合"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        with patch("wikidot.module.site.QuickModule.member_lookup") as mock_lookup:
            mock_lookup.return_value = []

            result = site.member_lookup("nonexistent")

            assert result is False

    def test_member_lookup_with_user_id_match(self) -> None:
        """ユーザーIDも一致する場合"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        with patch("wikidot.module.site.QuickModule.member_lookup") as mock_lookup:
            from wikidot.util.quick_module import QMCUser

            mock_lookup.return_value = [QMCUser(id=12345, name="test-user")]

            result = site.member_lookup("test-user", user_id=12345)

            assert result is True

    def test_member_lookup_with_user_id_mismatch(self) -> None:
        """ユーザーIDが不一致の場合"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        with patch("wikidot.module.site.QuickModule.member_lookup") as mock_lookup:
            from wikidot.util.quick_module import QMCUser

            mock_lookup.return_value = [QMCUser(id=12345, name="test-user")]

            result = site.member_lookup("test-user", user_id=99999)

            assert result is False

    def test_member_lookup_with_zero_user_id_match(self) -> None:
        """user_id=0は非負数として照合できる"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        with patch("wikidot.module.site.QuickModule.member_lookup") as mock_lookup:
            from wikidot.util.quick_module import QMCUser

            mock_lookup.return_value = [QMCUser(id=0, name="test-user")]

            result = site.member_lookup("test-user", user_id=0)

            assert result is True

    def test_member_lookup_rejects_non_string_user_name_before_quickmodule(self) -> None:
        """ユーザー名が文字列でない場合は QuickModule 呼び出し前に拒否"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        invalid_user_name: Any = {"name": "test-user"}

        with patch("wikidot.module.site.QuickModule.member_lookup") as mock_lookup:
            with pytest.raises(ValueError, match="user_name must be a string"):
                site.member_lookup(invalid_user_name)

            mock_lookup.assert_not_called()

    @pytest.mark.parametrize("user_name", ["", "   "])
    def test_member_lookup_rejects_blank_user_name_before_quickmodule(self, user_name: str) -> None:
        """ユーザー名が空の場合は QuickModule 呼び出し前に拒否"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        with patch("wikidot.module.site.QuickModule.member_lookup") as mock_lookup:
            with pytest.raises(ValueError, match="user_name must not be empty"):
                site.member_lookup(user_name)

            mock_lookup.assert_not_called()

    @pytest.mark.parametrize("user_id", [True, "12345", 12345.0, {"id": 12345}])
    def test_member_lookup_rejects_non_integer_user_id_before_quickmodule(self, user_id: object) -> None:
        """ユーザーIDが整数でない場合は QuickModule 呼び出し前に拒否"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        invalid_user_id: Any = user_id

        with patch("wikidot.module.site.QuickModule.member_lookup") as mock_lookup:
            with pytest.raises(ValueError, match="user_id must be an integer"):
                site.member_lookup("test-user", user_id=invalid_user_id)

            mock_lookup.assert_not_called()

    @pytest.mark.parametrize("user_id", [-1, -100])
    def test_member_lookup_rejects_negative_user_id_before_quickmodule(self, user_id: int) -> None:
        """負数ユーザーIDは QuickModule 呼び出し前に拒否"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        with patch("wikidot.module.site.QuickModule.member_lookup") as mock_lookup:
            with pytest.raises(ValueError, match="user_id must be non-negative"):
                site.member_lookup("test-user", user_id=user_id)

            mock_lookup.assert_not_called()


class TestSiteGetRecentChanges:
    """Site.get_recent_changes のテスト"""

    @staticmethod
    def _parsed_user(site: Site) -> User:
        return User(client=site.client, id=1, name="tester", unix_name="tester")

    @staticmethod
    def _site_change_response(page_no: int, last_page: int) -> MagicMock:
        pager_links = "".join(f'<a href="#">{page}</a>' for page in range(1, last_page + 1))
        pager = f'<div class="pager">{pager_links}</div>'
        timestamp = 1_700_000_000 - page_no
        response = MagicMock()
        response.json.return_value = {
            "body": f"""
{pager}
<div class="changes-list-item">
<table>
<tr>
<td class="title"><a href="/page-{page_no}">Page {page_no}</a></td>
<td class="flags"><span>U</span></td>
<td class="mod-date"><span class="odate time_{timestamp}">14 Nov 2023</span></td>
<td class="revision-no">(rev. {page_no})</td>
<td class="mod-by"><span class="printuser"><a href="http://www.wikidot.com/user:info/user-{page_no}">user-{page_no}</a></span></td>
</tr>
</table>
</div>
""",
        }
        return response

    @staticmethod
    def _site_with_recent_change_body(body: str, site_changes: dict[str, Any]) -> Site:
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {**site_changes, "body": body}
        mock_client.amc_client.request.return_value = (mock_response,)
        return site

    def test_get_recent_changes_success(self, site_changes: dict[str, Any]) -> None:
        """変更履歴取得成功"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        mock_response = MagicMock()
        mock_response.json.return_value = site_changes
        mock_client.amc_client.request.return_value = (mock_response,)

        with patch("wikidot.module.site.user_parser") as mock_user_parser:
            mock_user = self._parsed_user(site)
            mock_user_parser.return_value = mock_user

            changes = site.get_recent_changes()

        assert len(changes) == 2
        assert changes[0].page_fullname == "test:test-page"
        assert changes[0].page_title == "test:\nTest Page Title"
        assert changes[0].revision_no == 3
        assert "S" in changes[0].flags
        assert changes[0].comment == "Test edit comment"
        assert changes[1].page_fullname == "scp-001"
        assert changes[1].revision_no == 1

    def test_get_recent_changes_parses_live_sitechanges_shape(self, site_changes: dict[str, Any]) -> None:
        """live SiteChanges HTML (oracle-modules-3 capture wpr-bh-or3t-01, 2026-12-30)

        編集コメントは table の後ろの div.comments にあり、旧fixtureの
        2行目 td.comments 前提では comment が常に None になっていた。
        """
        body = (
            '<div class="pager"><span class="pager-no">page 1</span><span class="current">1</span></div>'
            '<div class="changes-list-item"><table><tr>'
            '<td class="title"><a href="/wpr-bh-or3t-01">modules/live-site</a></td>'
            '<td class="flags"> <span class="spantip" title="new page created">N</span> </td>'
            '<td class="mod-date"><span class="odate time_1798636189 format_%25e%20%25b%20%25Y%20-%20%25H%3A%25M%3A%25S%7Cagohover">30 Dec 2026 13:09</span></td>'
            '<td class="revision-no">(new)</td>'
            '<td class="mod-by"><span class="printuser"><a href="https://www.wikidot.com/user:info/scpaiueouiuiuiui" '
            'onclick="WIKIDOT.page.listeners.userInfo(8955132); return false;">scpaiueouiuiuiui</a></span></td>'
            "</tr></table>"
            '<div class="comments">automated parity capture</div></div>'
        )
        site = self._site_with_recent_change_body(body, site_changes)

        changes = site.get_recent_changes()

        assert len(changes) == 1
        assert changes[0].page_fullname == "wpr-bh-or3t-01"
        assert changes[0].page_title == "modules/live-site"
        assert changes[0].revision_no == 0
        assert changes[0].flags == ["N"]
        assert changes[0].comment == "automated parity capture"
        assert changes[0].changed_by.name == "scpaiueouiuiuiui"

    def test_get_recent_changes_missing_table_includes_context(self, site_changes: dict[str, Any]) -> None:
        body = re.sub(r"<table>.*?</table>", "", site_changes["body"], count=1, flags=re.DOTALL)
        site = self._site_with_recent_change_body(body, site_changes)

        with pytest.raises(
            NoElementException, match=r"Change table element is not found for site: test \(page=1, change=1\)"
        ):
            site.get_recent_changes()

    def test_get_recent_changes_missing_rows_includes_context(self, site_changes: dict[str, Any]) -> None:
        body = re.sub(r"<table>.*?</table>", "<table></table>", site_changes["body"], count=1, flags=re.DOTALL)
        site = self._site_with_recent_change_body(body, site_changes)

        with pytest.raises(
            NoElementException, match=r"Change row element is not found for site: test \(page=1, change=1\)"
        ):
            site.get_recent_changes()

    def test_get_recent_changes_empty_comment_becomes_none(self, site_changes: dict[str, Any]) -> None:
        body = site_changes["body"].replace(
            '<div class="comments">Test edit comment</div>', '<div class="comments"></div>', 1
        )
        site = self._site_with_recent_change_body(body, site_changes)

        with patch("wikidot.module.site.user_parser") as mock_user_parser:
            mock_user_parser.return_value = self._parsed_user(site)
            changes = site.get_recent_changes()

        assert changes[0].comment is None

    def test_get_recent_changes_missing_odate_includes_context(self, site_changes: dict[str, Any]) -> None:
        body = re.sub(r'<span class="odate[^"]*">.*?</span>', "", site_changes["body"], count=1, flags=re.DOTALL)
        site = self._site_with_recent_change_body(body, site_changes)

        with pytest.raises(NoElementException, match=r"Odate element is not found for site: test \(page=1, change=1\)"):
            site.get_recent_changes()

    def test_get_recent_changes_missing_revision_number_includes_context(self, site_changes: dict[str, Any]) -> None:
        body = re.sub(r'<td class="revision-no"[^>]*>.*?</td>', "", site_changes["body"], count=1, flags=re.DOTALL)
        site = self._site_with_recent_change_body(body, site_changes)

        with pytest.raises(
            NoElementException,
            match=r"Revision number element is not found for site: test \(page=1, change=1\)",
        ):
            site.get_recent_changes()

    def test_get_recent_changes_missing_user_includes_context(self, site_changes: dict[str, Any]) -> None:
        body = re.sub(r'<span class="printuser">.*?</span>', "", site_changes["body"], count=1, flags=re.DOTALL)
        site = self._site_with_recent_change_body(body, site_changes)

        with pytest.raises(NoElementException, match=r"User element is not found for site: test \(page=1, change=1\)"):
            site.get_recent_changes()

    def test_get_recent_changes_ignores_comment_change_like_markup(self) -> None:
        """編集コメント内の変更履歴風HTMLを別変更やflagsとして扱わない"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": """
<div class="pager"><span class="current">1</span></div>
<div class="changes-list-item">
<table>
<tr>
<td class="title"><a href="/real-page">Real Page</a></td>
<td class="flags"><span>S</span></td>
<td class="mod-date"><span class="odate time_1700000000">14 Nov 2023</span></td>
<td class="revision-no">(rev. 3)</td>
<td class="mod-by"><span class="printuser"><a href="http://www.wikidot.com/user:info/real-user">real-user</a></span></td>
</tr>
</table>
<div class="comments">
Real edit comment
<div class="changes-list-item">
<table>
<tr>
<td class="title"><a href="/fake-page">Fake Page</a></td>
<td class="flags"><span>FAKE</span></td>
<td class="mod-date"><span class="odate time_1700000500">14 Nov 2023</span></td>
<td class="revision-no">(rev. 99)</td>
<td class="mod-by"><span class="printuser"><a href="http://www.wikidot.com/user:info/fake-user">fake-user</a></span></td>
</tr>
</table>
</div>
</div>
</div>
            """
        }
        mock_client.amc_client.request.return_value = (mock_response,)

        with patch("wikidot.module.site.user_parser") as mock_user_parser:
            mock_user = self._parsed_user(site)
            mock_user_parser.return_value = mock_user

            changes = site.get_recent_changes()

        assert len(changes) == 1
        assert changes[0].page_fullname == "real-page"
        assert changes[0].flags == ["S"]
        assert "Real edit comment" in str(changes[0].comment)
        assert mock_user_parser.call_count == 1

    def test_get_recent_changes_preserves_comment_text_spacing(self, site_changes: dict[str, Any]) -> None:
        """編集コメントの段落や装飾要素間の空白を保持する"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        body = site_changes["body"].replace(
            '<div class="comments">Test edit comment</div>',
            '<div class="comments"><p>First <span>part</span></p><p>Second part</p></div>',
            1,
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {**site_changes, "body": body}
        mock_client.amc_client.request.return_value = (mock_response,)

        with patch("wikidot.module.site.user_parser") as mock_user_parser:
            mock_user_parser.return_value = self._parsed_user(site)

            changes = site.get_recent_changes()

        assert changes[0].comment == "First part Second part"

    def test_get_recent_changes_preserves_page_title_text_spacing(self, site_changes: dict[str, Any]) -> None:
        """ページタイトルの装飾要素間の空白を保持する"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        body = site_changes["body"].replace(
            '<a href="/test:test-page">\ntest:\nTest Page Title\n</a>',
            '<a href="/test:test-page"><span>First <em>part</em></span><span>Second part</span></a>',
            1,
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {**site_changes, "body": body}
        mock_client.amc_client.request.return_value = (mock_response,)

        with patch("wikidot.module.site.user_parser") as mock_user_parser:
            mock_user_parser.return_value = self._parsed_user(site)

            changes = site.get_recent_changes()

        assert changes[0].page_title == "First part Second part"

    def test_get_recent_changes_missing_title_includes_site_page_and_item_context(
        self, site_changes: dict[str, Any]
    ) -> None:
        """変更履歴の必須要素欠落はサイト・ページ・項目位置を含める"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        body = site_changes["body"].replace('<td class="title">', '<td class="missing-title">', 1)
        mock_response = MagicMock()
        mock_response.json.return_value = {**site_changes, "body": body}
        mock_client.amc_client.request.return_value = (mock_response,)

        with pytest.raises(
            NoElementException,
            match=r"Title element is not found for site: test \(page=1, change=1\)",
        ):
            site.get_recent_changes()

    def test_get_recent_changes_missing_title_href_includes_site_page_and_item_context(
        self, site_changes: dict[str, Any]
    ) -> None:
        """変更履歴タイトルリンクのhref欠落は空ページ名ではなく文脈付きで失敗する"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        body = site_changes["body"].replace('<a href="/test:test-page">', "<a>", 1)
        mock_response = MagicMock()
        mock_response.json.return_value = {**site_changes, "body": body}
        mock_client.amc_client.request.return_value = (mock_response,)

        with pytest.raises(
            NoElementException,
            match=r"Title href is not found for site: test \(page=1, change=1\)",
        ):
            site.get_recent_changes()

    def test_get_recent_changes_empty_page_fullname_includes_site_page_and_item_context(
        self, site_changes: dict[str, Any]
    ) -> None:
        """変更履歴タイトルhrefから空ページ名になる場合は文脈付きで失敗する"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        body = site_changes["body"].replace('<a href="/test:test-page">', '<a href="/">', 1)
        mock_response = MagicMock()
        mock_response.json.return_value = {**site_changes, "body": body}
        mock_client.amc_client.request.return_value = (mock_response,)

        with pytest.raises(
            NoElementException,
            match=r"Page fullname is not found for site: test \(page=1, change=1\)",
        ):
            site.get_recent_changes()

    @pytest.mark.parametrize(
        "href",
        [
            "http://example.com/test:test-page",
            "https://other.wikidot.com/test:test-page",
            "http:test:test-page",
            "javascript:alert(1)",
            "#test:test-page",
            "?page=test:test-page",
        ],
    )
    def test_get_recent_changes_rejects_malformed_page_href_routes(
        self, site_changes: dict[str, Any], href: str
    ) -> None:
        """変更履歴タイトルhrefがページ経路でない場合は文脈付きで失敗する"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        body = site_changes["body"].replace('<a href="/test:test-page">', f'<a href="{href}">', 1)
        mock_response = MagicMock()
        mock_response.json.return_value = {**site_changes, "body": body}
        mock_client.amc_client.request.return_value = (mock_response,)

        with pytest.raises(NoElementException) as exc_info:
            site.get_recent_changes()

        message = str(exc_info.value)
        assert "Page fullname href is malformed for site: test" in message
        assert "(page=1, change=1, field=href" in message
        assert f"value={href}" in message

    def test_get_recent_changes_accepts_same_site_absolute_page_href(self, site_changes: dict[str, Any]) -> None:
        """変更履歴タイトルhrefが同一サイトの絶対URLでもページ名として正規化する"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        body = site_changes["body"].replace(
            '<a href="/test:test-page">',
            '<a href="https://test.wikidot.com/test:test-page?from=changes#edit">',
            1,
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {**site_changes, "body": body}
        mock_client.amc_client.request.return_value = (mock_response,)

        with patch("wikidot.module.site.user_parser") as mock_user_parser:
            mock_user_parser.return_value = self._parsed_user(site)

            changes = site.get_recent_changes()

        assert changes[0].page_fullname == "test:test-page"

    def test_get_recent_changes_empty_page_title_includes_site_page_and_item_context(
        self, site_changes: dict[str, Any]
    ) -> None:
        """変更履歴タイトル本文が空の場合は文脈付きで失敗する"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        body = site_changes["body"].replace(
            '<a href="/test:test-page">\ntest:\nTest Page Title\n</a>',
            '<a href="/test:test-page"></a>',
            1,
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {**site_changes, "body": body}
        mock_client.amc_client.request.return_value = (mock_response,)

        with pytest.raises(
            NoElementException,
            match=r"Page title is not found for site: test \(page=1, change=1\)",
        ):
            site.get_recent_changes()

    def test_get_recent_changes_malformed_revision_number_includes_raw_value_context(
        self, site_changes: dict[str, Any]
    ) -> None:
        """変更履歴revision番号の異常値はraw値付きで失敗する"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        body = re.sub(
            r'<td class="revision-no"[^>]*>\s*\(rev\. 3\)\s*</td>',
            '<td class="revision-no">rev. latest</td>',
            site_changes["body"],
            count=1,
        )
        assert body != site_changes["body"]
        mock_response = MagicMock()
        mock_response.json.return_value = {**site_changes, "body": body}
        mock_client.amc_client.request.return_value = (mock_response,)

        with pytest.raises(
            NoElementException,
            match=r"Revision number is not found for site: test \(page=1, change=1, field=revision_no, value=rev\. latest\)",
        ):
            site.get_recent_changes()

    def test_get_recent_changes_accepts_new_revision_marker_as_zero(self, site_changes: dict[str, Any]) -> None:
        """実Wikidotの新規作成行に出る(new)をrevision_no=0として扱う"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        body = re.sub(
            r'<td class="revision-no"[^>]*>\s*\(rev\. 3\)\s*</td>',
            '<td class="revision-no">(new)</td>',
            site_changes["body"],
            count=1,
        )
        assert body != site_changes["body"]
        mock_response = MagicMock()
        mock_response.json.return_value = {**site_changes, "body": body}
        mock_client.amc_client.request.return_value = (mock_response,)

        with patch("wikidot.module.site.user_parser") as mock_user_parser:
            mock_user_parser.return_value = self._parsed_user(site)

            changes = site.get_recent_changes()

        assert changes[0].revision_no == 0

    def test_get_recent_changes_rejects_revision_number_with_trailing_text(self, site_changes: dict[str, Any]) -> None:
        """変更履歴revision番号は埋め込み数字ではなく構造的なrev値だけ受け付ける"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        body = re.sub(
            r'<td class="revision-no"[^>]*>\s*\(rev\. 3\)\s*</td>',
            '<td class="revision-no">rev. 3 latest</td>',
            site_changes["body"],
            count=1,
        )
        assert body != site_changes["body"]
        mock_response = MagicMock()
        mock_response.json.return_value = {**site_changes, "body": body}
        mock_client.amc_client.request.return_value = (mock_response,)

        with pytest.raises(
            NoElementException,
            match=(
                r"Revision number is malformed for site: test "
                r"\(page=1, change=1, field=revision_no, value=rev\. 3 latest\)"
            ),
        ):
            site.get_recent_changes()

    def test_get_recent_changes_rejects_non_ascii_digit_revision_number(self, site_changes: dict[str, Any]) -> None:
        """変更履歴revision番号はUnicode数字正規化ではなくASCII数字だけ受け付ける"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        fullwidth_revision_no = "\uff13"
        body = re.sub(
            r'<td class="revision-no"[^>]*>\s*\(rev\. 3\)\s*</td>',
            f'<td class="revision-no">(rev. {fullwidth_revision_no})</td>',
            site_changes["body"],
            count=1,
        )
        assert body != site_changes["body"]
        mock_response = MagicMock()
        mock_response.json.return_value = {**site_changes, "body": body}
        mock_client.amc_client.request.return_value = (mock_response,)

        with pytest.raises(NoElementException) as exc_info:
            site.get_recent_changes()

        message = str(exc_info.value)
        assert "Revision number is malformed for site: test" in message
        assert "(page=1, change=1, field=revision_no" in message
        assert f"value=(rev. {fullwidth_revision_no})" in message

    def test_get_recent_changes_malformed_odate_includes_raw_class_context(self, site_changes: dict[str, Any]) -> None:
        """変更履歴timestampの異常値はraw class値付きで失敗する"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        body = site_changes["body"].replace("time_1700000000", "time_latest", 1)
        assert body != site_changes["body"]
        mock_response = MagicMock()
        mock_response.json.return_value = {**site_changes, "body": body}
        mock_client.amc_client.request.return_value = (mock_response,)

        with pytest.raises(
            NoElementException,
            match=r"Odate value is malformed for site: test \(page=1, change=1, field=changed_at, value=time_latest\)",
        ):
            site.get_recent_changes()

    def test_get_recent_changes_malformed_user_includes_raw_onclick_context(self, site_changes: dict[str, Any]) -> None:
        """変更履歴ユーザーの異常値はparser例外ではなくraw onclick値付きで失敗する"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        body = site_changes["body"].replace(
            "WIKIDOT.page.listeners.userInfo(12345); return false;",
            "WIKIDOT.page.listeners.userInfo(latest); return false;",
            1,
        )
        assert body != site_changes["body"]
        mock_response = MagicMock()
        mock_response.json.return_value = {**site_changes, "body": body}
        mock_client.amc_client.request.return_value = (mock_response,)

        with pytest.raises(
            NoElementException,
            match=(
                r"Recent change user is malformed for site: test "
                r"\(page=1, change=1, field=changed_by, "
                r"value=WIKIDOT\.page\.listeners\.userInfo\(latest\); return false;\)"
            ),
        ):
            site.get_recent_changes()

    def test_get_recent_changes_empty(self, site_changes_empty: dict[str, Any]) -> None:
        """変更履歴が空の場合"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        mock_response = MagicMock()
        mock_response.json.return_value = site_changes_empty
        mock_client.amc_client.request.return_value = (mock_response,)

        changes = site.get_recent_changes()

        assert len(changes) == 0

    def test_get_recent_changes_first_page_without_change_items_returns_empty(self) -> None:
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok", "body": "<div></div>"}
        mock_client.amc_client.request.return_value = (mock_response,)

        assert site.get_recent_changes() == []

    def test_get_recent_changes_stops_when_paginated_page_has_no_items(self) -> None:
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        first_response = self._site_change_response(1, last_page=2)
        second_response = MagicMock()
        second_response.json.return_value = {"status": "ok", "body": "<div></div>"}
        mock_client.amc_client.request.side_effect = [(first_response,), (second_response,)]

        with patch("wikidot.module.site.user_parser") as mock_user_parser:
            mock_user_parser.return_value = self._parsed_user(site)
            changes = site.get_recent_changes(limit=2)

        assert [change.page_fullname for change in changes] == ["page-1"]

    def test_get_recent_changes_with_limit(self, site_changes: dict[str, Any]) -> None:
        """limit指定時"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        mock_response = MagicMock()
        mock_response.json.return_value = site_changes
        mock_client.amc_client.request.return_value = (mock_response,)

        with patch("wikidot.module.site.user_parser") as mock_user_parser:
            mock_user = self._parsed_user(site)
            mock_user_parser.return_value = mock_user

            changes = site.get_recent_changes(limit=1)

            assert len(changes) == 1
            assert changes[0].page_fullname == "test:test-page"

    def test_get_recent_changes_retries_transient_amc_failures(self, site_changes: dict[str, Any]) -> None:
        """変更履歴取得は一時的なAMC失敗を再試行する"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        mock_response = MagicMock()
        mock_response.json.return_value = site_changes
        mock_client.amc_client.request.side_effect = [
            (RuntimeError("temporary failure"),),
            (mock_response,),
        ]

        with patch("wikidot.module.site.user_parser") as mock_user_parser:
            mock_user = self._parsed_user(site)
            mock_user_parser.return_value = mock_user

            changes = site.get_recent_changes(limit=1)

        assert len(changes) == 1
        assert changes[0].page_fullname == "test:test-page"
        assert mock_client.amc_client.request.call_count == 2
        assert [call.args[1] for call in mock_client.amc_client.request.call_args_list] == [True, True]

    def test_get_recent_changes_first_page_retry_exhaustion_includes_site_context(self) -> None:
        """変更履歴の初回取得失敗はサイト名とページ番号を含める"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        mock_client.amc_client.config.retry_max_retries = 0
        mock_client.amc_client.request.return_value = (RuntimeError("temporary failure"),)

        with pytest.raises(
            UnexpectedException,
            match=r"Cannot retrieve recent changes for site: test, page: 1",
        ):
            site.get_recent_changes()

    def test_get_recent_changes_first_page_missing_response_body_includes_site_context(self) -> None:
        """変更履歴初回レスポンスのbody欠損はサイト名とページ番号を含める"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {}
        mock_client.amc_client.request.return_value = (mock_response,)

        with pytest.raises(
            NoElementException,
            match=r"Recent changes response body is not found for site: test, page: 1",
        ):
            site.get_recent_changes()

    def test_get_recent_changes_first_page_malformed_response_body_type_includes_site_context(self) -> None:
        """変更履歴初回レスポンスのbody型異常はサイト名・ページ番号・型を含める"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {"body": ["not", "html"]}
        mock_client.amc_client.request.return_value = (mock_response,)

        with pytest.raises(
            NoElementException,
            match=(
                r"Recent changes response body is malformed for site: test, page: 1 "
                r"\(field=body, expected=str, actual=list\)"
            ),
        ):
            site.get_recent_changes()

    def test_get_recent_changes_first_page_malformed_response_payload_type_includes_site_context(self) -> None:
        """変更履歴初回レスポンスのpayload型異常はサイト名・ページ番号・型を含める"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        mock_response = MagicMock()
        mock_response.json.return_value = ["not", "a", "mapping"]
        mock_client.amc_client.request.return_value = (mock_response,)

        with pytest.raises(
            NoElementException,
            match=(
                r"Recent changes response payload is malformed for site: test, page: 1 "
                r"\(expected=dict, actual=list\)"
            ),
        ):
            site.get_recent_changes()

    def test_get_recent_changes_paginated_retry_exhaustion_includes_site_context(self) -> None:
        """変更履歴の後続ページ取得失敗はサイト名とページ番号を含める"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        mock_client.amc_client.config.retry_max_retries = 0
        first_page_response = self._site_change_response(1, last_page=2)

        def request_side_effect(bodies: list[dict[str, Any]], *_args: Any) -> tuple[MagicMock | RuntimeError, ...]:
            pages = [int(body["page"]) for body in bodies]
            if pages == [1]:
                return (first_page_response,)
            if pages == [2]:
                return (RuntimeError("temporary failure"),)
            raise AssertionError(f"Unexpected recent changes pages: {pages}")

        mock_client.amc_client.request.side_effect = request_side_effect

        with patch("wikidot.module.site.user_parser") as mock_user_parser:
            mock_user_parser.return_value = self._parsed_user(site)
            with pytest.raises(
                UnexpectedException,
                match=r"Cannot retrieve recent changes for site: test, page: 2",
            ):
                site.get_recent_changes(limit=2)

    def test_get_recent_changes_paginated_missing_response_body_includes_site_context(self) -> None:
        """変更履歴後続レスポンスのbody欠損はサイト名とページ番号を含める"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        first_page_response = self._site_change_response(1, last_page=2)
        second_page_response = MagicMock()
        second_page_response.json.return_value = {}

        def request_side_effect(bodies: list[dict[str, Any]], *_args: Any) -> tuple[MagicMock, ...]:
            pages = [int(body["page"]) for body in bodies]
            if pages == [1]:
                return (first_page_response,)
            if pages == [2]:
                return (second_page_response,)
            raise AssertionError(f"Unexpected recent changes pages: {pages}")

        mock_client.amc_client.request.side_effect = request_side_effect

        with patch("wikidot.module.site.user_parser") as mock_user_parser:
            mock_user_parser.return_value = self._parsed_user(site)
            with pytest.raises(
                NoElementException,
                match=r"Recent changes response body is not found for site: test, page: 2",
            ):
                site.get_recent_changes(limit=2)

    def test_get_recent_changes_paginated_malformed_response_body_type_includes_site_context(self) -> None:
        """変更履歴後続レスポンスのbody型異常はサイト名・ページ番号・型を含める"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        first_page_response = self._site_change_response(1, last_page=2)
        second_page_response = MagicMock()
        second_page_response.json.return_value = {"body": ["not", "html"]}

        def request_side_effect(bodies: list[dict[str, Any]], *_args: Any) -> tuple[MagicMock, ...]:
            pages = [int(body["page"]) for body in bodies]
            if pages == [1]:
                return (first_page_response,)
            if pages == [2]:
                return (second_page_response,)
            raise AssertionError(f"Unexpected recent changes pages: {pages}")

        mock_client.amc_client.request.side_effect = request_side_effect

        with patch("wikidot.module.site.user_parser") as mock_user_parser:
            mock_user_parser.return_value = self._parsed_user(site)
            with pytest.raises(
                NoElementException,
                match=(
                    r"Recent changes response body is malformed for site: test, page: 2 "
                    r"\(field=body, expected=str, actual=list\)"
                ),
            ):
                site.get_recent_changes(limit=2)

    def test_get_recent_changes_paginated_malformed_response_payload_type_includes_site_context(self) -> None:
        """変更履歴後続レスポンスのpayload型異常はサイト名・ページ番号・型を含める"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        first_page_response = self._site_change_response(1, last_page=2)
        second_page_response = MagicMock()
        second_page_response.json.return_value = ["not", "a", "mapping"]

        def request_side_effect(bodies: list[dict[str, Any]], *_args: Any) -> tuple[MagicMock, ...]:
            pages = [int(body["page"]) for body in bodies]
            if pages == [1]:
                return (first_page_response,)
            if pages == [2]:
                return (second_page_response,)
            raise AssertionError(f"Unexpected recent changes pages: {pages}")

        mock_client.amc_client.request.side_effect = request_side_effect

        with patch("wikidot.module.site.user_parser") as mock_user_parser:
            mock_user_parser.return_value = self._parsed_user(site)
            with pytest.raises(
                NoElementException,
                match=(
                    r"Recent changes response payload is malformed for site: test, page: 2 "
                    r"\(expected=dict, actual=list\)"
                ),
            ):
                site.get_recent_changes(limit=2)

    def test_get_recent_changes_zero_limit_returns_empty(self) -> None:
        """limit=0ではリクエストせず空リストを返す"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        changes = site.get_recent_changes(limit=0)

        assert changes == []
        mock_client.amc_client.request.assert_not_called()

    @pytest.mark.parametrize("invalid_limit", [True, False, "2", 2.0, {"limit": 2}])
    def test_get_recent_changes_rejects_invalid_limit_before_request(self, invalid_limit: object) -> None:
        """limitの型異常はリクエスト前に安定したValueErrorで拒否する"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        invalid_limit_value: Any = invalid_limit

        with pytest.raises(ValueError, match="limit must be an integer or None"):
            site.get_recent_changes(limit=invalid_limit_value)

        mock_client.amc_client.request.assert_not_called()

    def test_get_recent_changes_ignores_non_numeric_pager_links(self, site_changes: dict[str, Any]) -> None:
        """数値ページがないpagerでは単一ページとして扱う"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        mock_response = MagicMock()
        mock_response.json.return_value = {
            **site_changes,
            "body": site_changes["body"].replace(
                '<div class="pager"><span class="pager-no">ページ 1</span><span class="current">1</span></div>',
                '<div class="pager"><a href="#">next</a></div>',
            ),
        }
        mock_client.amc_client.request.return_value = (mock_response,)

        with patch("wikidot.module.site.user_parser") as mock_user_parser:
            mock_user_parser.return_value = self._parsed_user(site)

            changes = site.get_recent_changes()

        assert len(changes) == 2
        mock_client.amc_client.request.assert_called_once()

    def test_get_recent_changes_rejects_non_ascii_digit_pager_link(self, site_changes: dict[str, Any]) -> None:
        """変更履歴のページ番号はASCII数字だけを受け付ける"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        fullwidth_page = "\uff12"

        first_response = MagicMock()
        first_response.json.return_value = {
            **site_changes,
            "body": site_changes["body"].replace(
                '<div class="pager"><span class="pager-no">ページ 1</span><span class="current">1</span></div>',
                f'<div class="pager"><a href="#">1</a><a href="#">{fullwidth_page}</a></div>',
            ),
        }
        second_response = self._site_change_response(2, last_page=2)
        mock_client.amc_client.request.side_effect = [(first_response,), (second_response,)]

        with patch("wikidot.module.site.user_parser") as mock_user_parser:
            mock_user_parser.return_value = self._parsed_user(site)

            with pytest.raises(
                NoElementException,
                match=rf"Recent changes pager page is malformed for site: test, page: 1 "
                rf"\(field=page, value={fullwidth_page}\)",
            ):
                site.get_recent_changes(limit=2000)

        mock_client.amc_client.request.assert_called_once()

    def test_get_recent_changes_ignores_comment_pager_markup(self, site_changes: dict[str, Any]) -> None:
        """編集コメント内のpager風HTMLを変更履歴ページ送りとして扱わない"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )

        body = (
            site_changes["body"]
            .replace(
                '<div class="pager"><span class="pager-no">ページ 1</span><span class="current">1</span></div>\n',
                "",
            )
            .replace(
                '<div class="comments">Test edit comment</div>',
                '<div class="comments">Test edit comment<div class="pager"><a href="#">1</a><a href="#">2</a></div></div>',
            )
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {**site_changes, "body": body}
        mock_client.amc_client.request.return_value = (mock_response,)

        with patch("wikidot.module.site.user_parser") as mock_user_parser:
            mock_user_parser.return_value = self._parsed_user(site)

            changes = site.get_recent_changes()

        assert len(changes) == 2
        mock_client.amc_client.request.assert_called_once()

    def test_get_recent_changes_ignores_comment_pager_when_limit_requests_more(
        self, site_changes: dict[str, Any]
    ) -> None:
        """limit指定時もコメント内pagerだけでは後続ページを取りに行かない"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        body = (
            site_changes["body"]
            .replace(
                '<div class="pager"><span class="pager-no">ページ 1</span><span class="current">1</span></div>\n',
                "",
            )
            .replace(
                '<div class="comments">Test edit comment</div>',
                '<div class="comments">Test edit comment<div class="pager"><a href="#">1</a><a href="#">2</a></div></div>',
            )
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {**site_changes, "body": body}
        mock_client.amc_client.request.return_value = (mock_response,)

        with patch("wikidot.module.site.user_parser") as mock_user_parser:
            mock_user_parser.return_value = self._parsed_user(site)
            changes = site.get_recent_changes(limit=2000)

        assert len(changes) == 2
        mock_client.amc_client.request.assert_called_once()

    def test_get_recent_changes_skips_comment_pager_before_structural_pager(self, site_changes: dict[str, Any]) -> None:
        """コメント内pagerの後にある構造pagerを後続ページ判定に使う"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        body_without_pager = site_changes["body"].replace(
            '<div class="pager"><span class="pager-no">ページ 1</span><span class="current">1</span></div>\n',
            "",
        )
        first_response = MagicMock()
        first_response.json.return_value = {
            **site_changes,
            "body": (
                '<div class="comments"><div class="pager"><a href="#">1</a><a href="#">999</a></div></div>'
                '<div class="pager"><a href="#">1</a><a href="#">2</a></div>'
                f"{body_without_pager}"
            ),
        }
        second_response = self._site_change_response(2, last_page=2)
        mock_client.amc_client.request.side_effect = [(first_response,), (second_response,)]

        with patch("wikidot.module.site.user_parser") as mock_user_parser:
            mock_user_parser.return_value = self._parsed_user(site)
            changes = site.get_recent_changes(limit=3)

        assert [change.page_fullname for change in changes[:3]] == ["test:test-page", "scp-001", "page-2"]
        assert mock_client.amc_client.request.call_count == 2

    def test_get_recent_changes_limit_with_non_numeric_pager_stays_on_first_page(
        self, site_changes: dict[str, Any]
    ) -> None:
        """limit指定時に数値リンクのないpagerなら後続ページを取りに行かない"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        body = site_changes["body"].replace(
            '<div class="pager"><span class="pager-no">ページ 1</span><span class="current">1</span></div>',
            '<div class="pager"><a href="#">next</a></div>',
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {**site_changes, "body": body}
        mock_client.amc_client.request.return_value = (mock_response,)

        with patch("wikidot.module.site.user_parser") as mock_user_parser:
            mock_user_parser.return_value = self._parsed_user(site)
            changes = site.get_recent_changes(limit=2000)

        assert len(changes) == 2
        mock_client.amc_client.request.assert_called_once()

    def test_get_recent_changes_rejects_too_large_pager_link(self, site_changes: dict[str, Any]) -> None:
        """int変換上限を超えるpager番号は構造エラーとして扱う"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        oversized_page = "9" * 5000
        body = site_changes["body"].replace(
            '<div class="pager"><span class="pager-no">ページ 1</span><span class="current">1</span></div>',
            f'<div class="pager"><a href="#">1</a><a href="#">{oversized_page}</a></div>',
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {**site_changes, "body": body}
        mock_client.amc_client.request.return_value = (mock_response,)

        with patch("wikidot.module.site.user_parser") as mock_user_parser:
            mock_user_parser.return_value = self._parsed_user(site)
            with pytest.raises(NoElementException) as exc_info:
                site.get_recent_changes(limit=2000)

        message = str(exc_info.value)
        assert "Recent changes pager page is malformed for site: test, page: 1" in message
        assert oversized_page in message
        mock_client.amc_client.request.assert_called_once()

    def test_get_recent_changes_batches_paginated_pages(self) -> None:
        """変更履歴の2ページ目以降は1回のAMCバッチで取得する"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        responses = {page: self._site_change_response(page, last_page=3) for page in range(1, 4)}
        requested_pages: list[list[int]] = []

        def request_side_effect(bodies: list[dict[str, Any]], *_args: Any) -> tuple[MagicMock, ...]:
            pages = [int(body["page"]) for body in bodies]
            requested_pages.append(pages)
            return tuple(responses[page] for page in pages)

        mock_client.amc_client.request.side_effect = request_side_effect

        with patch("wikidot.module.site.user_parser") as mock_user_parser:
            mock_user_parser.return_value = self._parsed_user(site)

            changes = site.get_recent_changes(limit=3)

        assert [change.page_fullname for change in changes] == ["page-1", "page-2", "page-3"]
        assert requested_pages == [[1], [2, 3]]

    def test_get_recent_changes_returns_after_exhausting_paginated_pages(self) -> None:
        """limitが残っていても最終ページまで読んだら取得済み変更を返す"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        responses = {page: self._site_change_response(page, last_page=3) for page in range(1, 4)}
        requested_pages: list[list[int]] = []

        def request_side_effect(bodies: list[dict[str, Any]], *_args: Any) -> tuple[MagicMock, ...]:
            pages = [int(body["page"]) for body in bodies]
            requested_pages.append(pages)
            return tuple(responses[page] for page in pages)

        mock_client.amc_client.request.side_effect = request_side_effect

        with patch("wikidot.module.site.user_parser") as mock_user_parser:
            mock_user_parser.return_value = self._parsed_user(site)
            changes = site.get_recent_changes(limit=10)

        assert [change.page_fullname for change in changes] == ["page-1", "page-2", "page-3"]
        assert requested_pages == [[1], [2, 3]]

    def test_get_recent_changes_default_does_not_follow_remote_pager(self) -> None:
        """limit未指定ではリモートpagerに従わず最初のページだけ取得する"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        requested_pages: list[list[int]] = []

        def request_side_effect(bodies: list[dict[str, Any]], *_args: Any) -> tuple[MagicMock, ...]:
            pages = [int(body["page"]) for body in bodies]
            requested_pages.append(pages)
            return tuple(self._site_change_response(page, last_page=999999) for page in pages)

        mock_client.amc_client.request.side_effect = request_side_effect

        with patch("wikidot.module.site.user_parser") as mock_user_parser:
            mock_user_parser.return_value = self._parsed_user(site)

            changes = site.get_recent_changes()

        assert [change.page_fullname for change in changes] == ["page-1"]
        assert requested_pages == [[1]]

    def test_get_recent_changes_batches_only_pages_needed_for_limit(self) -> None:
        """limitで不要な後続ページはAMCバッチに含めない"""
        mock_client = create_mock_client()
        site = Site(
            client=mock_client,
            id=123456,
            title="Test",
            unix_name="test",
            domain="test.wikidot.com",
            ssl_supported=True,
        )
        responses = {page: self._site_change_response(page, last_page=4) for page in range(1, 5)}
        requested_pages: list[list[int]] = []

        def request_side_effect(bodies: list[dict[str, Any]], *_args: Any) -> tuple[MagicMock, ...]:
            pages = [int(body["page"]) for body in bodies]
            requested_pages.append(pages)
            return tuple(responses[page] for page in pages)

        mock_client.amc_client.request.side_effect = request_side_effect

        with patch("wikidot.module.site.user_parser") as mock_user_parser:
            mock_user_parser.return_value = self._parsed_user(site)

            changes = site.get_recent_changes(limit=2)

        assert [change.page_fullname for change in changes] == ["page-1", "page-2"]
        assert requested_pages == [[1], [2]]
