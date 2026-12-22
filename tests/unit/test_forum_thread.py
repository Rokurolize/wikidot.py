"""ForumThreadモジュールのユニットテスト"""

from __future__ import annotations

import re
from datetime import timezone
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock, call
from urllib.parse import urlparse

import pytest
from bs4 import BeautifulSoup

import wikidot.module.forum_thread as forum_thread_module
from wikidot.common import exceptions
from wikidot.module.client import Client
from wikidot.module.forum_post import ForumPostCollection
from wikidot.module.forum_thread import ForumThread, ForumThreadCollection
from wikidot.module.user import AbstractUser, User

if TYPE_CHECKING:
    from wikidot.module.forum_category import ForumCategory
    from wikidot.module.site import Site


def _client() -> Client:
    client: Any = object.__new__(Client)
    client.is_logged_in = False
    client.username = None
    client.me = None
    client.login_check = MagicMock()
    return client


def _thread_on_other_site(thread: ForumThread) -> ForumThread:
    from wikidot.module.site import Site

    other_site = Site(
        client=thread.site.client,
        id=654321,
        title="Other Site",
        unix_name="other-site",
        domain="other-site.wikidot.com",
        ssl_supported=True,
    )
    return ForumThread(
        site=other_site,
        id=3002,
        title=thread.title,
        description=thread.description,
        created_by=thread.created_by,
        created_at=thread.created_at,
        post_count=thread.post_count,
        category=None,
    )


def _category_on_other_site(category: ForumCategory) -> ForumCategory:
    from wikidot.module.forum_category import ForumCategory
    from wikidot.module.site import Site

    other_site = Site(
        client=category.site.client,
        id=654321,
        title="Other Site",
        unix_name="other-site",
        domain="other-site.wikidot.com",
        ssl_supported=True,
    )
    return ForumCategory(
        site=other_site,
        id=category.id,
        title=category.title,
        description=category.description,
        threads_count=category.threads_count,
        posts_count=category.posts_count,
    )


def _category_with_id(source_category: ForumCategory, category_id: int) -> ForumCategory:
    from wikidot.module.forum_category import ForumCategory

    return ForumCategory(
        site=source_category.site,
        id=category_id,
        title=f"Category {category_id}",
        description=source_category.description,
        threads_count=source_category.threads_count,
        posts_count=source_category.posts_count,
    )


def _mutate_retained_category_id(category: ForumCategory, category_id: object) -> None:
    category.id = cast(Any, category_id)


def _thread_with_id(source_thread: ForumThread, thread_id: int) -> ForumThread:
    return ForumThread(
        site=source_thread.site,
        id=thread_id,
        title=f"Thread {thread_id}",
        description=source_thread.description,
        created_by=source_thread.created_by,
        created_at=source_thread.created_at,
        post_count=source_thread.post_count,
        category=source_thread.category,
    )


def _mutate_retained_thread_id(thread: ForumThread, thread_id: object) -> None:
    thread.id = cast(Any, thread_id)


def _mutate_retained_user_id(user: AbstractUser, user_id: object) -> None:
    user.id = cast(Any, user_id)


# ============================================================
# ForumThreadCollectionテスト
# ============================================================


class TestForumThreadCollectionInit:
    """ForumThreadCollectionの初期化テスト"""

    def test_init_empty_without_site_exposes_none_site(self) -> None:
        """空で親サイトも未指定ならsiteはNoneとして公開する"""
        collection = ForumThreadCollection()

        assert collection.site is None
        assert len(collection) == 0

    def test_init_with_site_and_empty_threads(self, mock_site_no_http: Site) -> None:
        """サイトと空のスレッドリストで初期化できる"""
        collection = ForumThreadCollection(mock_site_no_http, [])
        assert collection.site == mock_site_no_http
        assert len(collection) == 0

    def test_init_with_site_and_threads(self, mock_site_no_http: Site, mock_forum_thread_no_http: ForumThread) -> None:
        """サイトとスレッドリストで初期化できる"""
        collection = ForumThreadCollection(mock_site_no_http, [mock_forum_thread_no_http])
        assert collection.site == mock_site_no_http
        assert len(collection) == 1

    def test_init_rejects_thread_from_different_site(
        self, mock_site_no_http: Site, mock_forum_thread_no_http: ForumThread
    ) -> None:
        """明示siteと異なるsiteのスレッドは保持しない"""
        other_thread = _thread_on_other_site(mock_forum_thread_no_http)

        with pytest.raises(ValueError, match="threads must belong to the collection site"):
            ForumThreadCollection(mock_site_no_http, [other_thread])

    def test_init_infers_site_from_threads(self, mock_forum_thread_no_http: ForumThread) -> None:
        """サイト未指定時はスレッドからサイトを推測する"""
        collection = ForumThreadCollection(threads=[mock_forum_thread_no_http])
        assert collection.site == mock_forum_thread_no_http.site
        assert len(collection) == 1

    def test_init_rejects_mixed_site_threads_when_site_is_inferred(
        self, mock_forum_thread_no_http: ForumThread
    ) -> None:
        """site未指定時も推測siteと異なるスレッドは保持しない"""
        other_thread = _thread_on_other_site(mock_forum_thread_no_http)

        with pytest.raises(ValueError, match="threads must belong to the collection site"):
            ForumThreadCollection(threads=[mock_forum_thread_no_http, other_thread])

    @pytest.mark.parametrize("threads", [True, False, "3001", ("3001",), 3001])
    def test_init_rejects_non_list_threads(self, mock_site_no_http: Site, threads: object) -> None:
        """スレッドコレクションの初期化はlistまたはNoneだけ受け付ける"""
        bad_threads: Any = threads

        with pytest.raises(ValueError, match="threads must be a list or None"):
            ForumThreadCollection(mock_site_no_http, bad_threads)

    @pytest.mark.parametrize("thread", [None, True, "3001", {"id": 3001}])
    def test_init_rejects_non_thread_entries(self, mock_site_no_http: Site, thread: object) -> None:
        """スレッドコレクションの初期化はForumThreadだけ受け付ける"""
        with pytest.raises(ValueError, match="threads list entries must be ForumThread"):
            ForumThreadCollection(mock_site_no_http, [thread])  # type: ignore[list-item]

    @pytest.mark.parametrize("site", [True, "test-site", {"unix_name": "test-site"}, object()])
    def test_init_rejects_malformed_sites(self, site: object) -> None:
        """明示されたsiteはSiteだけ受け付ける"""
        bad_site: Any = site

        with pytest.raises(ValueError, match="site must be a Site"):
            ForumThreadCollection(bad_site, threads=[])

    def test_find_existing(self, mock_site_no_http: Site, mock_forum_thread_no_http: ForumThread) -> None:
        """存在するスレッドをIDで検索できる"""
        collection = ForumThreadCollection(mock_site_no_http, [mock_forum_thread_no_http])
        found = collection.find(3001)
        assert found is not None
        assert found.id == 3001

    def test_find_skips_nonmatching_thread_before_match(
        self, mock_site_no_http: Site, mock_forum_thread_no_http: ForumThread
    ) -> None:
        first_thread = _thread_with_id(mock_forum_thread_no_http, 3000)
        target_thread = _thread_with_id(mock_forum_thread_no_http, 3001)
        collection = ForumThreadCollection(mock_site_no_http, [first_thread, target_thread])

        assert collection.find(3001) is target_thread

    def test_find_nonexistent(self, mock_site_no_http: Site) -> None:
        """存在しないスレッドを検索するとNoneを返す"""
        collection = ForumThreadCollection(mock_site_no_http, [])
        found = collection.find(9999)
        assert found is None

    def test_find_accepts_thread_with_zero_retained_id(
        self, mock_site_no_http: Site, mock_forum_thread_no_http: ForumThread
    ) -> None:
        thread = _thread_with_id(mock_forum_thread_no_http, 0)
        collection = ForumThreadCollection(mock_site_no_http, [thread])

        assert collection.find(0) is thread

    @pytest.mark.parametrize("bad_id", [None, True, "3001", 3001.0])
    def test_find_rejects_non_integer_ids(
        self, mock_site_no_http: Site, mock_forum_thread_no_http: ForumThread, bad_id: object
    ) -> None:
        """IDが整数でない場合は検索前に拒否する"""
        collection = ForumThreadCollection(mock_site_no_http, [mock_forum_thread_no_http])
        bad_find_id: Any = bad_id

        with pytest.raises(ValueError, match="id must be an integer"):
            collection.find(bad_find_id)

    @pytest.mark.parametrize(
        ("retained_thread_id", "lookup_id"),
        [
            (None, 3001),
            (True, 1),
            (False, 0),
            ("3001", 3001),
            (3001.0, 3001),
            ([], 3001),
        ],
    )
    def test_find_rejects_thread_with_malformed_retained_ids(
        self,
        mock_site_no_http: Site,
        mock_forum_thread_no_http: ForumThread,
        retained_thread_id: object,
        lookup_id: int,
    ) -> None:
        _mutate_retained_thread_id(mock_forum_thread_no_http, retained_thread_id)
        collection = ForumThreadCollection(mock_site_no_http, [mock_forum_thread_no_http])

        with pytest.raises(ValueError, match="thread_id must be an integer"):
            collection.find(lookup_id)

    def test_find_rejects_thread_with_negative_retained_id(
        self, mock_site_no_http: Site, mock_forum_thread_no_http: ForumThread
    ) -> None:
        _mutate_retained_thread_id(mock_forum_thread_no_http, -1)
        collection = ForumThreadCollection(mock_site_no_http, [mock_forum_thread_no_http])

        with pytest.raises(ValueError, match="thread_id must be non-negative"):
            collection.find(3001)

    def test_validate_forum_thread_rejects_non_thread(self) -> None:
        with pytest.raises(ValueError, match="thread must be a ForumThread"):
            forum_thread_module._validate_forum_thread(object())

    def test_user_onclick_value_falls_back_to_text_without_anchor(self) -> None:
        elem = BeautifulSoup('<span class="printuser">Broken User</span>', "lxml").select_one("span")
        assert elem is not None

        assert forum_thread_module._user_onclick_value(elem) == "Broken User"

    def test_user_onclick_value_falls_back_to_text_without_onclick(self) -> None:
        elem = BeautifulSoup('<span class="printuser"><a>Broken User</a></span>', "lxml").select_one("span")
        assert elem is not None

        assert forum_thread_module._user_onclick_value(elem) == "Broken User"

    def test_parse_thread_list_thread_id_rejects_missing_marker(self, mock_site_no_http: Site) -> None:
        with pytest.raises(exceptions.NoElementException, match="Thread ID is not found"):
            forum_thread_module._parse_thread_list_thread_id(mock_site_no_http, None, 1, None, "/forum/start")

    def test_parse_thread_list_thread_id_rejects_invalid_url_syntax(self, mock_site_no_http: Site) -> None:
        with pytest.raises(exceptions.NoElementException, match="Thread ID is malformed"):
            forum_thread_module._parse_thread_list_thread_id(
                mock_site_no_http,
                None,
                1,
                None,
                "http://[::1/forum/t-3001",
            )

    def test_parse_thread_list_thread_id_rejects_too_large_integer_segment(self, mock_site_no_http: Site) -> None:
        oversized_id = "9" * 5000

        with pytest.raises(exceptions.NoElementException) as exc_info:
            forum_thread_module._parse_thread_list_thread_id(
                mock_site_no_http,
                None,
                1,
                None,
                f"/forum/t-{oversized_id}",
            )

        message = str(exc_info.value)
        assert "Thread ID is malformed for site: test-site" in message
        assert "(row=1, field=id" in message
        assert oversized_id in message

    def test_parse_thread_detail_post_count_rejects_too_large_integer(self, mock_site_no_http: Site) -> None:
        oversized_count = "9" * 5000

        with pytest.raises(exceptions.NoElementException) as exc_info:
            forum_thread_module._parse_thread_detail_post_count(
                mock_site_no_http,
                3001,
                None,
                f"Number of posts: {oversized_count}",
            )

        message = str(exc_info.value)
        assert "Post count is malformed for site: test-site" in message
        assert "(thread=3001, field=posts" in message
        assert oversized_count in message

    def test_parse_thread_detail_thread_id_rejects_too_large_integer(self, mock_site_no_http: Site) -> None:
        oversized_id = "9" * 5000

        with pytest.raises(exceptions.NoElementException) as exc_info:
            forum_thread_module._parse_thread_detail_thread_id(mock_site_no_http, 3001, None, oversized_id)

        message = str(exc_info.value)
        assert "Forum thread detail ID is malformed for site: test-site" in message
        assert "(thread=3001, field=thread_id" in message
        assert oversized_id in message

    def test_parse_thread_list_pager_page_rejects_too_large_integer(
        self, mock_forum_category_no_http: ForumCategory
    ) -> None:
        oversized_page = "9" * 5000

        with pytest.raises(exceptions.NoElementException) as exc_info:
            ForumThreadCollection._parse_thread_list_pager_page(mock_forum_category_no_http, oversized_page)

        message = str(exc_info.value)
        assert "Forum thread list pager page is malformed for site: test-site, category: 1001, page: 1" in message
        assert oversized_page in message

    def test_description_text_from_block_skips_statistics_and_empty_children(self) -> None:
        html = BeautifulSoup(
            """
            <div class="description-block">
                Intro
                <span> detail </span>
                <div class="statistics">ignored</div>
            </div>
            """,
            "lxml",
        )
        block = html.select_one("div.description-block")
        statistics = html.select_one("div.statistics")
        assert block is not None
        assert statistics is not None

        assert ForumThreadCollection._description_text_from_block(block, statistics) == "Intro detail"

    def test_is_inside_thread_description_rejects_description_outside_name_cell(self) -> None:
        html = BeautifulSoup('<div class="description"><span class="pager">2</span></div>', "lxml")
        pager = html.select_one("span.pager")
        assert pager is not None

        assert ForumThreadCollection._is_inside_thread_description(pager) is False

    def test_thread_title_from_breadcrumbs_falls_back_to_text(self) -> None:
        breadcrumbs = BeautifulSoup(
            "<div><span>Forum &raquo; Category &raquo; Thread Title</span></div>", "lxml"
        ).select_one("div")
        assert breadcrumbs is not None

        assert ForumThreadCollection._thread_title_from_breadcrumbs(breadcrumbs) == "Thread Title"

    def test_thread_title_from_breadcrumbs_skips_empty_trailing_text(self) -> None:
        breadcrumbs = BeautifulSoup("<div>Forum &raquo; Category <span></span> &raquo; </div>", "lxml").select_one(
            "div"
        )
        assert breadcrumbs is not None

        assert ForumThreadCollection._thread_title_from_breadcrumbs(breadcrumbs) == "Forum » Category"

    def test_thread_title_from_breadcrumbs_skips_empty_trailing_node_before_title(self) -> None:
        breadcrumbs = BeautifulSoup(
            "<div><span>Forum</span> &raquo; Thread Title<span></span> \n </div>", "lxml"
        ).select_one("div")
        assert breadcrumbs is not None

        assert ForumThreadCollection._thread_title_from_breadcrumbs(breadcrumbs) == "Thread Title"

    def test_init_accepts_empty_posts_cache_without_collection_thread(
        self, mock_forum_thread_no_http: ForumThread
    ) -> None:
        posts = ForumPostCollection(thread=None, posts=[])

        thread = ForumThread(
            site=mock_forum_thread_no_http.site,
            id=mock_forum_thread_no_http.id,
            title=mock_forum_thread_no_http.title,
            description=mock_forum_thread_no_http.description,
            created_by=mock_forum_thread_no_http.created_by,
            created_at=mock_forum_thread_no_http.created_at,
            post_count=mock_forum_thread_no_http.post_count,
            category=mock_forum_thread_no_http.category,
            _posts=posts,
        )

        assert thread.posts is posts


class TestForumThreadCollectionParseListInCategory:
    """ForumThreadCollection._parse_list_in_categoryのテスト"""

    def test_parse_success(self, mock_site_no_http: Site, forum_threads_in_category: dict[str, Any]) -> None:
        """カテゴリ内スレッド一覧を正常にパースできる"""
        html = BeautifulSoup(forum_threads_in_category["body"], "lxml")
        collection = ForumThreadCollection._parse_list_in_category(mock_site_no_http, html)
        assert len(collection) == 2

    def test_parse_fields(self, mock_site_no_http: Site, forum_threads_in_category: dict[str, Any]) -> None:
        """スレッドの各フィールドが正しくパースされる"""
        html = BeautifulSoup(forum_threads_in_category["body"], "lxml")
        collection = ForumThreadCollection._parse_list_in_category(mock_site_no_http, html)

        # 1つ目のスレッドを検証
        thread = collection[0]
        assert thread.id == 3001
        assert thread.title == "Test Thread"
        assert thread.description == "Test thread description"
        assert thread.post_count == 5

        # 2つ目のスレッドを検証
        thread2 = collection[1]
        assert thread2.id == 3002
        assert thread2.title == "Another Thread"

    def test_parse_with_category(
        self,
        mock_site_no_http: Site,
        mock_forum_category_no_http: ForumCategory,
        forum_threads_in_category: dict[str, Any],
    ) -> None:
        """カテゴリを指定してパースできる"""
        html = BeautifulSoup(forum_threads_in_category["body"], "lxml")
        collection = ForumThreadCollection._parse_list_in_category(mock_site_no_http, html, mock_forum_category_no_http)
        assert collection[0].category == mock_forum_category_no_http

    def test_parse_ignores_description_metadata_markup(
        self, mock_site_no_http: Site, forum_threads_in_category: dict[str, Any]
    ) -> None:
        """スレッド説明内のユーザー・日時風マークアップを作成者情報として扱わない"""
        description_with_metadata = (
            '<div class="description">Test thread description '
            '<span class="printuser"><a href="http://www.wikidot.com/user:info/content-user" '
            'onclick="WIKIDOT.page.listeners.userInfo(99999); return false;">content_user</a></span> '
            '<span class="odate time_1700000500">17 Dec 2025</span></div>'
        )
        body = forum_threads_in_category["body"].replace(
            '<div class="description">Test thread description</div>',
            description_with_metadata,
            1,
        )
        html = BeautifulSoup(body, "lxml")

        collection = ForumThreadCollection._parse_list_in_category(mock_site_no_http, html)

        assert collection[0].created_by.name == "test_user"
        assert int(collection[0].created_at.replace(tzinfo=timezone.utc).timestamp()) == 1700000000

    def test_parse_list_skips_short_rows(
        self, mock_site_no_http: Site, forum_threads_in_category: dict[str, Any]
    ) -> None:
        body = forum_threads_in_category["body"].replace(
            '<tr class=""><td class="name"><div class="title"><a href="/forum/t-3001/test-thread">Test Thread</a></div>',
            '<tr><td>short row</td></tr><tr class=""><td class="name"><div class="title"><a href="/forum/t-3001/test-thread">Test Thread</a></div>',
            1,
        )
        html = BeautifulSoup(body, "lxml")

        collection = ForumThreadCollection._parse_list_in_category(mock_site_no_http, html)

        assert [thread.id for thread in collection] == [3001, 3002]

    @pytest.mark.parametrize(
        ("old_fragment", "new_fragment", "message"),
        [
            ('<td class="name">', "<td>", "Thread name element is not found"),
            ('<td class="started">', "<td>", "Thread started element is not found"),
            ('<td class="posts">5</td>', "<td>5</td>", "Posts count element is not found"),
            (
                '<div class="title"><a href="/forum/t-3001/test-thread">Test Thread</a></div>',
                '<div class="title"></div>',
                "Title element is not found",
            ),
            ('<a href="/forum/t-3001/test-thread">Test Thread</a>', "<a>Test Thread</a>", "Title href is not found"),
            ('<div class="description">Test thread description</div>', "", "Description element is not found"),
            (
                '<span class="printuser"><a href="http://www.wikidot.com/user:info/test-user" onclick="WIKIDOT.page.listeners.userInfo(12345); return false;">test_user</a></span>',
                "",
                "User element is not found",
            ),
            ('<span class="odate time_1700000000">17 Dec 2025</span>', "", "Odate element is not found"),
        ],
    )
    def test_parse_list_rejects_malformed_required_thread_elements(
        self,
        mock_site_no_http: Site,
        forum_threads_in_category: dict[str, Any],
        old_fragment: str,
        new_fragment: str,
        message: str,
    ) -> None:
        body = forum_threads_in_category["body"].replace(old_fragment, new_fragment, 1)
        html = BeautifulSoup(body, "lxml")

        with pytest.raises(exceptions.NoElementException, match=message):
            ForumThreadCollection._parse_list_in_category(mock_site_no_http, html)


class TestForumThreadCollectionParseThreadPage:
    """ForumThreadCollection._parse_thread_pageのテスト"""

    def test_parse_success(self, mock_site_no_http: Site, forum_thread_detail: dict[str, Any]) -> None:
        """スレッド詳細ページを正常にパースできる"""
        html = BeautifulSoup(forum_thread_detail["body"], "lxml")
        thread = ForumThreadCollection._parse_thread_page(mock_site_no_http, html)
        assert thread is not None
        assert thread.id == 3001

    def test_parse_fields(self, mock_site_no_http: Site, forum_thread_detail: dict[str, Any]) -> None:
        """スレッド詳細の各フィールドが正しくパースされる"""
        html = BeautifulSoup(forum_thread_detail["body"], "lxml")
        thread = ForumThreadCollection._parse_thread_page(mock_site_no_http, html)

        assert thread.id == 3001
        assert thread.title == "Test Thread Title"
        assert thread.description == "Test thread description"
        assert thread.post_count == 5

    def test_parse_empty_breadcrumb_title_raises(
        self, mock_site_no_http: Site, forum_thread_detail: dict[str, Any]
    ) -> None:
        """パンくずにタイトルがない場合NoElementException"""
        html = BeautifulSoup(forum_thread_detail["body"], "lxml")
        breadcrumb = html.select_one("div.forum-breadcrumbs")
        assert breadcrumb is not None
        breadcrumb.clear()

        with pytest.raises(exceptions.NoElementException, match="Thread title"):
            ForumThreadCollection._parse_thread_page(mock_site_no_http, html)

    @pytest.mark.parametrize(
        ("old_fragment", "new_fragment", "message"),
        [
            (
                '<div class="forum-breadcrumbs"><a href="/forum/start">Forum</a> / <a href="/forum/c-1001/test-category">Test Category</a> » Test Thread Title</div>',
                "",
                "Breadcrumbs element is not found",
            ),
            (
                '<div class="description-block">Test thread description<div class="statistics">',
                '<div class="missing-description-block">Test thread description<div class="statistics">',
                "Description block element is not found",
            ),
            ('<div class="statistics">Started by:', "<div>Started by:", "Statistics element is not found"),
            (
                '<span class="printuser"><a href="http://www.wikidot.com/user:info/test-user" onclick="WIKIDOT.page.listeners.userInfo(12345); return false;">test_user</a></span>',
                "",
                "User element is not found",
            ),
            ('<span class="odate time_1700000000">17 Dec 2025</span>', "", "Odate element is not found"),
            (
                '<div class="statistics">Started by: <span class="printuser"><a href="http://www.wikidot.com/user:info/test-user" onclick="WIKIDOT.page.listeners.userInfo(12345); return false;">test_user</a></span><br/>Date: <span class="odate time_1700000000">17 Dec 2025</span><br/>Number of posts: 5<br/><br/></div>',
                '<div class="statistics">Started by: <span class="printuser"><a href="http://www.wikidot.com/user:info/test-user" onclick="WIKIDOT.page.listeners.userInfo(12345); return false;">test_user</a></span><br/>Date: <span class="odate time_1700000000">17 Dec 2025</span><br/></div>',
                "Br tags are not enough",
            ),
            ("<br/>Date:", "Date:", "Post count is malformed"),
            ("Number of posts: 5<br/>", "<br/>", "Post count is malformed"),
            (
                '<script type="text/javascript">WIKIDOT.forumThreadId = 3001;</script>',
                '<script type="text/javascript" src="/thread.js"></script><script type="text/javascript">WIKIDOT.forumThreadId = 3001;</script>',
                "never-matches",
            ),
            (
                '<script type="text/javascript">WIKIDOT.forumThreadId = 3001;</script>',
                "",
                "Script element is not found",
            ),
        ],
    )
    def test_parse_thread_page_rejects_missing_required_elements(
        self,
        mock_site_no_http: Site,
        forum_thread_detail: dict[str, Any],
        old_fragment: str,
        new_fragment: str,
        message: str,
    ) -> None:
        body = forum_thread_detail["body"].replace(old_fragment, new_fragment, 1)
        html = BeautifulSoup(body, "lxml")

        if message == "never-matches":
            thread = ForumThreadCollection._parse_thread_page(mock_site_no_http, html)
            assert thread.id == 3001
        else:
            with pytest.raises(exceptions.NoElementException, match=message):
                ForumThreadCollection._parse_thread_page(mock_site_no_http, html)


class TestForumThreadCollectionAcquireAll:
    """ForumThreadCollection.acquire_all_in_categoryのテスト"""

    @pytest.mark.parametrize("category", [None, True, "1001", {"id": 1001}, object()])
    def test_acquire_all_rejects_malformed_category_before_fetch(self, category: object) -> None:
        """直接カテゴリ内スレッド取得のcategory引数はForumCategoryだけ受け付ける"""
        bad_category: Any = category

        with pytest.raises(ValueError, match="category must be a ForumCategory"):
            ForumThreadCollection.acquire_all_in_category(bad_category)

    def test_acquire_all_accepts_zero_retained_category_id(
        self, mock_forum_category_no_http: ForumCategory, forum_threads_in_category: dict[str, Any]
    ) -> None:
        """カテゴリ内スレッド取得は0 retained category IDを有効なIDとして送信する"""
        zero_category = _category_with_id(mock_forum_category_no_http, 0)
        body_with_pager = forum_threads_in_category["body"] + '<div class="pager"><a>1</a><a>2</a><a>next</a></div>'
        first_response = MagicMock()
        first_response.json.return_value = {"status": "ok", "body": body_with_pager}
        second_response = MagicMock()
        second_response.json.return_value = forum_threads_in_category
        zero_category.site.amc_request = MagicMock()
        zero_category.site.amc_request_with_retry = MagicMock(side_effect=[(first_response,), (second_response,)])

        collection = ForumThreadCollection.acquire_all_in_category(zero_category)

        assert zero_category._threads is collection
        assert len(collection) == 4
        assert all(thread.category == zero_category for thread in collection)
        zero_category.site.amc_request.assert_not_called()
        assert zero_category.site.amc_request_with_retry.call_args_list == [
            call(
                [
                    {
                        "p": 1,
                        "c": 0,
                        "moduleName": "forum/ForumViewCategoryModule",
                    }
                ]
            ),
            call(
                [
                    {
                        "p": 2,
                        "c": 0,
                        "moduleName": "forum/ForumViewCategoryModule",
                    }
                ]
            ),
        ]

    @pytest.mark.parametrize("retained_id", [None, True, False, "1001", 1001.0, []])
    def test_acquire_all_rejects_malformed_retained_category_ids_before_fetch(
        self, mock_forum_category_no_http: ForumCategory, retained_id: object
    ) -> None:
        """カテゴリ内スレッド取得は壊れたretained category IDを取得前に拒否する"""
        _mutate_retained_category_id(mock_forum_category_no_http, retained_id)
        mock_forum_category_no_http.site.amc_request = MagicMock()
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(return_value=(None,))

        with pytest.raises(ValueError, match="id must be an integer"):
            ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

        mock_forum_category_no_http.site.amc_request.assert_not_called()
        mock_forum_category_no_http.site.amc_request_with_retry.assert_not_called()
        assert mock_forum_category_no_http._threads is None

    def test_acquire_all_rejects_negative_retained_category_id_before_fetch(
        self, mock_forum_category_no_http: ForumCategory
    ) -> None:
        """カテゴリ内スレッド取得は負のretained category IDを取得前に拒否する"""
        _mutate_retained_category_id(mock_forum_category_no_http, -1)
        mock_forum_category_no_http.site.amc_request = MagicMock()
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(return_value=(None,))

        with pytest.raises(ValueError, match="id must be non-negative"):
            ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

        mock_forum_category_no_http.site.amc_request.assert_not_called()
        mock_forum_category_no_http.site.amc_request_with_retry.assert_not_called()
        assert mock_forum_category_no_http._threads is None

    @pytest.mark.parametrize("retained_id", [None, True, False, "1001", 1001.0, []])
    def test_acquire_all_rejects_malformed_cached_retained_category_ids_before_cache_return(
        self,
        mock_forum_category_no_http: ForumCategory,
        mock_forum_thread_no_http: ForumThread,
        retained_id: object,
    ) -> None:
        """カテゴリ内スレッド取得は壊れたretained category IDをcached返却前に拒否する"""
        cached_threads = ForumThreadCollection(mock_forum_category_no_http.site, [mock_forum_thread_no_http])
        mock_forum_category_no_http._threads = cached_threads
        _mutate_retained_category_id(mock_forum_category_no_http, retained_id)
        mock_forum_category_no_http.site.amc_request = MagicMock()
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock()

        with pytest.raises(ValueError, match="id must be an integer"):
            ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

        mock_forum_category_no_http.site.amc_request.assert_not_called()
        mock_forum_category_no_http.site.amc_request_with_retry.assert_not_called()
        assert mock_forum_category_no_http._threads is cached_threads

    def test_acquire_all_rejects_negative_cached_retained_category_id_before_cache_return(
        self, mock_forum_category_no_http: ForumCategory, mock_forum_thread_no_http: ForumThread
    ) -> None:
        """カテゴリ内スレッド取得は負のretained category IDをcached返却前に拒否する"""
        cached_threads = ForumThreadCollection(mock_forum_category_no_http.site, [mock_forum_thread_no_http])
        mock_forum_category_no_http._threads = cached_threads
        _mutate_retained_category_id(mock_forum_category_no_http, -1)
        mock_forum_category_no_http.site.amc_request = MagicMock()
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock()

        with pytest.raises(ValueError, match="id must be non-negative"):
            ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

        mock_forum_category_no_http.site.amc_request.assert_not_called()
        mock_forum_category_no_http.site.amc_request_with_retry.assert_not_called()
        assert mock_forum_category_no_http._threads is cached_threads

    def test_category_threads_retries_transient_first_page_failures(
        self, mock_forum_category_no_http: ForumCategory, forum_threads_in_category: dict[str, Any]
    ) -> None:
        """category.threadsは一時的なAMC失敗を再試行してスレッドを返す"""
        mock_response = MagicMock()
        mock_response.json.return_value = forum_threads_in_category
        amc_request = MagicMock(
            side_effect=[
                (RuntimeError("temporary failure"),),
                (mock_response,),
            ]
        )
        mock_forum_category_no_http.site.client.amc_client.request = amc_request

        collection = mock_forum_category_no_http.threads

        assert len(collection) == 2
        assert all(thread.category == mock_forum_category_no_http for thread in collection)
        assert amc_request.call_count == 2

    def test_acquire_all_single_page(
        self, mock_forum_category_no_http: ForumCategory, forum_threads_in_category: dict[str, Any]
    ) -> None:
        """単一ページのスレッド一覧を取得できる"""
        mock_response = MagicMock()
        mock_response.json.return_value = forum_threads_in_category
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        collection = ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)
        assert len(collection) == 2
        assert all(thread.category == mock_forum_category_no_http for thread in collection)

    def test_acquire_all_populates_category_threads_cache(
        self, mock_forum_category_no_http: ForumCategory, forum_threads_in_category: dict[str, Any]
    ) -> None:
        """直接取得したカテゴリ内スレッド一覧はcategory.threadsのキャッシュとして保持する"""
        mock_response = MagicMock()
        mock_response.json.return_value = forum_threads_in_category
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        collection = ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

        assert mock_forum_category_no_http._threads is collection
        assert mock_forum_category_no_http.threads is collection
        mock_forum_category_no_http.site.amc_request_with_retry.assert_called_once()

    def test_acquire_all_missing_first_page_response_body_includes_context(
        self, mock_forum_category_no_http: ForumCategory
    ) -> None:
        """カテゴリ内スレッド一覧の初回body欠落はsite/category/page付きで失敗する"""
        mock_response = MagicMock()
        mock_response.json.return_value = {}
        mock_forum_category_no_http.site.amc_request = MagicMock()
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        with pytest.raises(
            exceptions.NoElementException,
            match=r"Forum thread list response body is not found for site: test-site, category: 1001, page: 1",
        ):
            ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

        mock_forum_category_no_http.site.amc_request.assert_not_called()

    def test_acquire_all_raises_when_first_page_retry_is_exhausted(
        self, mock_forum_category_no_http: ForumCategory
    ) -> None:
        """カテゴリ内スレッド一覧の初回再試行が尽きた場合は明示的に失敗する"""
        mock_forum_category_no_http.site.amc_request = MagicMock()
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(return_value=(None,))

        with pytest.raises(
            exceptions.UnexpectedException,
            match=r"Cannot retrieve forum threads for site: test-site, category: 1001, page: 1",
        ):
            ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

        mock_forum_category_no_http.site.amc_request.assert_not_called()

    def test_acquire_all_malformed_first_page_response_body_type_includes_context(
        self, mock_forum_category_no_http: ForumCategory
    ) -> None:
        """カテゴリ内スレッド一覧の初回body型異常はsite/category/page/type付きで失敗する"""
        mock_response = MagicMock()
        mock_response.json.return_value = {"body": ["not-html"]}
        mock_forum_category_no_http.site.amc_request = MagicMock()
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        with pytest.raises(
            exceptions.NoElementException,
            match=(
                r"Forum thread list response body is malformed for site: test-site, category: 1001, page: 1 "
                r"\(field=body, expected=str, actual=list\)"
            ),
        ):
            ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

        mock_forum_category_no_http.site.amc_request.assert_not_called()

    def test_acquire_all_malformed_first_page_response_payload_type_includes_context(
        self, mock_forum_category_no_http: ForumCategory
    ) -> None:
        """カテゴリ内スレッド一覧の初回payload型異常はsite/category/page/type付きで失敗する"""
        mock_response = MagicMock()
        mock_response.json.return_value = ["not", "a", "mapping"]
        mock_forum_category_no_http.site.amc_request = MagicMock()
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        with pytest.raises(
            exceptions.NoElementException,
            match=(
                r"Forum thread list response payload is malformed for site: test-site, category: 1001, page: 1 "
                r"\(expected=dict, actual=list\)"
            ),
        ):
            ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

        assert mock_forum_category_no_http._threads is None
        mock_forum_category_no_http.site.amc_request.assert_not_called()

    def test_acquire_all_skips_cached_category_threads(
        self, mock_forum_category_no_http: ForumCategory, mock_forum_thread_no_http: ForumThread
    ) -> None:
        """取得済みcategory.threadsは再取得しない"""
        cached_threads = ForumThreadCollection(mock_forum_category_no_http.site, [mock_forum_thread_no_http])
        mock_forum_category_no_http.threads = cached_threads
        mock_forum_category_no_http.site.amc_request = MagicMock()
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(return_value=(None,))

        collection = ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

        assert collection is cached_threads
        mock_forum_category_no_http.site.amc_request.assert_not_called()
        mock_forum_category_no_http.site.amc_request_with_retry.assert_not_called()

    def test_reload_threads_bypasses_cached_category_threads(
        self,
        mock_forum_category_no_http: ForumCategory,
        mock_forum_thread_no_http: ForumThread,
        forum_threads_in_category: dict[str, Any],
    ) -> None:
        """reload_threadsは取得済みthreadsを再利用せず再取得する"""
        cached_threads = ForumThreadCollection(mock_forum_category_no_http.site, [mock_forum_thread_no_http])
        mock_forum_category_no_http.threads = cached_threads
        response = MagicMock()
        response.json.return_value = forum_threads_in_category
        mock_forum_category_no_http.site.amc_request = MagicMock()
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(return_value=(response,))

        collection = mock_forum_category_no_http.reload_threads()

        assert collection is not cached_threads
        assert mock_forum_category_no_http._threads is collection
        assert len(collection) == 2
        mock_forum_category_no_http.site.amc_request.assert_not_called()
        mock_forum_category_no_http.site.amc_request_with_retry.assert_called_once_with(
            [
                {
                    "p": 1,
                    "c": mock_forum_category_no_http.id,
                    "moduleName": "forum/ForumViewCategoryModule",
                }
            ]
        )

    def test_acquire_all_ignores_nested_thread_tables(
        self, mock_forum_category_no_http: ForumCategory, forum_threads_in_category: dict[str, Any]
    ) -> None:
        """スレッド説明内の入れ子テーブルを別スレッドとして扱わない"""
        nested_thread_table = (
            '<div class="description">Test thread description'
            '<table class="table"><tr class="head"><td>Thread</td><td>Started</td><td>Posts</td></tr>'
            '<tr><td class="name"><div class="title"><a href="/forum/t-9999/fake-thread">Fake Thread</a></div>'
            '<div class="description">Nested fake thread</div></td><td class="started">by: '
            '<span class="printuser"><a href="http://www.wikidot.com/user:info/fake-user" '
            'onclick="WIKIDOT.page.listeners.userInfo(99999); return false;">fake_user</a></span> '
            '<span class="odate time_1700000500">17 Dec 2025</span></td><td class="posts">999</td></tr>'
            "</table></div>"
        )
        body = forum_threads_in_category["body"].replace(
            '<div class="description">Test thread description</div>',
            nested_thread_table,
            1,
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok", "body": body}
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        collection = ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

        assert [thread.id for thread in collection] == [3001, 3002]
        assert collection[0].post_count == 5
        assert collection[1].post_count == 3

    def test_acquire_all_ignores_description_pager_markup(
        self, mock_forum_category_no_http: ForumCategory, forum_threads_in_category: dict[str, Any]
    ) -> None:
        """スレッド説明内のpager風マークアップをページネーションとして扱わない"""
        body_with_description_pager = forum_threads_in_category["body"].replace(
            '<div class="description">Test thread description</div>',
            ('<div class="description">Test thread description<div class="pager"><a>1</a><a>2</a></div></div>'),
            1,
        )
        first_response = MagicMock()
        first_response.json.return_value = {"status": "ok", "body": body_with_description_pager}
        second_response = MagicMock()
        second_response.json.return_value = forum_threads_in_category
        mock_forum_category_no_http.site.amc_request = MagicMock()
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(
            side_effect=[(first_response,), (second_response,)]
        )

        collection = ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

        assert len(collection) == 2
        mock_forum_category_no_http.site.amc_request.assert_not_called()
        mock_forum_category_no_http.site.amc_request_with_retry.assert_called_once()

    def test_acquire_all_preserves_description_text_spacing(
        self, mock_forum_category_no_http: ForumCategory, forum_threads_in_category: dict[str, Any]
    ) -> None:
        """スレッド一覧説明内の段落や装飾タグのテキストを連結しない"""
        body_with_formatted_description = forum_threads_in_category["body"].replace(
            '<div class="description">Test thread description</div>',
            '<div class="description"><p>First <span>part</span></p><p>Second part</p></div>',
            1,
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok", "body": body_with_formatted_description}
        mock_forum_category_no_http.site.amc_request = MagicMock()
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        collection = ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

        assert len(collection) == 2
        assert collection[0].description == "First part Second part"
        mock_forum_category_no_http.site.amc_request.assert_not_called()

    def test_acquire_all_preserves_title_text_spacing(
        self, mock_forum_category_no_http: ForumCategory, forum_threads_in_category: dict[str, Any]
    ) -> None:
        """スレッド一覧タイトル内の段落や装飾タグのテキストを連結しない"""
        body_with_formatted_title = forum_threads_in_category["body"].replace(
            '<div class="title"><a href="/forum/t-3001/test-thread">Test Thread</a></div>',
            '<div class="title"><a href="/forum/t-3001/test-thread"><p>First <span>part</span></p><p>Second part</p></a></div>',
            1,
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok", "body": body_with_formatted_title}
        mock_forum_category_no_http.site.amc_request = MagicMock()
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        collection = ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

        assert len(collection) == 2
        assert collection[0].title == "First part Second part"
        mock_forum_category_no_http.site.amc_request.assert_not_called()

    def test_acquire_all_malformed_thread_id_includes_category_context(
        self, mock_forum_category_no_http: ForumCategory, forum_threads_in_category: dict[str, Any]
    ) -> None:
        """スレッド一覧のhref内IDが壊れている場合はカテゴリ・ページ・行・値を含めて失敗する"""
        body_with_bad_thread_id = forum_threads_in_category["body"].replace(
            '<a href="/forum/t-3001/test-thread">Test Thread</a>',
            '<a href="/forum/t-3001-latest/test-thread">Test Thread</a>',
            1,
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok", "body": body_with_bad_thread_id}
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        with pytest.raises(
            exceptions.NoElementException,
            match=(
                r"Thread ID is malformed for site: test-site "
                r"\(category=1001, page=1, row=1, field=id, value=/forum/t-3001-latest/test-thread\)"
            ),
        ):
            ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

    def test_acquire_all_rejects_non_ascii_digit_thread_href_id(
        self, mock_forum_category_no_http: ForumCategory, forum_threads_in_category: dict[str, Any]
    ) -> None:
        """スレッドhref内IDが非ASCII数字の場合は正規化して採用しない"""
        fullwidth_thread_id = "\uff13\uff10\uff10\uff11"
        href = f"/forum/t-{fullwidth_thread_id}/test-thread"
        body = forum_threads_in_category["body"].replace(
            '<a href="/forum/t-3001/test-thread">Test Thread</a>',
            f'<a href="{href}">Test Thread</a>',
            1,
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok", "body": body}
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        with pytest.raises(
            exceptions.NoElementException,
            match=(
                r"Thread ID is malformed for site: test-site "
                rf"\(category=1001, page=1, row=1, field=id, value={re.escape(href)}\)"
            ),
        ):
            ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

    @pytest.mark.parametrize(
        "href",
        [
            "http://example.com/forum/t-3001/test-thread",
            "https://other-site.wikidot.com/forum/t-3001/test-thread",
            "http:forum/t-3001/test-thread",
            "javascript:/forum/t-3001/test-thread",
            "javascript:t-3001",
            "data:t-3001",
            "mailto:forum/t-3001/test-thread",
            "mailto:t-3001",
        ],
    )
    def test_acquire_all_rejects_malformed_thread_href_routes(
        self, mock_forum_category_no_http: ForumCategory, forum_threads_in_category: dict[str, Any], href: str
    ) -> None:
        """スレッドhrefが対象サイトのフォーラム経路でない場合は埋め込みIDを採用しない"""
        body = forum_threads_in_category["body"].replace(
            '<a href="/forum/t-3001/test-thread">Test Thread</a>',
            f'<a href="{href}">Test Thread</a>',
            1,
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok", "body": body}
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        with pytest.raises(
            exceptions.NoElementException,
            match=(
                r"Thread ID is malformed for site: test-site "
                rf"\(category=1001, page=1, row=1, field=id, value={re.escape(href)}\)"
            ),
        ):
            ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

    def test_acquire_all_preserves_same_site_absolute_thread_href(
        self, mock_forum_category_no_http: ForumCategory, forum_threads_in_category: dict[str, Any]
    ) -> None:
        """同一サイトの絶対URLスレッドhrefは既存どおりスレッドIDとして扱う"""
        body = forum_threads_in_category["body"].replace(
            '<a href="/forum/t-3001/test-thread">Test Thread</a>',
            '<a href="http://test-site.wikidot.com/forum/t-3001/test-thread?from=start#top">Test Thread</a>',
            1,
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok", "body": body}
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        collection = ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

        assert collection[0].id == 3001

    def test_acquire_all_missing_name_cell_class_includes_category_context(
        self, mock_forum_category_no_http: ForumCategory, forum_threads_in_category: dict[str, Any]
    ) -> None:
        """スレッド一覧の構造セル欠損はサイト・カテゴリ・行を含めて失敗する"""
        body_with_bad_name_cell = forum_threads_in_category["body"].replace(
            '<td class="name">', '<td class="wrong">', 1
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok", "body": body_with_bad_name_cell}
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        with pytest.raises(
            exceptions.NoElementException,
            match=r"Thread name element is not found for site: test-site \(category=1001, page=1, row=1, cells=4\)",
        ):
            ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

    def test_acquire_all_malformed_post_count_includes_category_context(
        self, mock_forum_category_no_http: ForumCategory, forum_threads_in_category: dict[str, Any]
    ) -> None:
        """スレッド一覧の投稿数が壊れている場合はサイト・カテゴリ・行・値を含めて失敗する"""
        body_with_bad_count = forum_threads_in_category["body"].replace(
            '<td class="posts">5</td>',
            '<td class="posts">not-a-number</td>',
            1,
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok", "body": body_with_bad_count}
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        with pytest.raises(
            exceptions.NoElementException,
            match=(
                r"Posts count is malformed for site: test-site "
                r"\(category=1001, page=1, row=1, field=posts, value=not-a-number\)"
            ),
        ):
            ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

    def test_acquire_all_rejects_non_ascii_digit_post_count(
        self, mock_forum_category_no_http: ForumCategory, forum_threads_in_category: dict[str, Any]
    ) -> None:
        """スレッド一覧の投稿数が非ASCII数字なら正規化して採用しない"""
        fullwidth_count = "\uff15"
        body_with_bad_count = forum_threads_in_category["body"].replace(
            '<td class="posts">5</td>',
            f'<td class="posts">{fullwidth_count}</td>',
            1,
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok", "body": body_with_bad_count}
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        with pytest.raises(
            exceptions.NoElementException,
            match=(
                r"Posts count is malformed for site: test-site "
                rf"\(category=1001, page=1, row=1, field=posts, value={re.escape(fullwidth_count)}\)"
            ),
        ):
            ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

    def test_acquire_all_oversized_post_count_raises_no_element_exception(
        self, mock_forum_category_no_http: ForumCategory, forum_threads_in_category: dict[str, Any]
    ) -> None:
        """過大な投稿数はraw ValueErrorではなくNoElementExceptionに変換する"""
        oversized_count = "9" * 5000
        body_with_bad_count = forum_threads_in_category["body"].replace(
            '<td class="posts">5</td>',
            f'<td class="posts">{oversized_count}</td>',
            1,
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok", "body": body_with_bad_count}
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        with pytest.raises(exceptions.NoElementException) as exc_info:
            ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

        assert "Posts count is malformed for site: test-site" in str(exc_info.value)
        assert "(category=1001, page=1, row=1, field=posts," in str(exc_info.value)

    def test_acquire_all_negative_post_count_includes_category_context(
        self, mock_forum_category_no_http: ForumCategory, forum_threads_in_category: dict[str, Any]
    ) -> None:
        """スレッド一覧の負の投稿数はサイト・カテゴリ・行・値を含めて失敗する"""
        body_with_negative_count = forum_threads_in_category["body"].replace(
            '<td class="posts">5</td>',
            '<td class="posts">-1</td>',
            1,
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok", "body": body_with_negative_count}
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        with pytest.raises(
            exceptions.NoElementException,
            match=(
                r"Posts count must be non-negative for site: test-site "
                r"\(category=1001, page=1, row=1, field=posts, value=-1\)"
            ),
        ):
            ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

    def test_acquire_all_malformed_user_includes_category_page_row_and_value_context(
        self, mock_forum_category_no_http: ForumCategory, forum_threads_in_category: dict[str, Any]
    ) -> None:
        """スレッド一覧の作成者IDが壊れている場合はカテゴリ・ページ・行・値を含めて失敗する"""
        body_with_bad_user = forum_threads_in_category["body"].replace(
            "WIKIDOT.page.listeners.userInfo(12345); return false;",
            "WIKIDOT.page.listeners.userInfo(latest); return false;",
            1,
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok", "body": body_with_bad_user}
        mock_forum_category_no_http.site.amc_request = MagicMock()
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        with pytest.raises(
            exceptions.NoElementException,
            match=(
                r"Forum thread list user is malformed for site: test-site "
                r"\(category=1001, page=1, row=1, field=created_by, "
                r"value=WIKIDOT\.page\.listeners\.userInfo\(latest\); return false;\)"
            ),
        ):
            ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

        mock_forum_category_no_http.site.amc_request.assert_not_called()

    def test_acquire_all_malformed_odate_includes_category_page_row_and_value_context(
        self, mock_forum_category_no_http: ForumCategory, forum_threads_in_category: dict[str, Any]
    ) -> None:
        """スレッド一覧の作成日時が壊れている場合はカテゴリ・ページ・行・値を含めて失敗する"""
        body_with_bad_odate = forum_threads_in_category["body"].replace(
            "odate time_1700000000",
            "odate time_latest",
            1,
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok", "body": body_with_bad_odate}
        mock_forum_category_no_http.site.amc_request = MagicMock()
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        with pytest.raises(
            exceptions.NoElementException,
            match=(
                r"Forum thread list created_at is malformed for site: test-site "
                r"\(category=1001, page=1, row=1, field=created_at, value=time_latest\)"
            ),
        ):
            ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

        mock_forum_category_no_http.site.amc_request.assert_not_called()

    def test_acquire_all_pagination(
        self, mock_forum_category_no_http: ForumCategory, forum_threads_in_category: dict[str, Any]
    ) -> None:
        """複数ページのスレッド一覧を取得できる（ページャーあり）"""
        # ページャー付きのレスポンスを作成
        body_with_pager = forum_threads_in_category["body"] + '<div class="pager"><a>1</a><a>2</a><a>next</a></div>'
        first_response = MagicMock()
        first_response.json.return_value = {"status": "ok", "body": body_with_pager}

        second_response = MagicMock()
        second_response.json.return_value = forum_threads_in_category

        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(
            side_effect=[(first_response,), (second_response,)]
        )

        collection = ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)
        # 最初のページで2件 + 2ページ目で2件 = 4件
        assert len(collection) == 4
        assert all(thread.category == mock_forum_category_no_http for thread in collection)

    def test_acquire_all_requests_thread_pages_in_bounded_batches(
        self,
        monkeypatch: pytest.MonkeyPatch,
        mock_forum_category_no_http: ForumCategory,
        forum_threads_in_category: dict[str, Any],
    ) -> None:
        """巨大categoryでも追加ページを有限batchごとに取得する"""
        monkeypatch.setattr("wikidot.module.forum_thread.FORUM_THREAD_PAGE_BATCH_SIZE", 1)
        body_with_pager = (
            forum_threads_in_category["body"] + '<div class="pager"><a>1</a><a>2</a><a>3</a><a>next</a></div>'
        )
        first_response = MagicMock()
        first_response.json.return_value = {"status": "ok", "body": body_with_pager}
        second_response = MagicMock()
        second_response.json.return_value = forum_threads_in_category
        third_response = MagicMock()
        third_response.json.return_value = forum_threads_in_category
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(
            side_effect=[(first_response,), (second_response,), (third_response,)]
        )

        collection = ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

        assert len(collection) == 6
        calls = mock_forum_category_no_http.site.amc_request_with_retry.call_args_list
        assert [body["p"] for body in calls[1].args[0]] == [2]
        assert [body["p"] for body in calls[2].args[0]] == [3]

    def test_acquire_all_ignores_non_numeric_pager_links(
        self, mock_forum_category_no_http: ForumCategory, forum_threads_in_category: dict[str, Any]
    ) -> None:
        """数値ページがないpagerでは単一ページとして扱う"""
        first_response = MagicMock()
        body_with_pager = forum_threads_in_category["body"] + '<div class="pager"><a>next</a></div>'
        first_response.json.return_value = {"status": "ok", "body": body_with_pager}

        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(return_value=(first_response,))

        collection = ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

        assert len(collection) == 2
        mock_forum_category_no_http.site.amc_request_with_retry.assert_called_once()

    def test_acquire_all_rejects_non_ascii_digit_pager_link(
        self, mock_forum_category_no_http: ForumCategory, forum_threads_in_category: dict[str, Any]
    ) -> None:
        """数字風だがASCIIではないpagerページ番号は文脈付きで失敗する"""
        fullwidth_page = "\uff12"
        first_response = MagicMock()
        body_with_pager = (
            forum_threads_in_category["body"] + f'<div class="pager"><a>1</a><a>{fullwidth_page}</a></div>'
        )
        first_response.json.return_value = {"status": "ok", "body": body_with_pager}
        mock_forum_category_no_http.site.amc_request = MagicMock()
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(return_value=(first_response,))

        with pytest.raises(
            exceptions.NoElementException,
            match=(
                r"Forum thread list pager page is malformed for site: test-site, category: 1001, page: 1 "
                rf"\(field=page, value={re.escape(fullwidth_page)}\)"
            ),
        ):
            ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

        mock_forum_category_no_http.site.amc_request.assert_not_called()
        mock_forum_category_no_http.site.amc_request_with_retry.assert_called_once()

    def test_parse_thread_list_pager_accepts_large_real_category_page(
        self, mock_forum_category_no_http: ForumCategory, forum_threads_in_category: dict[str, Any]
    ) -> None:
        """実サイトで観測した1000超の最終ページを正当なpagerとして扱う"""
        assert (
            ForumThreadCollection._parse_thread_list_pager_page(
                mock_forum_category_no_http,
                "2666",
            )
            == 2666
        )

    def test_acquire_all_raises_when_paginated_retry_is_exhausted(
        self, mock_forum_category_no_http: ForumCategory, forum_threads_in_category: dict[str, Any]
    ) -> None:
        """カテゴリ内スレッド一覧の追加ページ再試行が尽きた場合は明示的に失敗する"""
        body_with_pager = forum_threads_in_category["body"] + '<div class="pager"><a>1</a><a>2</a></div>'
        first_response = MagicMock()
        first_response.json.return_value = {"status": "ok", "body": body_with_pager}

        mock_forum_category_no_http.site.amc_request = MagicMock()
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(side_effect=[(first_response,), (None,)])

        with pytest.raises(
            exceptions.UnexpectedException,
            match=r"Cannot retrieve forum threads for site: test-site, category: 1001, page: 2",
        ):
            ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

        mock_forum_category_no_http.site.amc_request.assert_not_called()

    def test_acquire_all_missing_paginated_response_body_includes_context(
        self, mock_forum_category_no_http: ForumCategory, forum_threads_in_category: dict[str, Any]
    ) -> None:
        """カテゴリ内スレッド一覧の追加body欠落はsite/category/page付きで失敗する"""
        body_with_pager = forum_threads_in_category["body"] + '<div class="pager"><a>1</a><a>2</a></div>'
        first_response = MagicMock()
        first_response.json.return_value = {"status": "ok", "body": body_with_pager}
        second_response = MagicMock()
        second_response.json.return_value = {}
        mock_forum_category_no_http.site.amc_request = MagicMock()
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(
            side_effect=[(first_response,), (second_response,)]
        )

        with pytest.raises(
            exceptions.NoElementException,
            match=r"Forum thread list response body is not found for site: test-site, category: 1001, page: 2",
        ):
            ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

        mock_forum_category_no_http.site.amc_request.assert_not_called()

    def test_acquire_all_malformed_paginated_response_payload_type_includes_context(
        self, mock_forum_category_no_http: ForumCategory, forum_threads_in_category: dict[str, Any]
    ) -> None:
        """カテゴリ内スレッド一覧の追加payload型異常はsite/category/page/type付きで失敗する"""
        body_with_pager = forum_threads_in_category["body"] + '<div class="pager"><a>1</a><a>2</a></div>'
        first_response = MagicMock()
        first_response.json.return_value = {"status": "ok", "body": body_with_pager}
        second_response = MagicMock()
        second_response.json.return_value = ["not", "a", "mapping"]
        mock_forum_category_no_http.site.amc_request = MagicMock()
        mock_forum_category_no_http.site.amc_request_with_retry = MagicMock(
            side_effect=[(first_response,), (second_response,)]
        )

        with pytest.raises(
            exceptions.NoElementException,
            match=(
                r"Forum thread list response payload is malformed for site: test-site, category: 1001, page: 2 "
                r"\(expected=dict, actual=list\)"
            ),
        ):
            ForumThreadCollection.acquire_all_in_category(mock_forum_category_no_http)

        assert mock_forum_category_no_http._threads is None
        mock_forum_category_no_http.site.amc_request.assert_not_called()


class TestForumThreadCollectionAcquireFromIds:
    """ForumThreadCollection.acquire_from_thread_idsのテスト"""

    def test_site_get_threads_empty_input_skips_fetch(self, mock_site_no_http: Site) -> None:
        """空のスレッドIDリストはAMC取得なしで空コレクションを返す"""
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock()

        collection = mock_site_no_http.get_threads([])

        assert isinstance(collection, ForumThreadCollection)
        assert collection.site == mock_site_no_http
        assert len(collection) == 0
        mock_site_no_http.amc_request.assert_not_called()
        mock_site_no_http.amc_request_with_retry.assert_not_called()

    def test_site_get_threads_rejects_non_list_thread_ids_before_fetch(self, mock_site_no_http: Site) -> None:
        """リストでないスレッドID入力はAMC取得前に拒否する"""
        thread_ids: Any = "3001"
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock()

        with pytest.raises(ValueError, match="thread_ids must be a list"):
            mock_site_no_http.get_threads(thread_ids)

        mock_site_no_http.amc_request.assert_not_called()
        mock_site_no_http.amc_request_with_retry.assert_not_called()

    @pytest.mark.parametrize("thread_ids", [[None], [True], ["3001"], [3001.5]])
    def test_acquire_from_ids_rejects_non_integer_thread_id_entries_before_fetch(
        self, mock_site_no_http: Site, thread_ids: list[Any]
    ) -> None:
        """スレッドIDリスト内の非整数値はAMC取得前に拒否する"""
        bad_thread_ids: Any = thread_ids
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock()

        with pytest.raises(ValueError, match="thread_ids list entries must be integers"):
            ForumThreadCollection.acquire_from_thread_ids(mock_site_no_http, bad_thread_ids)

        mock_site_no_http.amc_request.assert_not_called()
        mock_site_no_http.amc_request_with_retry.assert_not_called()

    @pytest.mark.parametrize("thread_ids", [[-1], [-100]])
    def test_acquire_from_ids_rejects_negative_thread_id_entries_before_fetch(
        self, mock_site_no_http: Site, thread_ids: list[int]
    ) -> None:
        """スレッドIDリスト内の負数はAMC取得前に拒否する"""
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock()

        with pytest.raises(ValueError, match="thread_ids list entries must be non-negative"):
            ForumThreadCollection.acquire_from_thread_ids(mock_site_no_http, thread_ids)

        mock_site_no_http.amc_request.assert_not_called()
        mock_site_no_http.amc_request_with_retry.assert_not_called()

    @pytest.mark.parametrize("site", [None, True, "test-site", {"unix_name": "test-site"}, object()])
    def test_acquire_from_ids_rejects_malformed_site_before_fetch(self, site: object) -> None:
        """直接スレッド詳細取得のsite引数はSiteだけ受け付ける"""
        bad_site: Any = site

        with pytest.raises(ValueError, match="site must be a Site"):
            ForumThreadCollection.acquire_from_thread_ids(bad_site, [3001])

    def test_acquire_from_ids_success(self, mock_site_no_http: Site, forum_thread_detail: dict[str, Any]) -> None:
        """スレッドIDからスレッド情報を取得できる"""
        mock_response = MagicMock()
        mock_response.json.return_value = forum_thread_detail
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        collection = ForumThreadCollection.acquire_from_thread_ids(mock_site_no_http, [3001])
        assert len(collection) == 1
        assert collection[0].id == 3001
        mock_site_no_http.amc_request.assert_not_called()

    def test_acquire_from_ids_accepts_zero_thread_id(
        self, mock_site_no_http: Site, forum_thread_detail: dict[str, Any]
    ) -> None:
        """ゼロのスレッドIDは直接取得入力として保持できる"""
        body = forum_thread_detail["body"].replace("WIKIDOT.forumThreadId = 3001;", "WIKIDOT.forumThreadId = 0;", 1)
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok", "body": body}
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        collection = ForumThreadCollection.acquire_from_thread_ids(mock_site_no_http, [0])

        assert len(collection) == 1
        assert collection[0].id == 0

    def test_acquire_from_ids_skips_nonmatching_script_before_thread_id(
        self, mock_site_no_http: Site, forum_thread_detail: dict[str, Any]
    ) -> None:
        body = forum_thread_detail["body"].replace(
            '<script type="text/javascript">WIKIDOT.forumThreadId = 3001;</script>',
            '<script type="text/javascript">var unrelated = true;</script>'
            '<script type="text/javascript">WIKIDOT.forumThreadId = 3001;</script>',
            1,
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok", "body": body}
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        collection = ForumThreadCollection.acquire_from_thread_ids(mock_site_no_http, [3001])

        assert len(collection) == 1
        assert collection[0].id == 3001
        mock_site_no_http.amc_request.assert_not_called()
        mock_site_no_http.amc_request_with_retry.assert_called_once_with(
            [{"t": 3001, "moduleName": "forum/ForumViewThreadModule"}]
        )

    def test_acquire_from_ids_ignores_description_statistics_markup(
        self, mock_site_no_http: Site, forum_thread_detail: dict[str, Any]
    ) -> None:
        """スレッド説明内のstatistics風マークアップを詳細メタデータとして扱わない"""
        fake_statistics = (
            "Test thread description"
            '<div class="statistics">Started by: '
            '<span class="printuser"><a href="http://www.wikidot.com/user:info/content-user" '
            'onclick="WIKIDOT.page.listeners.userInfo(99999); return false;">content_user</a></span><br/>'
            'Date: <span class="odate time_1700000500">17 Dec 2025</span><br/>'
            "Number of posts: 999<br/><br/></div>"
        )
        body = forum_thread_detail["body"].replace("Test thread description", fake_statistics, 1)
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok", "body": body}
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        collection = ForumThreadCollection.acquire_from_thread_ids(mock_site_no_http, [3001])

        assert len(collection) == 1
        assert collection[0].created_by.name == "test_user"
        assert int(collection[0].created_at.replace(tzinfo=timezone.utc).timestamp()) == 1700000000
        assert collection[0].post_count == 5
        mock_site_no_http.amc_request.assert_not_called()

    def test_acquire_from_ids_preserves_formatted_description_text(
        self, mock_site_no_http: Site, forum_thread_detail: dict[str, Any]
    ) -> None:
        """スレッド説明内の装飾タグのテキストを欠落させない"""
        body = forum_thread_detail["body"].replace(
            "Test thread description",
            'Test <span class="wiki-formatting">thread</span> description',
            1,
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok", "body": body}
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        collection = ForumThreadCollection.acquire_from_thread_ids(mock_site_no_http, [3001])

        assert len(collection) == 1
        assert collection[0].description == "Test thread description"
        assert collection[0].created_by.name == "test_user"
        assert collection[0].post_count == 5
        mock_site_no_http.amc_request.assert_not_called()

    def test_acquire_from_ids_preserves_breadcrumb_title_separator(
        self, mock_site_no_http: Site, forum_thread_detail: dict[str, Any]
    ) -> None:
        """スレッド名内のパンくず区切り文字をタイトルとして保持する"""
        body = forum_thread_detail["body"].replace("Test Thread Title", "Alpha » Beta", 1)
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok", "body": body}
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        collection = ForumThreadCollection.acquire_from_thread_ids(mock_site_no_http, [3001])

        assert len(collection) == 1
        assert collection[0].title == "Alpha » Beta"
        assert collection[0].id == 3001
        mock_site_no_http.amc_request.assert_not_called()

    def test_acquire_from_ids_missing_description_block_includes_thread_context(
        self, mock_site_no_http: Site, forum_thread_detail: dict[str, Any]
    ) -> None:
        """スレッド詳細の構造欠損はサイト・要求スレッドIDを含めて失敗する"""
        body = forum_thread_detail["body"].replace('<div class="description-block">', '<div class="wrong-block">', 1)
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok", "body": body}
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        with pytest.raises(
            exceptions.NoElementException,
            match=r"Description block element is not found for site: test-site \(thread=3001\)",
        ):
            ForumThreadCollection.acquire_from_thread_ids(mock_site_no_http, [3001])

        mock_site_no_http.amc_request.assert_not_called()

    def test_acquire_from_ids_malformed_post_count_includes_thread_and_value_context(
        self, mock_site_no_http: Site, forum_thread_detail: dict[str, Any]
    ) -> None:
        """スレッド詳細の投稿数が壊れている場合はsite/thread/field/value文脈付きで失敗する"""
        body = forum_thread_detail["body"].replace("Number of posts: 5", "Number of posts: not-a-number", 1)
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok", "body": body}
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        with pytest.raises(
            exceptions.NoElementException,
            match=(
                r"Post count is malformed for site: test-site "
                r"\(thread=3001, field=posts, value=Number of posts: not-a-number\)"
            ),
        ):
            ForumThreadCollection.acquire_from_thread_ids(mock_site_no_http, [3001])

        mock_site_no_http.amc_request.assert_not_called()

    def test_acquire_from_ids_rejects_malformed_post_count_with_embedded_digits(
        self, mock_site_no_http: Site, forum_thread_detail: dict[str, Any]
    ) -> None:
        """スレッド詳細の投稿数に余分な数字入りテキストがあればNoElementException"""
        body = forum_thread_detail["body"].replace("Number of posts: 5", "Number of posts: 5 latest", 1)
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok", "body": body}
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        with pytest.raises(
            exceptions.NoElementException,
            match=(
                r"Post count is malformed for site: test-site "
                r"\(thread=3001, field=posts, value=Number of posts: 5 latest\)"
            ),
        ):
            ForumThreadCollection.acquire_from_thread_ids(mock_site_no_http, [3001])

        mock_site_no_http.amc_request.assert_not_called()

    def test_acquire_from_ids_rejects_non_ascii_digit_post_count(
        self, mock_site_no_http: Site, forum_thread_detail: dict[str, Any]
    ) -> None:
        """スレッド詳細の投稿数が非ASCII数字ならNoElementException"""
        fullwidth_count = "\uff15"
        value = f"Number of posts: {fullwidth_count}"
        body = forum_thread_detail["body"].replace("Number of posts: 5", value, 1)
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok", "body": body}
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        with pytest.raises(
            exceptions.NoElementException,
            match=(
                r"Post count is malformed for site: test-site "
                rf"\(thread=3001, field=posts, value={re.escape(value)}\)"
            ),
        ):
            ForumThreadCollection.acquire_from_thread_ids(mock_site_no_http, [3001])

        mock_site_no_http.amc_request.assert_not_called()

    def test_acquire_from_ids_negative_post_count_includes_thread_and_value_context(
        self, mock_site_no_http: Site, forum_thread_detail: dict[str, Any]
    ) -> None:
        """スレッド詳細の負の投稿数はsite/thread/field/value文脈付きで失敗する"""
        body = forum_thread_detail["body"].replace("Number of posts: 5", "Number of posts: -1", 1)
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok", "body": body}
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        with pytest.raises(
            exceptions.NoElementException,
            match=(
                r"Post count must be non-negative for site: test-site "
                r"\(thread=3001, field=posts, value=Number of posts: -1\)"
            ),
        ):
            ForumThreadCollection.acquire_from_thread_ids(mock_site_no_http, [3001])

        mock_site_no_http.amc_request.assert_not_called()

    def test_acquire_from_ids_malformed_script_thread_id_includes_thread_and_value_context(
        self, mock_site_no_http: Site, forum_thread_detail: dict[str, Any]
    ) -> None:
        """スレッド詳細のscript内IDが壊れている場合はsite/thread/field/value文脈付きで失敗する"""
        body = forum_thread_detail["body"].replace(
            "WIKIDOT.forumThreadId = 3001;", "WIKIDOT.forumThreadId = latest;", 1
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok", "body": body}
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        with pytest.raises(
            exceptions.NoElementException,
            match=(
                r"Forum thread detail ID is malformed for site: test-site "
                r"\(thread=3001, field=thread_id, value=latest\)"
            ),
        ):
            ForumThreadCollection.acquire_from_thread_ids(mock_site_no_http, [3001])

        mock_site_no_http.amc_request.assert_not_called()

    def test_acquire_from_ids_rejects_non_ascii_digit_script_thread_id(
        self, mock_site_no_http: Site, forum_thread_detail: dict[str, Any]
    ) -> None:
        """スレッド詳細script内IDはUnicode数字を通常IDへ正規化しない"""
        fullwidth_thread_id = "\uff13\uff10\uff10\uff11"
        body = forum_thread_detail["body"].replace(
            "WIKIDOT.forumThreadId = 3001;", f"WIKIDOT.forumThreadId = {fullwidth_thread_id};", 1
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok", "body": body}
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        with pytest.raises(
            exceptions.NoElementException,
            match=(
                r"Forum thread detail ID is malformed for site: test-site "
                rf"\(thread=3001, field=thread_id, value={fullwidth_thread_id}\)"
            ),
        ):
            ForumThreadCollection.acquire_from_thread_ids(mock_site_no_http, [3001])

        mock_site_no_http.amc_request.assert_not_called()

    def test_acquire_from_ids_malformed_user_includes_thread_and_value_context(
        self, mock_site_no_http: Site, forum_thread_detail: dict[str, Any]
    ) -> None:
        """スレッド詳細の作成者IDが壊れている場合はsite/thread/field/value文脈付きで失敗する"""
        body = forum_thread_detail["body"].replace(
            "WIKIDOT.page.listeners.userInfo(12345); return false;",
            "WIKIDOT.page.listeners.userInfo(latest); return false;",
            1,
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok", "body": body}
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        with pytest.raises(
            exceptions.NoElementException,
            match=(
                r"Forum thread detail user is malformed for site: test-site "
                r"\(thread=3001, field=created_by, "
                r"value=WIKIDOT\.page\.listeners\.userInfo\(latest\); return false;\)"
            ),
        ):
            ForumThreadCollection.acquire_from_thread_ids(mock_site_no_http, [3001])

        mock_site_no_http.amc_request.assert_not_called()

    def test_acquire_from_ids_malformed_odate_includes_thread_and_value_context(
        self, mock_site_no_http: Site, forum_thread_detail: dict[str, Any]
    ) -> None:
        """スレッド詳細の作成日時が壊れている場合はsite/thread/field/value文脈付きで失敗する"""
        body = forum_thread_detail["body"].replace(
            "odate time_1700000000",
            "odate time_latest",
            1,
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok", "body": body}
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        with pytest.raises(
            exceptions.NoElementException,
            match=(
                r"Forum thread detail created_at is malformed for site: test-site "
                r"\(thread=3001, field=created_at, value=time_latest\)"
            ),
        ):
            ForumThreadCollection.acquire_from_thread_ids(mock_site_no_http, [3001])

        mock_site_no_http.amc_request.assert_not_called()

    def test_acquire_from_ids_missing_response_body_includes_thread_context(self, mock_site_no_http: Site) -> None:
        """スレッド詳細のbody欠落はsite/thread付きで失敗する"""
        mock_response = MagicMock()
        mock_response.json.return_value = {}
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        with pytest.raises(
            exceptions.NoElementException,
            match=r"Forum thread detail response body is not found for site: test-site, thread: 3001",
        ):
            ForumThreadCollection.acquire_from_thread_ids(mock_site_no_http, [3001])

        mock_site_no_http.amc_request.assert_not_called()

    def test_acquire_from_ids_malformed_response_body_type_includes_thread_context(
        self, mock_site_no_http: Site
    ) -> None:
        """スレッド詳細のbody型異常はsite/thread/type付きで失敗する"""
        mock_response = MagicMock()
        mock_response.json.return_value = {"body": ["not-html"]}
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        with pytest.raises(
            exceptions.NoElementException,
            match=(
                r"Forum thread detail response body is malformed for site: test-site, thread: 3001 "
                r"\(field=body, expected=str, actual=list\)"
            ),
        ):
            ForumThreadCollection.acquire_from_thread_ids(mock_site_no_http, [3001])

        mock_site_no_http.amc_request.assert_not_called()

    def test_acquire_from_ids_malformed_response_payload_type_includes_thread_context(
        self, mock_site_no_http: Site
    ) -> None:
        """スレッド詳細のpayload型異常はsite/thread/type付きで失敗する"""
        mock_response = MagicMock()
        mock_response.json.return_value = ["not", "a", "mapping"]
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        with pytest.raises(
            exceptions.NoElementException,
            match=(
                r"Forum thread detail response payload is malformed for site: test-site, thread: 3001 "
                r"\(expected=dict, actual=list\)"
            ),
        ):
            ForumThreadCollection.acquire_from_thread_ids(mock_site_no_http, [3001])

        mock_site_no_http.amc_request.assert_not_called()

    def test_site_get_threads_retries_transient_fetch_failures(
        self, mock_site_no_http: Site, forum_thread_detail: dict[str, Any]
    ) -> None:
        """サイトのスレッド取得が一時的なAMC失敗をリトライする"""
        mock_response = MagicMock()
        mock_response.json.return_value = forum_thread_detail
        amc_request = MagicMock(side_effect=[(RuntimeError("temporary failure"),), (mock_response,)])
        mock_site_no_http.client.amc_client.request = amc_request

        collection = mock_site_no_http.get_threads([3001])

        assert len(collection) == 1
        assert collection[0].id == 3001
        assert amc_request.call_count == 2

    def test_acquire_from_ids_deduplicates_duplicate_thread_ids(
        self, mock_site_no_http: Site, forum_thread_detail: dict[str, Any]
    ) -> None:
        """重複スレッドIDは詳細取得を1回だけ行い、返却順は入力どおりに保つ"""
        mock_response = MagicMock()
        mock_response.json.return_value = forum_thread_detail
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(return_value=(mock_response,))

        collection = ForumThreadCollection.acquire_from_thread_ids(mock_site_no_http, [3001, 3001])

        assert [thread.id for thread in collection] == [3001, 3001]
        assert mock_site_no_http.amc_request_with_retry.call_args.args[0] == [
            {"t": 3001, "moduleName": "forum/ForumViewThreadModule"}
        ]
        mock_site_no_http.amc_request.assert_not_called()

    def test_acquire_from_ids_raises_when_retry_is_exhausted(self, mock_site_no_http: Site) -> None:
        """スレッド詳細取得のリトライが尽きた場合は明示的に例外を出す"""
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(return_value=(None,))

        with pytest.raises(
            exceptions.UnexpectedException,
            match="Cannot retrieve forum thread for site: test-site, thread: 3001",
        ):
            ForumThreadCollection.acquire_from_thread_ids(mock_site_no_http, [3001])

        mock_site_no_http.amc_request.assert_not_called()


# ============================================================
# ForumThreadテスト
# ============================================================


class TestForumThreadBasic:
    """ForumThreadの基本テスト"""

    @pytest.mark.parametrize("site", [None, True, "test-site", {"unix_name": "test-site"}, object()])
    def test_init_rejects_malformed_sites(
        self,
        mock_forum_thread_no_http: ForumThread,
        site: object,
    ) -> None:
        """スレッドの親サイトはSiteだけ受け付ける"""
        bad_site: Any = site

        with pytest.raises(ValueError, match="site must be a Site"):
            ForumThread(
                site=bad_site,
                id=mock_forum_thread_no_http.id,
                title=mock_forum_thread_no_http.title,
                description=mock_forum_thread_no_http.description,
                created_by=mock_forum_thread_no_http.created_by,
                created_at=mock_forum_thread_no_http.created_at,
                post_count=mock_forum_thread_no_http.post_count,
                category=mock_forum_thread_no_http.category,
            )

    @pytest.mark.parametrize("thread_id", [None, True, "3001", 3001.0])
    def test_init_rejects_non_integer_thread_id(
        self,
        mock_forum_thread_no_http: ForumThread,
        thread_id: object,
    ) -> None:
        """スレッド初期化は整数以外のIDを拒否する"""
        bad_thread_id: Any = thread_id

        with pytest.raises(ValueError, match="thread_id must be an integer"):
            ForumThread(
                site=mock_forum_thread_no_http.site,
                id=bad_thread_id,
                title=mock_forum_thread_no_http.title,
                description=mock_forum_thread_no_http.description,
                created_by=mock_forum_thread_no_http.created_by,
                created_at=mock_forum_thread_no_http.created_at,
                post_count=mock_forum_thread_no_http.post_count,
                category=mock_forum_thread_no_http.category,
            )

    @pytest.mark.parametrize("thread_id", [-1, -100])
    def test_init_rejects_negative_thread_id(
        self,
        mock_forum_thread_no_http: ForumThread,
        thread_id: int,
    ) -> None:
        """スレッド初期化は負のIDを拒否する"""
        with pytest.raises(ValueError, match="thread_id must be non-negative"):
            ForumThread(
                site=mock_forum_thread_no_http.site,
                id=thread_id,
                title=mock_forum_thread_no_http.title,
                description=mock_forum_thread_no_http.description,
                created_by=mock_forum_thread_no_http.created_by,
                created_at=mock_forum_thread_no_http.created_at,
                post_count=mock_forum_thread_no_http.post_count,
                category=mock_forum_thread_no_http.category,
            )

    def test_init_accepts_zero_thread_id(self, mock_forum_thread_no_http: ForumThread) -> None:
        """スレッド初期化はゼロのIDを保持できる"""
        thread = ForumThread(
            site=mock_forum_thread_no_http.site,
            id=0,
            title=mock_forum_thread_no_http.title,
            description=mock_forum_thread_no_http.description,
            created_by=mock_forum_thread_no_http.created_by,
            created_at=mock_forum_thread_no_http.created_at,
            post_count=mock_forum_thread_no_http.post_count,
            category=mock_forum_thread_no_http.category,
        )

        assert thread.id == 0

    @pytest.mark.parametrize("title", [None, True, 3001, ["Test Thread"]])
    def test_init_rejects_non_string_title(
        self,
        mock_forum_thread_no_http: ForumThread,
        title: object,
    ) -> None:
        """文字列以外のスレッドタイトルを拒否する"""
        bad_title: Any = title

        with pytest.raises(ValueError, match="title must be a string"):
            ForumThread(
                site=mock_forum_thread_no_http.site,
                id=mock_forum_thread_no_http.id,
                title=bad_title,
                description=mock_forum_thread_no_http.description,
                created_by=mock_forum_thread_no_http.created_by,
                created_at=mock_forum_thread_no_http.created_at,
                post_count=mock_forum_thread_no_http.post_count,
                category=mock_forum_thread_no_http.category,
            )

    @pytest.mark.parametrize("description", [None, True, 3001, ["Test thread description"]])
    def test_init_rejects_non_string_description(
        self,
        mock_forum_thread_no_http: ForumThread,
        description: object,
    ) -> None:
        """文字列以外のスレッド説明を拒否する"""
        bad_description: Any = description

        with pytest.raises(ValueError, match="description must be a string"):
            ForumThread(
                site=mock_forum_thread_no_http.site,
                id=mock_forum_thread_no_http.id,
                title=mock_forum_thread_no_http.title,
                description=bad_description,
                created_by=mock_forum_thread_no_http.created_by,
                created_at=mock_forum_thread_no_http.created_at,
                post_count=mock_forum_thread_no_http.post_count,
                category=mock_forum_thread_no_http.category,
            )

    @pytest.mark.parametrize("post_count", [None, True, "5", 5.0])
    def test_init_rejects_non_integer_post_count(
        self,
        mock_forum_thread_no_http: ForumThread,
        post_count: object,
    ) -> None:
        """整数以外のスレッド投稿数を拒否する"""
        bad_post_count: Any = post_count

        with pytest.raises(ValueError, match="post_count must be an integer"):
            ForumThread(
                site=mock_forum_thread_no_http.site,
                id=mock_forum_thread_no_http.id,
                title=mock_forum_thread_no_http.title,
                description=mock_forum_thread_no_http.description,
                created_by=mock_forum_thread_no_http.created_by,
                created_at=mock_forum_thread_no_http.created_at,
                post_count=bad_post_count,
                category=mock_forum_thread_no_http.category,
            )

    def test_init_rejects_negative_post_count(self, mock_forum_thread_no_http: ForumThread) -> None:
        """負のスレッド投稿数を拒否する"""
        with pytest.raises(ValueError, match="post_count must be non-negative"):
            ForumThread(
                site=mock_forum_thread_no_http.site,
                id=mock_forum_thread_no_http.id,
                title=mock_forum_thread_no_http.title,
                description=mock_forum_thread_no_http.description,
                created_by=mock_forum_thread_no_http.created_by,
                created_at=mock_forum_thread_no_http.created_at,
                post_count=-1,
                category=mock_forum_thread_no_http.category,
            )

    def test_init_accepts_zero_post_count(self, mock_forum_thread_no_http: ForumThread) -> None:
        """投稿数0は有効なスレッド投稿数として扱う"""
        thread = ForumThread(
            site=mock_forum_thread_no_http.site,
            id=mock_forum_thread_no_http.id,
            title=mock_forum_thread_no_http.title,
            description=mock_forum_thread_no_http.description,
            created_by=mock_forum_thread_no_http.created_by,
            created_at=mock_forum_thread_no_http.created_at,
            post_count=0,
            category=mock_forum_thread_no_http.category,
        )

        assert thread.post_count == 0

    @pytest.mark.parametrize("created_by", [None, True, 3001, "test_user", {"id": 12345}])
    def test_init_rejects_malformed_created_by(
        self,
        mock_forum_thread_no_http: ForumThread,
        created_by: object,
    ) -> None:
        """スレッド作成者はAbstractUserだけ受け付ける"""
        bad_created_by: Any = created_by

        with pytest.raises(ValueError, match="created_by must be an AbstractUser"):
            ForumThread(
                site=mock_forum_thread_no_http.site,
                id=mock_forum_thread_no_http.id,
                title=mock_forum_thread_no_http.title,
                description=mock_forum_thread_no_http.description,
                created_by=bad_created_by,
                created_at=mock_forum_thread_no_http.created_at,
                post_count=mock_forum_thread_no_http.post_count,
                category=mock_forum_thread_no_http.category,
            )

    @pytest.mark.parametrize("retained_id", [True, False, "12345", 12345.0, []])
    def test_init_rejects_malformed_retained_created_by_ids(
        self,
        mock_forum_thread_no_http: ForumThread,
        retained_id: object,
    ) -> None:
        """スレッド初期化時のcreated_by.idはNoneまたは非bool整数だけ受け付ける"""
        _mutate_retained_user_id(mock_forum_thread_no_http.created_by, retained_id)

        with pytest.raises(ValueError, match="created_by.id must be an integer or None"):
            ForumThread(
                site=mock_forum_thread_no_http.site,
                id=mock_forum_thread_no_http.id,
                title=mock_forum_thread_no_http.title,
                description=mock_forum_thread_no_http.description,
                created_by=mock_forum_thread_no_http.created_by,
                created_at=mock_forum_thread_no_http.created_at,
                post_count=mock_forum_thread_no_http.post_count,
                category=mock_forum_thread_no_http.category,
            )

    @pytest.mark.parametrize("retained_id", [-1, -100])
    def test_init_rejects_negative_retained_created_by_ids(
        self,
        mock_forum_thread_no_http: ForumThread,
        retained_id: int,
    ) -> None:
        """スレッド初期化時のcreated_by.idは負数を受け付けない"""
        _mutate_retained_user_id(mock_forum_thread_no_http.created_by, retained_id)

        with pytest.raises(ValueError, match="created_by.id must be non-negative or None"):
            ForumThread(
                site=mock_forum_thread_no_http.site,
                id=mock_forum_thread_no_http.id,
                title=mock_forum_thread_no_http.title,
                description=mock_forum_thread_no_http.description,
                created_by=mock_forum_thread_no_http.created_by,
                created_at=mock_forum_thread_no_http.created_at,
                post_count=mock_forum_thread_no_http.post_count,
                category=mock_forum_thread_no_http.category,
            )

    @pytest.mark.parametrize("retained_id", [None, 0])
    def test_init_accepts_optional_retained_created_by_ids(
        self,
        mock_forum_thread_no_http: ForumThread,
        retained_id: int | None,
    ) -> None:
        """スレッド初期化時のcreated_by.idはNoneと0を互換値として保持する"""
        _mutate_retained_user_id(mock_forum_thread_no_http.created_by, retained_id)

        thread = ForumThread(
            site=mock_forum_thread_no_http.site,
            id=mock_forum_thread_no_http.id,
            title=mock_forum_thread_no_http.title,
            description=mock_forum_thread_no_http.description,
            created_by=mock_forum_thread_no_http.created_by,
            created_at=mock_forum_thread_no_http.created_at,
            post_count=mock_forum_thread_no_http.post_count,
            category=mock_forum_thread_no_http.category,
        )

        assert thread.created_by.id == retained_id

    def test_init_rejects_created_by_from_different_client(self, mock_forum_thread_no_http: ForumThread) -> None:
        """スレッド作成者が別client由来なら初期化時に拒否する"""
        created_by = User(
            client=_client(),
            id=12345,
            name="test_user",
            unix_name="test-user",
        )

        with pytest.raises(ValueError, match="created_by must belong to the site"):
            ForumThread(
                site=mock_forum_thread_no_http.site,
                id=mock_forum_thread_no_http.id,
                title=mock_forum_thread_no_http.title,
                description=mock_forum_thread_no_http.description,
                created_by=created_by,
                created_at=mock_forum_thread_no_http.created_at,
                post_count=mock_forum_thread_no_http.post_count,
                category=mock_forum_thread_no_http.category,
            )

    @pytest.mark.parametrize("created_at", [None, True, 1700000000, "2023-11-14", []])
    def test_init_rejects_malformed_created_at(
        self,
        mock_forum_thread_no_http: ForumThread,
        created_at: object,
    ) -> None:
        """スレッド作成日時はdatetimeだけ受け付ける"""
        bad_created_at: Any = created_at

        with pytest.raises(ValueError, match="created_at must be a datetime"):
            ForumThread(
                site=mock_forum_thread_no_http.site,
                id=mock_forum_thread_no_http.id,
                title=mock_forum_thread_no_http.title,
                description=mock_forum_thread_no_http.description,
                created_by=mock_forum_thread_no_http.created_by,
                created_at=bad_created_at,
                post_count=mock_forum_thread_no_http.post_count,
                category=mock_forum_thread_no_http.category,
            )

    def test_str(self, mock_forum_thread_no_http: ForumThread) -> None:
        """__str__が正しい文字列を返す"""
        result = str(mock_forum_thread_no_http)
        assert "ForumThread" in result
        assert "id=3001" in result
        assert "Test Thread" in result

    def test_url_property(self, mock_forum_thread_no_http: ForumThread) -> None:
        """urlプロパティが正しいURLを返す"""
        url = mock_forum_thread_no_http.url
        assert urlparse(url).hostname == "test-site.wikidot.com"
        assert "forum/t-3001" in url

    def test_url_rejects_mutated_site(self, mock_forum_thread_no_http: ForumThread) -> None:
        """URL生成時のsiteはSiteだけ受け付ける"""
        mock_forum_thread_no_http.site = cast("Site", MagicMock())

        with pytest.raises(ValueError, match="site must be a Site"):
            _ = mock_forum_thread_no_http.url

    @pytest.mark.parametrize("category", [True, "1001", {"id": 1001}, object()])
    def test_init_rejects_malformed_categories(
        self,
        mock_forum_thread_no_http: ForumThread,
        category: object,
    ) -> None:
        """スレッドの親カテゴリはForumCategoryまたはNoneだけ受け付ける"""
        bad_category: Any = category

        with pytest.raises(ValueError, match="category must be a ForumCategory or None"):
            ForumThread(
                site=mock_forum_thread_no_http.site,
                id=mock_forum_thread_no_http.id,
                title=mock_forum_thread_no_http.title,
                description=mock_forum_thread_no_http.description,
                created_by=mock_forum_thread_no_http.created_by,
                created_at=mock_forum_thread_no_http.created_at,
                post_count=mock_forum_thread_no_http.post_count,
                category=bad_category,
            )

    def test_init_rejects_category_from_different_site(self, mock_forum_thread_no_http: ForumThread) -> None:
        """スレッドの親カテゴリはスレッドと同じSiteに属する必要がある"""
        category = mock_forum_thread_no_http.category
        assert category is not None
        other_category = _category_on_other_site(category)

        with pytest.raises(ValueError, match="category must belong to the thread site"):
            ForumThread(
                site=mock_forum_thread_no_http.site,
                id=mock_forum_thread_no_http.id,
                title=mock_forum_thread_no_http.title,
                description=mock_forum_thread_no_http.description,
                created_by=mock_forum_thread_no_http.created_by,
                created_at=mock_forum_thread_no_http.created_at,
                post_count=mock_forum_thread_no_http.post_count,
                category=other_category,
            )

    @pytest.mark.parametrize("posts", [True, "5001", [], {"posts": []}, object()])
    def test_init_rejects_malformed_posts_cache(
        self,
        mock_forum_thread_no_http: ForumThread,
        posts: object,
    ) -> None:
        """スレッド投稿キャッシュはForumPostCollectionまたはNoneだけ受け付ける"""
        bad_posts: Any = posts

        with pytest.raises(ValueError, match="thread.posts must be ForumPostCollection or None"):
            ForumThread(
                site=mock_forum_thread_no_http.site,
                id=mock_forum_thread_no_http.id,
                title=mock_forum_thread_no_http.title,
                description=mock_forum_thread_no_http.description,
                created_by=mock_forum_thread_no_http.created_by,
                created_at=mock_forum_thread_no_http.created_at,
                post_count=mock_forum_thread_no_http.post_count,
                category=mock_forum_thread_no_http.category,
                _posts=bad_posts,
            )

    def test_init_accepts_valid_posts_cache(self, mock_forum_thread_no_http: ForumThread) -> None:
        """有効なスレッド投稿キャッシュは初期化時に保持する"""
        from wikidot.module.forum_post import ForumPostCollection

        posts = ForumPostCollection(mock_forum_thread_no_http, [])

        thread = ForumThread(
            site=mock_forum_thread_no_http.site,
            id=mock_forum_thread_no_http.id,
            title=mock_forum_thread_no_http.title,
            description=mock_forum_thread_no_http.description,
            created_by=mock_forum_thread_no_http.created_by,
            created_at=mock_forum_thread_no_http.created_at,
            post_count=mock_forum_thread_no_http.post_count,
            category=mock_forum_thread_no_http.category,
            _posts=posts,
        )

        assert thread.posts is posts

    def test_init_accepts_posts_cache_with_zero_retained_thread_ids(
        self,
        mock_forum_thread_no_http: ForumThread,
    ) -> None:
        """スレッドID 0 の投稿キャッシュ所有関係は有効な保持IDとして扱う"""
        from wikidot.module.forum_post import ForumPost, ForumPostCollection

        thread_with_zero_id = _thread_with_id(mock_forum_thread_no_http, 0)
        element = BeautifulSoup('<div class="post" id="post-5002"></div>', "lxml").select_one("div.post")
        assert element is not None
        posts = ForumPostCollection(thread_with_zero_id, [])
        posts.append(
            ForumPost(
                thread=thread_with_zero_id,
                id=5002,
                title="Zero Thread Post",
                text="<p>Zero thread post content</p>",
                element=element,
                created_by=mock_forum_thread_no_http.created_by,
                created_at=mock_forum_thread_no_http.created_at,
            )
        )

        thread = ForumThread(
            site=thread_with_zero_id.site,
            id=thread_with_zero_id.id,
            title=thread_with_zero_id.title,
            description=thread_with_zero_id.description,
            created_by=thread_with_zero_id.created_by,
            created_at=thread_with_zero_id.created_at,
            post_count=thread_with_zero_id.post_count,
            category=thread_with_zero_id.category,
            _posts=posts,
        )

        assert thread.posts is posts

    def test_init_rejects_posts_cache_from_different_thread(self, mock_forum_thread_no_http: ForumThread) -> None:
        """別スレッド用の投稿キャッシュは初期化時に拒否する"""
        from wikidot.module.forum_post import ForumPostCollection

        posts = ForumPostCollection(_thread_with_id(mock_forum_thread_no_http, 3002), [])

        with pytest.raises(ValueError, match="thread.posts must belong to the thread"):
            ForumThread(
                site=mock_forum_thread_no_http.site,
                id=mock_forum_thread_no_http.id,
                title=mock_forum_thread_no_http.title,
                description=mock_forum_thread_no_http.description,
                created_by=mock_forum_thread_no_http.created_by,
                created_at=mock_forum_thread_no_http.created_at,
                post_count=mock_forum_thread_no_http.post_count,
                category=mock_forum_thread_no_http.category,
                _posts=posts,
            )

    @pytest.mark.parametrize("retained_thread_id", [True, False, "3001", 3001.0, []])
    def test_init_rejects_posts_cache_with_malformed_retained_parent_thread_ids(
        self,
        mock_forum_thread_no_http: ForumThread,
        retained_thread_id: object,
    ) -> None:
        """投稿キャッシュ親スレッドの保持IDが壊れていれば初期化時に拒否する"""
        from wikidot.module.forum_post import ForumPostCollection

        target_id = int(retained_thread_id) if isinstance(retained_thread_id, bool) else mock_forum_thread_no_http.id
        target_thread = _thread_with_id(mock_forum_thread_no_http, target_id)
        cached_thread = _thread_with_id(mock_forum_thread_no_http, target_id)
        posts = ForumPostCollection(cached_thread, [])
        cached_thread.id = cast(Any, retained_thread_id)

        with pytest.raises(ValueError, match="thread_id must be an integer"):
            ForumThread(
                site=target_thread.site,
                id=target_thread.id,
                title=target_thread.title,
                description=target_thread.description,
                created_by=target_thread.created_by,
                created_at=target_thread.created_at,
                post_count=target_thread.post_count,
                category=target_thread.category,
                _posts=posts,
            )

    def test_init_rejects_posts_cache_with_negative_retained_parent_thread_id(
        self,
        mock_forum_thread_no_http: ForumThread,
    ) -> None:
        """投稿キャッシュ親スレッドの保持IDが負なら初期化時に拒否する"""
        from wikidot.module.forum_post import ForumPostCollection

        cached_thread = _thread_with_id(mock_forum_thread_no_http, mock_forum_thread_no_http.id)
        posts = ForumPostCollection(cached_thread, [])
        cached_thread.id = -1

        with pytest.raises(ValueError, match="thread_id must be non-negative"):
            ForumThread(
                site=mock_forum_thread_no_http.site,
                id=mock_forum_thread_no_http.id,
                title=mock_forum_thread_no_http.title,
                description=mock_forum_thread_no_http.description,
                created_by=mock_forum_thread_no_http.created_by,
                created_at=mock_forum_thread_no_http.created_at,
                post_count=mock_forum_thread_no_http.post_count,
                category=mock_forum_thread_no_http.category,
                _posts=posts,
            )

    def test_init_rejects_posts_cache_entry_from_different_thread(
        self,
        mock_forum_thread_no_http: ForumThread,
    ) -> None:
        """投稿キャッシュ内の別スレッド投稿は初期化時に拒否する"""
        from wikidot.module.forum_post import ForumPost, ForumPostCollection

        element = BeautifulSoup('<div class="post" id="post-5002"></div>', "lxml").select_one("div.post")
        assert element is not None
        posts = ForumPostCollection(mock_forum_thread_no_http, [])
        posts.append(
            ForumPost(
                thread=_thread_with_id(mock_forum_thread_no_http, 3002),
                id=5002,
                title="Other Thread Post",
                text="<p>Other thread post content</p>",
                element=element,
                created_by=mock_forum_thread_no_http.created_by,
                created_at=mock_forum_thread_no_http.created_at,
            )
        )

        with pytest.raises(ValueError, match="thread.posts must belong to the thread"):
            ForumThread(
                site=mock_forum_thread_no_http.site,
                id=mock_forum_thread_no_http.id,
                title=mock_forum_thread_no_http.title,
                description=mock_forum_thread_no_http.description,
                created_by=mock_forum_thread_no_http.created_by,
                created_at=mock_forum_thread_no_http.created_at,
                post_count=mock_forum_thread_no_http.post_count,
                category=mock_forum_thread_no_http.category,
                _posts=posts,
            )

    @pytest.mark.parametrize("retained_thread_id", [True, False, "3001", 3001.0, []])
    def test_init_rejects_posts_cache_entry_with_malformed_retained_thread_ids(
        self,
        mock_forum_thread_no_http: ForumThread,
        retained_thread_id: object,
    ) -> None:
        """投稿キャッシュ要素の保持スレッドIDが壊れていれば初期化時に拒否する"""
        from wikidot.module.forum_post import ForumPost, ForumPostCollection

        target_id = int(retained_thread_id) if isinstance(retained_thread_id, bool) else mock_forum_thread_no_http.id
        target_thread = _thread_with_id(mock_forum_thread_no_http, target_id)
        post_thread = _thread_with_id(mock_forum_thread_no_http, target_id)
        element = BeautifulSoup('<div class="post" id="post-5002"></div>', "lxml").select_one("div.post")
        assert element is not None
        posts = ForumPostCollection(target_thread, [])
        posts.append(
            ForumPost(
                thread=post_thread,
                id=5002,
                title="Same Thread Post",
                text="<p>Same thread post content</p>",
                element=element,
                created_by=mock_forum_thread_no_http.created_by,
                created_at=mock_forum_thread_no_http.created_at,
            )
        )
        post_thread.id = cast(Any, retained_thread_id)

        with pytest.raises(ValueError, match="thread_id must be an integer"):
            ForumThread(
                site=target_thread.site,
                id=target_thread.id,
                title=target_thread.title,
                description=target_thread.description,
                created_by=target_thread.created_by,
                created_at=target_thread.created_at,
                post_count=target_thread.post_count,
                category=target_thread.category,
                _posts=posts,
            )

    def test_init_rejects_posts_cache_entry_with_negative_retained_thread_id(
        self,
        mock_forum_thread_no_http: ForumThread,
    ) -> None:
        """投稿キャッシュ要素の保持スレッドIDが負なら初期化時に拒否する"""
        from wikidot.module.forum_post import ForumPost, ForumPostCollection

        post_thread = _thread_with_id(mock_forum_thread_no_http, mock_forum_thread_no_http.id)
        element = BeautifulSoup('<div class="post" id="post-5002"></div>', "lxml").select_one("div.post")
        assert element is not None
        posts = ForumPostCollection(mock_forum_thread_no_http, [])
        posts.append(
            ForumPost(
                thread=post_thread,
                id=5002,
                title="Same Thread Post",
                text="<p>Same thread post content</p>",
                element=element,
                created_by=mock_forum_thread_no_http.created_by,
                created_at=mock_forum_thread_no_http.created_at,
            )
        )
        post_thread.id = -1

        with pytest.raises(ValueError, match="thread_id must be non-negative"):
            ForumThread(
                site=mock_forum_thread_no_http.site,
                id=mock_forum_thread_no_http.id,
                title=mock_forum_thread_no_http.title,
                description=mock_forum_thread_no_http.description,
                created_by=mock_forum_thread_no_http.created_by,
                created_at=mock_forum_thread_no_http.created_at,
                post_count=mock_forum_thread_no_http.post_count,
                category=mock_forum_thread_no_http.category,
                _posts=posts,
            )

    def test_init_rejects_malformed_posts_cache_entries(
        self,
        mock_forum_thread_no_http: ForumThread,
    ) -> None:
        """スレッド投稿キャッシュ内の要素はForumPostだけ受け付ける"""
        from wikidot.module.forum_post import ForumPostCollection

        posts = ForumPostCollection(mock_forum_thread_no_http, [])
        bad_post: Any = object()
        posts.append(bad_post)

        with pytest.raises(ValueError, match="thread.posts list entries must be ForumPost"):
            ForumThread(
                site=mock_forum_thread_no_http.site,
                id=mock_forum_thread_no_http.id,
                title=mock_forum_thread_no_http.title,
                description=mock_forum_thread_no_http.description,
                created_by=mock_forum_thread_no_http.created_by,
                created_at=mock_forum_thread_no_http.created_at,
                post_count=mock_forum_thread_no_http.post_count,
                category=mock_forum_thread_no_http.category,
                _posts=posts,
            )

    @pytest.mark.parametrize("thread_id", [None, True, "3001"])
    def test_get_from_id_rejects_non_integer_thread_id_before_fetch(
        self, mock_site_no_http: Site, thread_id: Any
    ) -> None:
        """単一スレッドIDの非整数値はAMC取得前に拒否する"""
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock()

        with pytest.raises(ValueError, match="thread_id must be an integer"):
            ForumThread.get_from_id(mock_site_no_http, thread_id)

        mock_site_no_http.amc_request.assert_not_called()
        mock_site_no_http.amc_request_with_retry.assert_not_called()

    @pytest.mark.parametrize("thread_id", [-1, -100])
    def test_get_from_id_rejects_negative_thread_id_before_fetch(self, mock_site_no_http: Site, thread_id: int) -> None:
        """単一スレッドIDの負数はAMC取得前に拒否する"""
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock()

        with pytest.raises(ValueError, match="thread_id must be non-negative"):
            ForumThread.get_from_id(mock_site_no_http, thread_id)

        mock_site_no_http.amc_request.assert_not_called()
        mock_site_no_http.amc_request_with_retry.assert_not_called()

    def test_get_from_id_rejects_mismatched_parsed_thread_id(
        self, mock_site_no_http: Site, forum_thread_detail: dict[str, Any]
    ) -> None:
        """要求IDと詳細ページ内IDが違う場合は別スレッドとして返さない"""
        response = MagicMock()
        response.json.return_value = forum_thread_detail
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock(return_value=(response,))

        with pytest.raises(
            exceptions.NoElementException,
            match=r"Thread ID is not matched for site: test-site \(requested_thread=3002, parsed_thread=3001\)",
        ):
            ForumThread.get_from_id(mock_site_no_http, 3002)

        mock_site_no_http.amc_request.assert_not_called()
        mock_site_no_http.amc_request_with_retry.assert_called_once()

    def test_site_get_thread_rejects_non_integer_thread_id_before_fetch(self, mock_site_no_http: Site) -> None:
        """サイトの単一スレッド取得でも非整数IDはAMC取得前に拒否する"""
        thread_id: Any = "3001"
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock()

        with pytest.raises(ValueError, match="thread_id must be an integer"):
            mock_site_no_http.get_thread(thread_id)

        mock_site_no_http.amc_request.assert_not_called()
        mock_site_no_http.amc_request_with_retry.assert_not_called()

    def test_site_get_thread_rejects_negative_thread_id_before_fetch(self, mock_site_no_http: Site) -> None:
        """サイトの単一スレッド取得でも負のIDはAMC取得前に拒否する"""
        mock_site_no_http.amc_request = MagicMock()
        mock_site_no_http.amc_request_with_retry = MagicMock()

        with pytest.raises(ValueError, match="thread_id must be non-negative"):
            mock_site_no_http.get_thread(-1)

        mock_site_no_http.amc_request.assert_not_called()
        mock_site_no_http.amc_request_with_retry.assert_not_called()


class TestForumThreadPosts:
    """ForumThread.postsプロパティのテスト"""

    def test_posts_property_calls_acquire(self, mock_forum_thread_no_http: ForumThread) -> None:
        """postsプロパティがForumPostCollection.acquire_allを呼び出す"""
        from wikidot.module.forum_post import ForumPostCollection

        mock_posts = ForumPostCollection(mock_forum_thread_no_http)
        mock_forum_thread_no_http._posts = mock_posts

        result = mock_forum_thread_no_http.posts
        assert result == mock_posts

    def test_posts_setter(self, mock_forum_thread_no_http: ForumThread) -> None:
        """_postsに直接設定できる"""
        from wikidot.module.forum_post import ForumPostCollection

        posts = ForumPostCollection(mock_forum_thread_no_http)
        mock_forum_thread_no_http._posts = posts
        assert mock_forum_thread_no_http._posts == posts

    def test_posts_property_raises_when_retry_is_exhausted(self, mock_forum_thread_no_http: ForumThread) -> None:
        """postsプロパティはリトライ失敗を空コレクションとしてキャッシュしない"""
        mock_forum_thread_no_http.site.amc_request = MagicMock()
        mock_forum_thread_no_http.site.amc_request_with_retry = MagicMock(return_value=(None,))

        with pytest.raises(
            exceptions.UnexpectedException,
            match="Cannot retrieve forum posts for site: test-site, thread: 3001, page: 1",
        ):
            _ = mock_forum_thread_no_http.posts

        assert mock_forum_thread_no_http._posts is None
        mock_forum_thread_no_http.site.amc_request.assert_not_called()

    def test_posts_property_uses_empty_collection_when_acquire_result_has_no_thread_id(
        self, mock_forum_thread_no_http: ForumThread, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """一括取得結果に対象IDがなければ対象threadの空コレクションを保持する"""
        from wikidot.module.forum_post import ForumPostCollection

        mock_forum_thread_no_http._posts = None

        def acquire_all_in_threads(threads: list[ForumThread]) -> dict[int, ForumPostCollection]:
            assert threads == [mock_forum_thread_no_http]
            return {}

        monkeypatch.setattr(ForumPostCollection, "acquire_all_in_threads", acquire_all_in_threads)

        posts = mock_forum_thread_no_http.posts

        assert posts.thread is mock_forum_thread_no_http
        assert list(posts) == []
        assert mock_forum_thread_no_http._posts is posts


class TestForumThreadReply:
    """ForumThread.replyのテスト"""

    def test_reply_not_logged_in(self, mock_forum_thread_no_http: ForumThread) -> None:
        """ログインしていない場合に例外"""
        mock_forum_thread_no_http.site.client.is_logged_in = False
        mock_forum_thread_no_http.site.client.login_check = MagicMock(
            side_effect=exceptions.LoginRequiredException("Login required")
        )

        with pytest.raises(exceptions.LoginRequiredException):
            mock_forum_thread_no_http.reply(source="Test reply")

    def test_reply_success(self, mock_forum_thread_no_http: ForumThread, amc_ok_response: dict[str, Any]) -> None:
        """返信が成功する"""
        mock_forum_thread_no_http.category = None
        mock_forum_thread_no_http.site.client.is_logged_in = True
        mock_forum_thread_no_http.site.client.login_check = MagicMock()

        mock_response = MagicMock()
        mock_response.json.return_value = amc_ok_response
        mock_forum_thread_no_http.site.amc_request = MagicMock(return_value=[mock_response])

        initial_count = mock_forum_thread_no_http.post_count
        result = mock_forum_thread_no_http.reply(source="Test reply")

        assert result == mock_forum_thread_no_http
        assert mock_forum_thread_no_http.post_count == initial_count + 1
        assert mock_forum_thread_no_http._posts is None  # キャッシュがクリアされる

    def test_reply_success_updates_category_post_count_and_invalidates_threads(
        self,
        mock_forum_thread_no_http: ForumThread,
        mock_forum_category_no_http: ForumCategory,
        amc_ok_response: dict[str, Any],
    ) -> None:
        """返信成功後はカテゴリ側の投稿数とスレッド一覧キャッシュも更新する"""
        mock_forum_thread_no_http.category = mock_forum_category_no_http
        cached_threads = ForumThreadCollection(mock_forum_category_no_http.site, [mock_forum_thread_no_http])
        mock_forum_category_no_http.threads = cached_threads
        initial_category_post_count = mock_forum_category_no_http.posts_count
        mock_forum_thread_no_http.site.client.is_logged_in = True
        mock_forum_thread_no_http.site.client.login_check = MagicMock()

        mock_response = MagicMock()
        mock_response.json.return_value = amc_ok_response
        mock_forum_thread_no_http.site.amc_request = MagicMock(return_value=[mock_response])

        mock_forum_thread_no_http.reply(source="Test reply")

        assert mock_forum_category_no_http.posts_count == initial_category_post_count + 1
        assert mock_forum_category_no_http._threads is None

    def test_reply_with_title(self, mock_forum_thread_no_http: ForumThread, amc_ok_response: dict[str, Any]) -> None:
        """タイトル付きで返信できる"""
        mock_forum_thread_no_http.site.client.is_logged_in = True
        mock_forum_thread_no_http.site.client.login_check = MagicMock()

        mock_response = MagicMock()
        mock_response.json.return_value = amc_ok_response
        mock_forum_thread_no_http.site.amc_request = MagicMock(return_value=[mock_response])

        mock_forum_thread_no_http.reply(source="Test reply", title="Re: Test")

        # amc_requestの呼び出し引数を検証
        call_args = mock_forum_thread_no_http.site.amc_request.call_args[0][0][0]
        assert call_args["title"] == "Re: Test"

    @pytest.mark.parametrize(
        ("kwargs", "message"),
        [
            ({"source": 3}, "source must be a string"),
            ({"title": 3}, "title must be a string"),
        ],
    )
    def test_reply_rejects_non_string_text_inputs_before_login(
        self,
        mock_forum_thread_no_http: ForumThread,
        kwargs: dict[str, object],
        message: str,
    ) -> None:
        """返信の文字列入力不正はログイン確認やAMCリクエスト前に拒否する"""
        mock_forum_thread_no_http.site.client.login_check = MagicMock()
        mock_forum_thread_no_http.site.amc_request = MagicMock()

        inputs: dict[str, Any] = {"source": "Test reply", "title": "", **kwargs}
        with pytest.raises(ValueError, match=message):
            mock_forum_thread_no_http.reply(**inputs)

        mock_forum_thread_no_http.site.client.login_check.assert_not_called()
        mock_forum_thread_no_http.site.amc_request.assert_not_called()

    def test_reply_rejects_mutated_site_before_login(self, mock_forum_thread_no_http: ForumThread) -> None:
        """返信実行時の親サイト不正値はログイン確認やAMCリクエスト前に拒否する"""
        bad_site = MagicMock()
        bad_site.client.login_check = MagicMock()
        bad_site.amc_request = MagicMock()
        mock_forum_thread_no_http.site = cast("Site", bad_site)

        with pytest.raises(ValueError, match="site must be a Site"):
            mock_forum_thread_no_http.reply(source="Test reply")

        bad_site.client.login_check.assert_not_called()
        bad_site.amc_request.assert_not_called()

    def test_reply_rejects_mutated_site_client_before_login(
        self,
        mock_forum_thread_no_http: ForumThread,
        mock_forum_category_no_http: ForumCategory,
    ) -> None:
        """返信実行時の保持済みsite.client不正値は副作用前に拒否する"""
        mock_forum_thread_no_http.category = mock_forum_category_no_http
        cached_posts = MagicMock()
        cached_threads = ForumThreadCollection(mock_forum_category_no_http.site, [mock_forum_thread_no_http])
        mock_forum_thread_no_http._posts = cached_posts
        mock_forum_category_no_http.threads = cached_threads
        initial_thread_post_count = mock_forum_thread_no_http.post_count
        initial_category_post_count = mock_forum_category_no_http.posts_count
        malformed_client = MagicMock()
        mock_forum_thread_no_http.site.client = cast(Any, malformed_client)
        mock_forum_thread_no_http.site.amc_request = MagicMock()

        with pytest.raises(ValueError, match="client must be a Client"):
            mock_forum_thread_no_http.reply(source="Test reply")

        malformed_client.login_check.assert_not_called()
        mock_forum_thread_no_http.site.amc_request.assert_not_called()
        assert mock_forum_thread_no_http.post_count == initial_thread_post_count
        assert mock_forum_thread_no_http._posts is cached_posts
        assert mock_forum_category_no_http.posts_count == initial_category_post_count
        assert mock_forum_category_no_http._threads is cached_threads

    def test_reply_accepts_zero_retained_thread_id(
        self, mock_forum_thread_no_http: ForumThread, amc_ok_response: dict[str, Any]
    ) -> None:
        """ゼロの保持済みスレッドIDは返信ペイロードで有効なIDとして扱う"""
        _mutate_retained_thread_id(mock_forum_thread_no_http, 0)
        mock_forum_thread_no_http.site.client.is_logged_in = True
        mock_forum_thread_no_http.site.client.login_check = MagicMock()

        mock_response = MagicMock()
        mock_response.json.return_value = amc_ok_response
        mock_forum_thread_no_http.site.amc_request = MagicMock(return_value=[mock_response])

        mock_forum_thread_no_http.reply(source="Test reply")

        call_args = mock_forum_thread_no_http.site.amc_request.call_args[0][0][0]
        assert call_args["threadId"] == "0"

    @pytest.mark.parametrize("thread_id", [None, True, False, "3001", 3001.0, []])
    def test_reply_rejects_malformed_retained_thread_ids_before_login(
        self,
        mock_forum_thread_no_http: ForumThread,
        mock_forum_category_no_http: ForumCategory,
        thread_id: object,
    ) -> None:
        """返信実行時の保持済みスレッドID不正値は副作用前に拒否する"""
        mock_forum_thread_no_http.category = mock_forum_category_no_http
        cached_posts = MagicMock()
        cached_threads = ForumThreadCollection(mock_forum_category_no_http.site, [mock_forum_thread_no_http])
        mock_forum_thread_no_http._posts = cached_posts
        mock_forum_category_no_http.threads = cached_threads
        initial_post_count = mock_forum_thread_no_http.post_count
        initial_category_post_count = mock_forum_category_no_http.posts_count
        mock_forum_thread_no_http.site.client.login_check = MagicMock()
        mock_forum_thread_no_http.site.amc_request = MagicMock()
        _mutate_retained_thread_id(mock_forum_thread_no_http, thread_id)

        with pytest.raises(ValueError, match="thread_id must be an integer"):
            mock_forum_thread_no_http.reply(source="Test reply")

        mock_forum_thread_no_http.site.client.login_check.assert_not_called()
        mock_forum_thread_no_http.site.amc_request.assert_not_called()
        assert mock_forum_thread_no_http.post_count == initial_post_count
        assert mock_forum_thread_no_http._posts is cached_posts
        assert mock_forum_category_no_http.posts_count == initial_category_post_count
        assert mock_forum_category_no_http._threads is cached_threads

    @pytest.mark.parametrize("thread_id", [-1, -100])
    def test_reply_rejects_negative_retained_thread_id_before_login(
        self,
        mock_forum_thread_no_http: ForumThread,
        mock_forum_category_no_http: ForumCategory,
        thread_id: int,
    ) -> None:
        """返信実行時の負の保持済みスレッドIDは副作用前に拒否する"""
        mock_forum_thread_no_http.category = mock_forum_category_no_http
        cached_posts = MagicMock()
        cached_threads = ForumThreadCollection(mock_forum_category_no_http.site, [mock_forum_thread_no_http])
        mock_forum_thread_no_http._posts = cached_posts
        mock_forum_category_no_http.threads = cached_threads
        initial_post_count = mock_forum_thread_no_http.post_count
        initial_category_post_count = mock_forum_category_no_http.posts_count
        mock_forum_thread_no_http.site.client.login_check = MagicMock()
        mock_forum_thread_no_http.site.amc_request = MagicMock()
        _mutate_retained_thread_id(mock_forum_thread_no_http, thread_id)

        with pytest.raises(ValueError, match="thread_id must be non-negative"):
            mock_forum_thread_no_http.reply(source="Test reply")

        mock_forum_thread_no_http.site.client.login_check.assert_not_called()
        mock_forum_thread_no_http.site.amc_request.assert_not_called()
        assert mock_forum_thread_no_http.post_count == initial_post_count
        assert mock_forum_thread_no_http._posts is cached_posts
        assert mock_forum_category_no_http.posts_count == initial_category_post_count
        assert mock_forum_category_no_http._threads is cached_threads

    def test_reply_to_parent_post(
        self, mock_forum_thread_no_http: ForumThread, amc_ok_response: dict[str, Any]
    ) -> None:
        """親投稿への返信ができる"""
        mock_forum_thread_no_http.site.client.is_logged_in = True
        mock_forum_thread_no_http.site.client.login_check = MagicMock()

        mock_response = MagicMock()
        mock_response.json.return_value = amc_ok_response
        mock_forum_thread_no_http.site.amc_request = MagicMock(return_value=[mock_response])

        mock_forum_thread_no_http.reply(source="Test reply", parent_post_id=5001)

        # amc_requestの呼び出し引数を検証
        call_args = mock_forum_thread_no_http.site.amc_request.call_args[0][0][0]
        assert call_args["parentId"] == "5001"

    def test_reply_accepts_zero_parent_post_id(
        self, mock_forum_thread_no_http: ForumThread, amc_ok_response: dict[str, Any]
    ) -> None:
        """ゼロの親投稿IDは互換性のため有効な整数として扱う"""
        mock_forum_thread_no_http.site.client.is_logged_in = True
        mock_forum_thread_no_http.site.client.login_check = MagicMock()

        mock_response = MagicMock()
        mock_response.json.return_value = amc_ok_response
        mock_forum_thread_no_http.site.amc_request = MagicMock(return_value=[mock_response])

        mock_forum_thread_no_http.reply(source="Test reply", parent_post_id=0)

        call_args = mock_forum_thread_no_http.site.amc_request.call_args[0][0][0]
        assert call_args["parentId"] == "0"

    @pytest.mark.parametrize("parent_post_id", [True, "5001", 5001.0, {"id": 5001}])
    def test_reply_rejects_invalid_parent_post_id_before_login(
        self,
        mock_forum_thread_no_http: ForumThread,
        mock_forum_category_no_http: ForumCategory,
        parent_post_id: object,
    ) -> None:
        """親投稿IDの不正値はログイン確認やAMCリクエスト前に拒否する"""
        mock_forum_thread_no_http.category = mock_forum_category_no_http
        cached_posts = MagicMock()
        cached_threads = ForumThreadCollection(mock_forum_category_no_http.site, [mock_forum_thread_no_http])
        mock_forum_thread_no_http._posts = cached_posts
        mock_forum_category_no_http.threads = cached_threads
        initial_post_count = mock_forum_thread_no_http.post_count
        initial_category_post_count = mock_forum_category_no_http.posts_count
        mock_forum_thread_no_http.site.client.login_check = MagicMock()
        mock_forum_thread_no_http.site.amc_request = MagicMock()
        bad_parent_post_id: Any = parent_post_id

        with pytest.raises(ValueError, match="parent_post_id must be an integer or None"):
            mock_forum_thread_no_http.reply(source="Test reply", parent_post_id=bad_parent_post_id)

        mock_forum_thread_no_http.site.client.login_check.assert_not_called()
        mock_forum_thread_no_http.site.amc_request.assert_not_called()
        assert mock_forum_thread_no_http.post_count == initial_post_count
        assert mock_forum_thread_no_http._posts is cached_posts
        assert mock_forum_category_no_http.posts_count == initial_category_post_count
        assert mock_forum_category_no_http._threads is cached_threads

    @pytest.mark.parametrize("parent_post_id", [-1, -100])
    def test_reply_rejects_negative_parent_post_id_before_login(
        self,
        mock_forum_thread_no_http: ForumThread,
        mock_forum_category_no_http: ForumCategory,
        parent_post_id: int,
    ) -> None:
        """負の親投稿IDはログイン確認やAMCリクエスト前に拒否する"""
        mock_forum_thread_no_http.category = mock_forum_category_no_http
        cached_posts = MagicMock()
        cached_threads = ForumThreadCollection(mock_forum_category_no_http.site, [mock_forum_thread_no_http])
        mock_forum_thread_no_http._posts = cached_posts
        mock_forum_category_no_http.threads = cached_threads
        initial_post_count = mock_forum_thread_no_http.post_count
        initial_category_post_count = mock_forum_category_no_http.posts_count
        mock_forum_thread_no_http.site.client.login_check = MagicMock()
        mock_forum_thread_no_http.site.amc_request = MagicMock()

        with pytest.raises(ValueError, match="parent_post_id must be non-negative or None"):
            mock_forum_thread_no_http.reply(source="Test reply", parent_post_id=parent_post_id)

        mock_forum_thread_no_http.site.client.login_check.assert_not_called()
        mock_forum_thread_no_http.site.amc_request.assert_not_called()
        assert mock_forum_thread_no_http.post_count == initial_post_count
        assert mock_forum_thread_no_http._posts is cached_posts
        assert mock_forum_category_no_http.posts_count == initial_category_post_count
        assert mock_forum_category_no_http._threads is cached_threads

    def test_reply_missing_action_status_does_not_update_local_state(
        self, mock_forum_thread_no_http: ForumThread
    ) -> None:
        """返信応答のstatus欠落は文脈付きで失敗しローカル状態を更新しない"""
        mock_forum_thread_no_http.site.client.is_logged_in = True
        mock_forum_thread_no_http.site.client.login_check = MagicMock()
        initial_count = mock_forum_thread_no_http.post_count
        cached_posts = MagicMock()
        mock_forum_thread_no_http._posts = cached_posts

        malformed_response = MagicMock()
        malformed_response.json.return_value = {"body": ""}
        mock_forum_thread_no_http.site.amc_request = MagicMock(return_value=[malformed_response])

        with pytest.raises(
            exceptions.NoElementException,
            match=(
                r"Forum thread action response is malformed for site: test-site, thread: 3001 "
                r"\(event=savePost, field=status\)"
            ),
        ):
            mock_forum_thread_no_http.reply(source="Test reply")

        assert mock_forum_thread_no_http.post_count == initial_count
        assert mock_forum_thread_no_http._posts is cached_posts

    def test_reply_malformed_action_status_type_preserves_cache_and_counts(
        self,
        mock_forum_thread_no_http: ForumThread,
        mock_forum_category_no_http: ForumCategory,
    ) -> None:
        """返信応答のstatus型異常は状態更新前にレスポンス形状異常として扱う"""
        mock_forum_thread_no_http.category = mock_forum_category_no_http
        cached_posts = MagicMock()
        cached_threads = ForumThreadCollection(mock_forum_category_no_http.site, [mock_forum_thread_no_http])
        mock_forum_thread_no_http._posts = cached_posts
        mock_forum_category_no_http.threads = cached_threads
        initial_thread_post_count = mock_forum_thread_no_http.post_count
        initial_category_post_count = mock_forum_category_no_http.posts_count
        mock_forum_thread_no_http.site.client.is_logged_in = True
        mock_forum_thread_no_http.site.client.login_check = MagicMock()

        malformed_response = MagicMock()
        malformed_response.json.return_value = {"status": ["not-ok"]}
        mock_forum_thread_no_http.site.amc_request = MagicMock(return_value=[malformed_response])

        with pytest.raises(
            exceptions.NoElementException,
            match=(
                r"Forum thread action response is malformed for site: test-site, thread: 3001 "
                r"\(event=savePost, field=status, expected=str, actual=list\)"
            ),
        ):
            mock_forum_thread_no_http.reply(source="Test reply")

        assert mock_forum_thread_no_http.post_count == initial_thread_post_count
        assert mock_forum_thread_no_http._posts is cached_posts
        assert mock_forum_category_no_http.posts_count == initial_category_post_count
        assert mock_forum_category_no_http._threads is cached_threads
        assert mock_forum_thread_no_http.site.amc_request.call_count == 1
        assert malformed_response.json.call_count == 1

    def test_reply_malformed_action_response_type_preserves_cache_and_counts(
        self,
        mock_forum_thread_no_http: ForumThread,
        mock_forum_category_no_http: ForumCategory,
    ) -> None:
        """返信応答の辞書でないpayloadは状態更新前にレスポンス形状異常として扱う"""
        mock_forum_thread_no_http.category = mock_forum_category_no_http
        cached_posts = MagicMock()
        cached_threads = ForumThreadCollection(mock_forum_category_no_http.site, [mock_forum_thread_no_http])
        mock_forum_thread_no_http._posts = cached_posts
        mock_forum_category_no_http.threads = cached_threads
        initial_thread_post_count = mock_forum_thread_no_http.post_count
        initial_category_post_count = mock_forum_category_no_http.posts_count
        mock_forum_thread_no_http.site.client.is_logged_in = True
        mock_forum_thread_no_http.site.client.login_check = MagicMock()

        malformed_response = MagicMock()
        malformed_response.json.return_value = ["not-ok"]
        mock_forum_thread_no_http.site.amc_request = MagicMock(return_value=[malformed_response])

        with pytest.raises(
            exceptions.NoElementException,
            match=(
                r"Forum thread action response is malformed for site: test-site, thread: 3001 "
                r"\(event=savePost, expected=dict, actual=list\)"
            ),
        ):
            mock_forum_thread_no_http.reply(source="Test reply")

        assert mock_forum_thread_no_http.post_count == initial_thread_post_count
        assert mock_forum_thread_no_http._posts is cached_posts
        assert mock_forum_category_no_http.posts_count == initial_category_post_count
        assert mock_forum_category_no_http._threads is cached_threads
        assert mock_forum_thread_no_http.site.amc_request.call_count == 1
        assert malformed_response.json.call_count == 1

    def test_reply_rejects_action_response_count_mismatch_before_parsing(
        self,
        mock_forum_thread_no_http: ForumThread,
        mock_forum_category_no_http: ForumCategory,
    ) -> None:
        """返信応答件数異常はレスポンス解析前に文脈付きで失敗する"""
        mock_forum_thread_no_http.category = mock_forum_category_no_http
        cached_posts = MagicMock()
        cached_threads = ForumThreadCollection(mock_forum_category_no_http.site, [mock_forum_thread_no_http])
        mock_forum_thread_no_http._posts = cached_posts
        mock_forum_category_no_http.threads = cached_threads
        initial_thread_post_count = mock_forum_thread_no_http.post_count
        initial_category_post_count = mock_forum_category_no_http.posts_count
        mock_forum_thread_no_http.site.client.is_logged_in = True
        mock_forum_thread_no_http.site.client.login_check = MagicMock()
        mock_forum_thread_no_http.site.amc_request = MagicMock(return_value=[])

        with pytest.raises(
            exceptions.UnexpectedException,
            match=(
                r"Forum thread action response count mismatch for site: test-site, thread: 3001, "
                r"event: savePost, expected: 1, actual: 0"
            ),
        ):
            mock_forum_thread_no_http.reply(source="Test reply")

        assert mock_forum_thread_no_http.post_count == initial_thread_post_count
        assert mock_forum_thread_no_http._posts is cached_posts
        assert mock_forum_category_no_http.posts_count == initial_category_post_count
        assert mock_forum_category_no_http._threads is cached_threads
        assert mock_forum_thread_no_http.site.amc_request.call_count == 1

    def test_reply_explicit_non_ok_action_status_preserves_cache_and_counts(
        self,
        mock_forum_thread_no_http: ForumThread,
        mock_forum_category_no_http: ForumCategory,
    ) -> None:
        """返信応答の明示的な非ok statusはWikidotStatusCodeExceptionとして保持する"""
        mock_forum_thread_no_http.category = mock_forum_category_no_http
        cached_posts = MagicMock()
        cached_threads = ForumThreadCollection(mock_forum_category_no_http.site, [mock_forum_thread_no_http])
        mock_forum_thread_no_http._posts = cached_posts
        mock_forum_category_no_http.threads = cached_threads
        initial_thread_post_count = mock_forum_thread_no_http.post_count
        initial_category_post_count = mock_forum_category_no_http.posts_count
        mock_forum_thread_no_http.site.client.is_logged_in = True
        mock_forum_thread_no_http.site.client.login_check = MagicMock()

        response = MagicMock()
        response.json.return_value = {"status": "not_ok"}
        mock_forum_thread_no_http.site.amc_request = MagicMock(return_value=[response])

        with pytest.raises(exceptions.WikidotStatusCodeException) as exc_info:
            mock_forum_thread_no_http.reply(source="Test reply")

        assert exc_info.value.status_code == "not_ok"
        assert mock_forum_thread_no_http.post_count == initial_thread_post_count
        assert mock_forum_thread_no_http._posts is cached_posts
        assert mock_forum_category_no_http.posts_count == initial_category_post_count
        assert mock_forum_category_no_http._threads is cached_threads
        assert mock_forum_thread_no_http.site.amc_request.call_count == 1
        assert response.json.call_count == 1


class TestForumThreadSaveMeta:
    """ForumThread.save_metaのテスト"""

    def _prepare(self, thread: ForumThread, amc_ok_response: dict[str, Any]) -> MagicMock:
        thread.site.client.is_logged_in = True
        thread.site.client.login_check = MagicMock()
        mock_response = MagicMock()
        mock_response.json.return_value = amc_ok_response
        thread.site.amc_request = MagicMock(return_value=[mock_response])
        return thread.site.amc_request

    def test_not_logged_in(self, mock_forum_thread_no_http: ForumThread) -> None:
        mock_forum_thread_no_http.site.client.login_check = MagicMock(
            side_effect=exceptions.LoginRequiredException("Login required")
        )
        with pytest.raises(exceptions.LoginRequiredException):
            mock_forum_thread_no_http.save_meta(title="New title")

    def test_unspecified_fields_keep_current_value(
        self, mock_forum_thread_no_http: ForumThread, amc_ok_response: dict[str, Any]
    ) -> None:
        """title/descriptionを指定しない場合、現在値のまま送られる（空欄で上書きされない）"""
        amc_request = self._prepare(mock_forum_thread_no_http, amc_ok_response)
        original_title = mock_forum_thread_no_http.title
        original_description = mock_forum_thread_no_http.description

        mock_forum_thread_no_http.save_meta()

        body = amc_request.call_args[0][0][0]
        assert body["title"] == original_title
        assert body["description"] == original_description

    def test_explicit_values_are_sent_and_cached(
        self, mock_forum_thread_no_http: ForumThread, amc_ok_response: dict[str, Any]
    ) -> None:
        amc_request = self._prepare(mock_forum_thread_no_http, amc_ok_response)

        result = mock_forum_thread_no_http.save_meta(title="New title", description="New description")

        body = amc_request.call_args[0][0][0]
        assert body["action"] == "ForumAction"
        assert body["event"] == "saveThreadMeta"
        assert body["threadId"] == mock_forum_thread_no_http.id
        assert body["title"] == "New title"
        assert body["description"] == "New description"
        assert result is mock_forum_thread_no_http
        assert mock_forum_thread_no_http.title == "New title"
        assert mock_forum_thread_no_http.description == "New description"


class TestForumThreadSetSticky:
    """ForumThread.set_stickyのテスト"""

    def test_sticky_true_sends_flag(
        self, mock_forum_thread_no_http: ForumThread, amc_ok_response: dict[str, Any]
    ) -> None:
        mock_forum_thread_no_http.site.client.login_check = MagicMock()
        mock_response = MagicMock()
        mock_response.json.return_value = amc_ok_response
        mock_forum_thread_no_http.site.amc_request = MagicMock(return_value=[mock_response])

        mock_forum_thread_no_http.set_sticky(True)

        body = mock_forum_thread_no_http.site.amc_request.call_args[0][0][0]
        assert body["event"] == "saveSticky"
        assert body["sticky"] == "true"

    def test_sticky_false_omits_key(
        self, mock_forum_thread_no_http: ForumThread, amc_ok_response: dict[str, Any]
    ) -> None:
        mock_forum_thread_no_http.site.client.login_check = MagicMock()
        mock_response = MagicMock()
        mock_response.json.return_value = amc_ok_response
        mock_forum_thread_no_http.site.amc_request = MagicMock(return_value=[mock_response])

        mock_forum_thread_no_http.set_sticky(False)

        body = mock_forum_thread_no_http.site.amc_request.call_args[0][0][0]
        assert "sticky" not in body


class TestForumThreadSetBlock:
    """ForumThread.set_blockのテスト"""

    def test_block_true_sends_flag(
        self, mock_forum_thread_no_http: ForumThread, amc_ok_response: dict[str, Any]
    ) -> None:
        mock_forum_thread_no_http.site.client.login_check = MagicMock()
        mock_response = MagicMock()
        mock_response.json.return_value = amc_ok_response
        mock_forum_thread_no_http.site.amc_request = MagicMock(return_value=[mock_response])

        mock_forum_thread_no_http.set_block(True)

        body = mock_forum_thread_no_http.site.amc_request.call_args[0][0][0]
        assert body["event"] == "saveBlock"
        assert body["block"] == "true"

    def test_block_false_omits_key(
        self, mock_forum_thread_no_http: ForumThread, amc_ok_response: dict[str, Any]
    ) -> None:
        mock_forum_thread_no_http.site.client.login_check = MagicMock()
        mock_response = MagicMock()
        mock_response.json.return_value = amc_ok_response
        mock_forum_thread_no_http.site.amc_request = MagicMock(return_value=[mock_response])

        mock_forum_thread_no_http.set_block(False)

        body = mock_forum_thread_no_http.site.amc_request.call_args[0][0][0]
        assert "block" not in body


class TestForumThreadMove:
    """ForumThread.moveのテスト"""

    def test_move_sends_category_id_and_updates_local_state(
        self,
        mock_forum_thread_no_http: ForumThread,
        mock_forum_category_no_http: Any,
        amc_ok_response: dict[str, Any],
    ) -> None:
        mock_forum_thread_no_http.site.client.login_check = MagicMock()
        mock_response = MagicMock()
        mock_response.json.return_value = amc_ok_response
        mock_forum_thread_no_http.site.amc_request = MagicMock(return_value=[mock_response])

        destination = mock_forum_category_no_http
        destination.id = 2002
        result = mock_forum_thread_no_http.move(destination)

        body = mock_forum_thread_no_http.site.amc_request.call_args[0][0][0]
        assert body["action"] == "ForumAction"
        assert body["event"] == "moveThread"
        assert body["threadId"] == mock_forum_thread_no_http.id
        assert body["categoryId"] == 2002
        assert result is mock_forum_thread_no_http
        assert mock_forum_thread_no_http.category is destination


class TestForumThreadWatch:
    """ForumThread.watchのテスト"""

    def test_watch_sends_watch_action(
        self, mock_forum_thread_no_http: ForumThread, amc_ok_response: dict[str, Any]
    ) -> None:
        mock_forum_thread_no_http.site.client.login_check = MagicMock()
        mock_response = MagicMock()
        mock_response.json.return_value = amc_ok_response
        mock_forum_thread_no_http.site.amc_request = MagicMock(return_value=[mock_response])

        result = mock_forum_thread_no_http.watch()

        body = mock_forum_thread_no_http.site.amc_request.call_args[0][0][0]
        assert body["action"] == "WatchAction"
        assert body["event"] == "watchThread"
        assert body["threadId"] == mock_forum_thread_no_http.id
        assert result is mock_forum_thread_no_http


class TestForumThreadCreateForPage:
    """ForumThread.create_for_pageのテスト"""

    def test_not_logged_in(self, mock_site_no_http: Site) -> None:
        mock_site_no_http.client.login_check = MagicMock(
            side_effect=exceptions.LoginRequiredException("Login required")
        )
        with pytest.raises(exceptions.LoginRequiredException):
            ForumThread.create_for_page(mock_site_no_http, 999)

    def test_returns_thread_when_thread_id_present(
        self, mock_site_no_http: Site, forum_thread_detail: dict[str, Any]
    ) -> None:
        mock_site_no_http.client.login_check = MagicMock()
        create_response = MagicMock()
        # live 2026-12-22 capture: snake_case thread_id (not threadId)
        create_response.json.return_value = {
            "status": "ok",
            "thread_id": 3001,
            "thread_unix_title": "test-thread",
        }
        fetch_response = MagicMock()
        fetch_response.json.return_value = forum_thread_detail
        mock_site_no_http.amc_request = MagicMock(side_effect=[[create_response], [fetch_response]])

        thread = ForumThread.create_for_page(mock_site_no_http, 999)

        assert thread is not None
        assert thread.id == 3001
        create_call_body = mock_site_no_http.amc_request.call_args_list[0][0][0][0]
        assert create_call_body["action"] == "ForumAction"
        assert create_call_body["event"] == "createPageDiscussionThread"
        assert create_call_body["page_id"] == 999

    def test_returns_none_when_thread_id_missing(self, mock_site_no_http: Site) -> None:
        """thread_idが無ければNoneを返す（推測しない）"""
        mock_site_no_http.client.login_check = MagicMock()
        create_response = MagicMock()
        create_response.json.return_value = {"status": "ok"}
        mock_site_no_http.amc_request = MagicMock(return_value=[create_response])

        thread = ForumThread.create_for_page(mock_site_no_http, 999)

        assert thread is None


class TestForumThreadGetFromId:
    """ForumThread.get_from_idのテスト"""

    def test_get_from_id_success(self, mock_site_no_http: Site, forum_thread_detail: dict[str, Any]) -> None:
        """IDからスレッドを取得できる"""
        mock_response = MagicMock()
        mock_response.json.return_value = forum_thread_detail
        mock_site_no_http.amc_request = MagicMock(return_value=[mock_response])

        thread = ForumThread.get_from_id(mock_site_no_http, 3001)
        assert thread.id == 3001
        assert thread.title == "Test Thread Title"
