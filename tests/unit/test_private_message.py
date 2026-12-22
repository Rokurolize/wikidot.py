"""
プライベートメッセージモジュールのユニットテスト

PrivateMessage, PrivateMessageCollection, PrivateMessageInbox, PrivateMessageSentBoxクラスをテストする。
"""

import re
from datetime import datetime, timezone
from typing import Any, cast
from unittest.mock import MagicMock, create_autospec, patch

import pytest
from bs4 import BeautifulSoup

import wikidot.module.private_message as private_message_module
from wikidot.common.exceptions import (
    ForbiddenException,
    LoginRequiredException,
    NoElementException,
    UnexpectedException,
    WikidotStatusCodeException,
)
from wikidot.module.client import Client
from wikidot.module.private_message import (
    Contact,
    PrivateMessage,
    PrivateMessageCollection,
    PrivateMessageInbox,
    PrivateMessageSentBox,
    SiteJoinApplication,
    add_contact,
    add_contact_via_profile,
    get_application_detail_html,
    get_applications,
    get_contacts,
    get_contacts_list_html,
    get_invitation_detail_html,
    get_invitations_html,
    remove_contact,
)
from wikidot.module.user import User


@pytest.fixture
def mock_client():
    """モッククライアント（Clientのspec付き）"""
    client = create_autospec(Client, instance=True)
    client.is_logged_in = True
    client.amc_client = MagicMock()
    client.amc_client.config.retry_batch_size = 50
    client.amc_client.config.retry_max_retries = 3
    return client


@pytest.fixture
def mock_user(mock_client):
    """テスト用の通常ユーザー"""
    return User(
        client=mock_client,
        id=12345,
        name="test-user",
        unix_name="test-user",
        avatar_url="https://www.wikidot.com/avatar.php?userid=12345",
    )


@pytest.fixture
def sender_user(mock_client):
    """テスト用の送信者ユーザー"""
    return User(
        client=mock_client,
        id=11111,
        name="sender",
        unix_name="sender",
        avatar_url="https://www.wikidot.com/avatar.php?userid=11111",
    )


@pytest.fixture
def recipient_user(mock_client):
    """テスト用の受信者ユーザー"""
    return User(
        client=mock_client,
        id=22222,
        name="recipient",
        unix_name="recipient",
        avatar_url="https://www.wikidot.com/avatar.php?userid=22222",
    )


@pytest.fixture
def sample_message(mock_client, mock_user):
    """サンプルメッセージ"""
    return PrivateMessage(
        client=mock_client,
        id=1,
        sender=mock_user,
        recipient=mock_user,
        subject="Test Subject",
        body="Test Body",
        created_at=datetime(2023, 1, 1, 12, 0, 0),
    )


def _message_with_id(source_message: PrivateMessage, message_id: int) -> PrivateMessage:
    return PrivateMessage(
        client=source_message.client,
        id=message_id,
        sender=source_message.sender,
        recipient=source_message.recipient,
        subject=source_message.subject,
        body=source_message.body,
        created_at=source_message.created_at,
    )


def _mutate_retained_message_id(message: PrivateMessage, message_id: object) -> None:
    message.id = cast(Any, message_id)


def _mutate_retained_user_id(user: User, user_id: object) -> None:
    user.id = cast(Any, user_id)


class TestPrivateMessageModuleHelpers:
    def test_parse_message_list_hash_id_rejects_too_large_integer(self) -> None:
        oversized_id = "9" * 5000

        with pytest.raises(NoElementException) as exc_info:
            PrivateMessageCollection._parse_message_list_message_id(
                "dashboard/messages/DMInboxModule",
                1,
                1,
                f"/account/messages#/inbox/{oversized_id}",
            )

        message = str(exc_info.value)
        assert "Message ID is malformed in data-href" in message
        assert "for module: dashboard/messages/DMInboxModule (page=1, row=1)" in message
        assert oversized_id in message

    def test_parse_message_list_path_id_rejects_too_large_integer(self) -> None:
        oversized_id = "9" * 5000

        with pytest.raises(NoElementException) as exc_info:
            PrivateMessageCollection._parse_message_list_message_id(
                "dashboard/messages/DMInboxModule",
                1,
                1,
                f"/account/messages/view/{oversized_id}",
            )

        message = str(exc_info.value)
        assert "Message ID is malformed in data-href" in message
        assert "for module: dashboard/messages/DMInboxModule (page=1, row=1)" in message
        assert oversized_id in message

    def test_parse_message_list_pager_page_rejects_too_large_integer(self) -> None:
        oversized_page = "9" * 5000

        with pytest.raises(NoElementException) as exc_info:
            PrivateMessageCollection._parse_message_list_pager_page(
                "dashboard/messages/DMInboxModule",
                oversized_page,
            )

        message = str(exc_info.value)
        assert "Message list pager page is malformed for module: dashboard/messages/DMInboxModule, page: 1" in message
        assert oversized_page in message


class TestPrivateMessageCollection:
    """PrivateMessageCollectionクラスのテスト"""

    def test_str_representation(self, sample_message):
        """文字列表現のテスト"""
        collection = PrivateMessageCollection([sample_message])
        assert "1 messages" in str(collection)

    def test_iter(self, sample_message):
        """イテレータのテスト"""
        collection = PrivateMessageCollection([sample_message])
        messages = list(collection)
        assert len(messages) == 1
        assert messages[0] == sample_message

    def test_init_defaults_to_empty_collection(self):
        collection = PrivateMessageCollection()

        assert list(collection) == []

    @pytest.mark.parametrize("messages", [True, False, "1", ("1",), 1])
    def test_init_rejects_non_list_messages(self, messages: object):
        """メッセージコレクションの初期化はlistまたはNoneだけ受け付ける"""
        bad_messages: Any = messages

        with pytest.raises(ValueError, match="messages must be a list or None"):
            PrivateMessageCollection(bad_messages)

    @pytest.mark.parametrize("message", [None, True, "1", {"id": 1}])
    def test_init_rejects_non_message_entries(self, message: object):
        """メッセージコレクションの初期化はPrivateMessageだけ受け付ける"""
        with pytest.raises(ValueError, match="messages list entries must be PrivateMessage"):
            PrivateMessageCollection([message])  # type: ignore[list-item]

    def test_find_existing(self, sample_message):
        """存在するメッセージの検索"""
        collection = PrivateMessageCollection([sample_message])
        result = collection.find(1)
        assert result == sample_message

    def test_find_not_existing(self, sample_message):
        """存在しないメッセージの検索"""
        collection = PrivateMessageCollection([sample_message])
        result = collection.find(999)
        assert result is None

    def test_find_accepts_message_with_zero_retained_id(self, sample_message):
        """ゼロの保持済みメッセージIDは検索できる"""
        message = _message_with_id(sample_message, 0)
        collection = PrivateMessageCollection([message])

        assert collection.find(0) is message

    @pytest.mark.parametrize("bad_id", [None, True, "1", 1.0])
    def test_find_rejects_non_integer_ids(self, sample_message, bad_id: object):
        """整数以外のメッセージID検索キーを拒否する"""
        collection = PrivateMessageCollection([sample_message])
        bad_id_value: Any = bad_id

        with pytest.raises(ValueError, match="id must be an integer"):
            collection.find(bad_id_value)

    @pytest.mark.parametrize(
        ("retained_message_id", "lookup_id"),
        [
            (None, 1),
            (True, 1),
            (False, 0),
            ("1", 1),
            (1.0, 1),
            ([], 1),
        ],
    )
    def test_find_rejects_message_with_malformed_retained_ids(
        self,
        sample_message,
        retained_message_id: object,
        lookup_id: int,
    ):
        """保持済みメッセージIDが壊れている場合は検索比較前に拒否する"""
        _mutate_retained_message_id(sample_message, retained_message_id)
        collection = PrivateMessageCollection([sample_message])

        with pytest.raises(ValueError, match="message_id must be an integer"):
            collection.find(lookup_id)

    def test_find_rejects_message_with_negative_retained_id(self, sample_message):
        """保持済みメッセージIDが負数の場合は検索比較前に拒否する"""
        _mutate_retained_message_id(sample_message, -1)
        collection = PrivateMessageCollection([sample_message])

        with pytest.raises(ValueError, match="message_id must be non-negative"):
            collection.find(1)

    def test_from_ids_requires_login(self, mock_client):
        """from_idsはログインが必要"""
        mock_client.is_logged_in = False
        mock_client.login_check.side_effect = LoginRequiredException("Not logged in")

        with pytest.raises(LoginRequiredException):
            PrivateMessageCollection.from_ids(mock_client, [1, 2, 3])

    def test_from_ids_empty_input_skips_login_and_fetch(self, mock_client):
        """空のメッセージIDリストはログイン確認もAMC取得も行わず空コレクションを返す"""
        mock_client.is_logged_in = False
        mock_client.login_check.side_effect = LoginRequiredException("Not logged in")

        result = PrivateMessageCollection.from_ids(mock_client, [])

        assert isinstance(result, PrivateMessageCollection)
        assert len(result) == 0
        mock_client.login_check.assert_not_called()
        mock_client.amc_client.request.assert_not_called()

    def test_from_ids_rejects_non_list_message_ids_before_login(self, mock_client):
        """リストでないメッセージID入力はログイン確認やAMCリクエスト前に拒否する"""
        message_ids: Any = "12"
        mock_client.login_check = MagicMock()
        mock_client.amc_client.request = MagicMock()

        with pytest.raises(ValueError, match="message_ids must be a list"):
            PrivateMessageCollection.from_ids(mock_client, message_ids)

        mock_client.login_check.assert_not_called()
        mock_client.amc_client.request.assert_not_called()

    @pytest.mark.parametrize("message_ids", [[None], [True], ["1"], [1.25]])
    def test_from_ids_rejects_non_integer_message_id_entries_before_login(self, mock_client, message_ids):
        """メッセージIDリスト内の非整数値はログイン確認やAMCリクエスト前に拒否する"""
        bad_message_ids: Any = message_ids
        mock_client.login_check = MagicMock()
        mock_client.amc_client.request = MagicMock()

        with pytest.raises(ValueError, match="message_ids list entries must be integers"):
            PrivateMessageCollection.from_ids(mock_client, bad_message_ids)

        mock_client.login_check.assert_not_called()
        mock_client.amc_client.request.assert_not_called()

    def test_from_ids_rejects_negative_message_id_entries_before_login(self, mock_client):
        """負のメッセージIDはログイン確認やAMCリクエスト前に拒否する"""
        mock_client.login_check = MagicMock()
        mock_client.amc_client.request = MagicMock()

        with pytest.raises(ValueError, match="message_ids list entries must be non-negative"):
            PrivateMessageCollection.from_ids(mock_client, [-1])

        mock_client.login_check.assert_not_called()
        mock_client.amc_client.request.assert_not_called()

    @pytest.mark.parametrize("client", [None, True, "test-client", {"username": "test-user"}, object()])
    def test_from_ids_rejects_malformed_client_before_login(self, client: object):
        """直接メッセージ取得はClient以外の親をログイン確認前に拒否する"""
        bad_client: Any = client

        with pytest.raises(ValueError, match="client must be a Client"):
            PrivateMessageCollection.from_ids(bad_client, [1])

    def test_from_ids_success(self, mock_client, mock_user):
        """from_idsの成功ケース"""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": """
            <div class="pmessage">
                <div class="header">
                    <span class="printuser"><a href="http://www.wikidot.com/user:info/sender" onclick="WIKIDOT.page.listeners.userInfo(11111); return false;">sender</a></span>
                    <span class="printuser"><a href="http://www.wikidot.com/user:info/recipient" onclick="WIKIDOT.page.listeners.userInfo(22222); return false;">recipient</a></span>
                    <span class="subject">Test Subject</span>
                    <span class="odate time_1234567890">01 Jan 2023 12:00</span>
                </div>
                <div class="body">Test Body</div>
            </div>
            """
        }

        mock_client.amc_client.request.return_value = [mock_response]

        with patch("wikidot.module.private_message.user_parser") as mock_user_parser:
            mock_user_parser.return_value = mock_user
            with patch("wikidot.module.private_message.odate_parser") as mock_odate_parser:
                mock_odate_parser.return_value = datetime(2023, 1, 1, 12, 0, 0)

                result = PrivateMessageCollection.from_ids(mock_client, [1])

                assert len(result) == 1
                assert result[0].id == 1

    def test_from_ids_accepts_live_nested_header_metadata(self, mock_client, sender_user, recipient_user):
        """実Wikidotのheader内ネスト構造から送受信者・件名・日時を取得する"""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": """
            <div class="pmessage">
                <div class="header">
                    <div>
                        <span class="printuser"><a href="http://www.wikidot.com/user:info/sender" onclick="WIKIDOT.page.listeners.userInfo(11111); return false;">sender</a></span>
                        <span class="printuser"><a href="http://www.wikidot.com/user:info/recipient" onclick="WIKIDOT.page.listeners.userInfo(22222); return false;">recipient</a></span>
                    </div>
                    <div>
                        <span class="subject">Nested Subject</span>
                        <span class="odate time_1234567890">01 Jan 2023 12:00</span>
                    </div>
                </div>
                <div class="body">Nested Body</div>
            </div>
            """
        }
        mock_client.amc_client.request.return_value = [mock_response]

        with (
            patch("wikidot.module.private_message.user_parser", side_effect=[sender_user, recipient_user]),
            patch("wikidot.module.private_message.odate_parser") as mock_odate_parser,
        ):
            mock_odate_parser.return_value = datetime(2023, 1, 1, 12, 0, 0)

            result = PrivateMessageCollection.from_ids(mock_client, [1])

        assert result[0].sender == sender_user
        assert result[0].recipient == recipient_user
        assert result[0].subject == "Nested Subject"
        assert result[0].body == "Nested Body"

    def test_from_ids_accepts_zero_message_id(self, mock_client, mock_user):
        """ゼロのメッセージIDは整数IDとして扱う"""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": """
            <div class="pmessage">
                <div class="header">
                    <span class="printuser"><a href="http://www.wikidot.com/user:info/sender" onclick="WIKIDOT.page.listeners.userInfo(11111); return false;">sender</a></span>
                    <span class="printuser"><a href="http://www.wikidot.com/user:info/recipient" onclick="WIKIDOT.page.listeners.userInfo(22222); return false;">recipient</a></span>
                    <span class="subject">Test Subject</span>
                    <span class="odate time_1234567890">01 Jan 2023 12:00</span>
                </div>
                <div class="body">Test Body</div>
            </div>
            """
        }
        mock_client.amc_client.request.return_value = [mock_response]

        with (
            patch("wikidot.module.private_message.user_parser", side_effect=[mock_user, mock_user]),
            patch("wikidot.module.private_message.odate_parser") as mock_odate_parser,
        ):
            mock_odate_parser.return_value = datetime(2023, 1, 1, 12, 0, 0)

            result = PrivateMessageCollection.from_ids(mock_client, [0])

        assert len(result) == 1
        assert result[0].id == 0
        assert mock_client.amc_client.request.call_args.args[0][0]["item"] == 0

    def test_from_ids_ignores_body_header_markup(self, mock_client, sender_user, recipient_user):
        """本文内のheader風マークアップを送受信者メタデータとして扱わない"""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": """
            <div class="pmessage">
                <div class="header">
                    <span class="printuser"><a href="http://www.wikidot.com/user:info/sender" onclick="WIKIDOT.page.listeners.userInfo(11111); return false;">sender</a></span>
                    <span class="printuser"><a href="http://www.wikidot.com/user:info/recipient" onclick="WIKIDOT.page.listeners.userInfo(22222); return false;">recipient</a></span>
                    <span class="subject">Test Subject</span>
                    <span class="odate time_1234567890">01 Jan 2023 12:00</span>
                </div>
                <div class="body">
                    Test Body
                    <div class="header">
                        <span class="printuser"><a href="http://www.wikidot.com/user:info/content-user" onclick="WIKIDOT.page.listeners.userInfo(33333); return false;">content-user</a></span>
                    </div>
                </div>
            </div>
            """
        }
        mock_client.amc_client.request.return_value = [mock_response]

        with (
            patch(
                "wikidot.module.private_message.user_parser", side_effect=[sender_user, recipient_user]
            ) as mock_user_parser,
            patch("wikidot.module.private_message.odate_parser") as mock_odate_parser,
        ):
            mock_odate_parser.return_value = datetime(2023, 1, 1, 12, 0, 0)

            result = PrivateMessageCollection.from_ids(mock_client, [1])

        assert len(result) == 1
        assert result[0].sender == sender_user
        assert result[0].recipient == recipient_user
        assert result[0].subject == "Test Subject"
        assert "Test Body" in result[0].body
        assert mock_user_parser.call_count == 2

    def test_from_ids_preserves_body_text_spacing(self, mock_client, mock_user):
        """本文内の段落や装飾タグのテキストを連結しない"""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": """
            <div class="pmessage">
                <div class="header">
                    <span class="printuser"><a href="http://www.wikidot.com/user:info/sender" onclick="WIKIDOT.page.listeners.userInfo(11111); return false;">sender</a></span>
                    <span class="printuser"><a href="http://www.wikidot.com/user:info/recipient" onclick="WIKIDOT.page.listeners.userInfo(22222); return false;">recipient</a></span>
                    <span class="subject">Test Subject</span>
                    <span class="odate time_1234567890">01 Jan 2023 12:00</span>
                </div>
                <div class="body"><p>First <span>message</span></p><p>Second message</p></div>
            </div>
            """
        }
        mock_client.amc_client.request.return_value = [mock_response]

        with (
            patch("wikidot.module.private_message.user_parser", side_effect=[mock_user, mock_user]),
            patch("wikidot.module.private_message.odate_parser") as mock_odate_parser,
        ):
            mock_odate_parser.return_value = datetime(2023, 1, 1, 12, 0, 0)

            result = PrivateMessageCollection.from_ids(mock_client, [1])

        assert len(result) == 1
        assert result[0].body == "First message Second message"

    def test_from_ids_preserves_subject_text_spacing(self, mock_client, mock_user):
        """件名内の装飾タグや隣接要素のテキストを連結しない"""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": """
            <div class="pmessage">
                <div class="header">
                    <span class="printuser"><a href="http://www.wikidot.com/user:info/sender" onclick="WIKIDOT.page.listeners.userInfo(11111); return false;">sender</a></span>
                    <span class="printuser"><a href="http://www.wikidot.com/user:info/recipient" onclick="WIKIDOT.page.listeners.userInfo(22222); return false;">recipient</a></span>
                    <span class="subject"><span>First <em>Part</em></span><span>Subject</span></span>
                    <span class="odate time_1234567890">01 Jan 2023 12:00</span>
                </div>
                <div class="body">Test Body</div>
            </div>
            """
        }
        mock_client.amc_client.request.return_value = [mock_response]

        with (
            patch("wikidot.module.private_message.user_parser", side_effect=[mock_user, mock_user]),
            patch("wikidot.module.private_message.odate_parser") as mock_odate_parser,
        ):
            mock_odate_parser.return_value = datetime(2023, 1, 1, 12, 0, 0)

            result = PrivateMessageCollection.from_ids(mock_client, [1])

        assert len(result) == 1
        assert result[0].subject == "First Part Subject"

    def test_from_ids_retries_transient_detail_failures(self, mock_client, mock_user):
        """一時的なAMC失敗後にメッセージ詳細取得をリトライする"""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": """
            <div class="pmessage">
                <div class="header">
                    <span class="printuser"><a href="http://www.wikidot.com/user:info/sender" onclick="WIKIDOT.page.listeners.userInfo(11111); return false;">sender</a></span>
                    <span class="printuser"><a href="http://www.wikidot.com/user:info/recipient" onclick="WIKIDOT.page.listeners.userInfo(22222); return false;">recipient</a></span>
                    <span class="subject">Test Subject</span>
                    <span class="odate time_1234567890">01 Jan 2023 12:00</span>
                </div>
                <div class="body">Test Body</div>
            </div>
            """
        }

        mock_client.amc_client.request.side_effect = [(RuntimeError("temporary failure"),), (mock_response,)]

        with patch("wikidot.module.private_message.user_parser") as mock_user_parser:
            mock_user_parser.return_value = mock_user
            with patch("wikidot.module.private_message.odate_parser") as mock_odate_parser:
                mock_odate_parser.return_value = datetime(2023, 1, 1, 12, 0, 0)

                result = PrivateMessageCollection.from_ids(mock_client, [1])

        assert len(result) == 1
        assert mock_client.amc_client.request.call_count == 2

    def test_from_ids_deduplicates_duplicate_message_ids_preserving_order(self, mock_client, mock_user):
        """from_idsは重複IDの公開順序を保ったまま詳細リクエストを重複排除する"""

        def message_response(subject: str) -> MagicMock:
            mock_response = MagicMock()
            mock_response.json.return_value = {
                "body": f"""
                <div class="pmessage">
                    <div class="header">
                        <span class="printuser"><a href="http://www.wikidot.com/user:info/sender" onclick="WIKIDOT.page.listeners.userInfo(11111); return false;">sender</a></span>
                        <span class="printuser"><a href="http://www.wikidot.com/user:info/recipient" onclick="WIKIDOT.page.listeners.userInfo(22222); return false;">recipient</a></span>
                        <span class="subject">{subject}</span>
                        <span class="odate time_1234567890">01 Jan 2023 12:00</span>
                    </div>
                    <div class="body">Test Body</div>
                </div>
                """
            }
            return mock_response

        first_response = message_response("First Subject")
        second_response = message_response("Second Subject")
        mock_client.amc_client.request.return_value = [first_response, second_response]

        with patch("wikidot.module.private_message.user_parser") as mock_user_parser:
            mock_user_parser.return_value = mock_user
            with patch("wikidot.module.private_message.odate_parser") as mock_odate_parser:
                mock_odate_parser.return_value = datetime(2023, 1, 1, 12, 0, 0)

                result = PrivateMessageCollection.from_ids(mock_client, [1, 1, 2])

        requested_bodies = mock_client.amc_client.request.call_args[0][0]
        assert [body["item"] for body in requested_bodies] == [1, 2]
        assert [message.id for message in result] == [1, 1, 2]
        assert [message.subject for message in result] == ["First Subject", "First Subject", "Second Subject"]
        assert result[0] is not result[1]
        assert first_response.json.call_count == 1
        assert second_response.json.call_count == 1
        assert mock_user_parser.call_count == 4
        assert mock_odate_parser.call_count == 2

    def test_from_ids_no_message_is_recorded_as_failure(self, mock_client):
        """no_message応答は全体を失敗させずfailuresに記録される"""
        from wikidot.common.exceptions import WikidotStatusCodeException

        mock_exception = WikidotStatusCodeException("no_message", "No message found")
        mock_exception.status_code = "no_message"

        mock_client.amc_client.request.return_value = [mock_exception]

        result = PrivateMessageCollection.from_ids(mock_client, [1])

        assert len(result) == 0
        assert len(result.failures) == 1
        assert result.failures[0].id == 1
        assert isinstance(result.failures[0].error, ForbiddenException)

    def test_from_ids_raises_when_detail_retry_is_exhausted(self, mock_client):
        """メッセージ詳細のリトライが尽きた場合は明示的に例外を出す"""
        mock_client.amc_client.config.retry_max_retries = 1
        mock_client.amc_client.request.return_value = (RuntimeError("temporary failure"),)

        with pytest.raises(
            UnexpectedException,
            match=("Cannot retrieve private message for module: dashboard/messages/DMViewMessageModule, message: 1"),
        ):
            PrivateMessage.from_id(mock_client, 1)

        assert mock_client.amc_client.request.call_count == 2

    @pytest.mark.parametrize("batch_size", [None, True, False, "2", 1.5, 0, -1])
    def test_from_ids_rejects_invalid_retry_batch_size_before_request(self, mock_client, batch_size: object):
        """不正なリトライbatch_size設定はAMCリクエスト前に拒否する"""
        mock_client.amc_client.config.retry_batch_size = batch_size
        mock_client.amc_client.request = MagicMock()

        with pytest.raises(ValueError, match="batch_size must be a positive integer"):
            PrivateMessageCollection.from_ids(mock_client, [1])

        mock_client.amc_client.request.assert_not_called()

    @pytest.mark.parametrize("max_retries", [None, True, False, "1", -1, 1.5])
    def test_from_ids_rejects_invalid_retry_max_retries_before_request(self, mock_client, max_retries: object):
        """不正なリトライmax_retries設定はAMCリクエスト前に拒否する"""
        mock_client.amc_client.config.retry_max_retries = max_retries
        mock_client.amc_client.request = MagicMock()

        with pytest.raises(ValueError, match="max_retries must be a non-negative integer"):
            PrivateMessageCollection.from_ids(mock_client, [1])

        mock_client.amc_client.request.assert_not_called()

    def test_from_ids_mismatched_retry_response_count_includes_batch_context(self, mock_client):
        """リトライ結果件数が要求件数と違う場合はbatch文脈付きで失敗する"""
        mock_client.amc_client.config.retry_batch_size = 2
        mock_client.amc_client.config.retry_max_retries = 1
        mock_client.amc_client.request.side_effect = [
            (RuntimeError("temporary-1"), RuntimeError("temporary-2")),
            (MagicMock(),),
        ]

        with pytest.raises(
            UnexpectedException,
            match=(
                r"Private message retry response count mismatch "
                r"\(expected=2, actual=1, batch_start=0, attempt=1\)"
            ),
        ):
            PrivateMessageCollection.from_ids(mock_client, [1, 2])

    def test_from_ids_rejects_non_sequence_retry_response_count(self, mock_client):
        mock_client.amc_client.request.return_value = RuntimeError("not a response tuple")

        with pytest.raises(
            UnexpectedException,
            match=(
                r"Private message retry response count mismatch "
                r"\(expected=1, actual=RuntimeError, batch_start=0, attempt=0\)"
            ),
        ):
            PrivateMessageCollection.from_ids(mock_client, [1])

    def test_from_ids_uses_retry_defaults_when_config_attrs_are_missing(self, mock_client, mock_user):
        """リトライ設定属性がないconfigでは既存のデフォルト値を使う"""
        mock_client.amc_client.config = object()
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": """
            <div class="pmessage">
                <div class="header">
                    <span class="printuser"><a href="http://www.wikidot.com/user:info/sender" onclick="WIKIDOT.page.listeners.userInfo(11111); return false;">sender</a></span>
                    <span class="printuser"><a href="http://www.wikidot.com/user:info/recipient" onclick="WIKIDOT.page.listeners.userInfo(22222); return false;">recipient</a></span>
                    <span class="subject">Test Subject</span>
                    <span class="odate time_1234567890">01 Jan 2023 12:00</span>
                </div>
                <div class="body">Test Body</div>
            </div>
            """
        }
        mock_client.amc_client.request.return_value = [mock_response]

        with patch("wikidot.module.private_message.user_parser") as mock_user_parser:
            mock_user_parser.return_value = mock_user
            with patch("wikidot.module.private_message.odate_parser") as mock_odate_parser:
                mock_odate_parser.return_value = datetime(2023, 1, 1, 12, 0, 0)

                result = PrivateMessageCollection.from_ids(mock_client, [1])

        assert len(result) == 1
        assert mock_client.amc_client.request.call_count == 1

    def test_user_onclick_value_falls_back_to_text_without_anchor(self) -> None:
        elem = BeautifulSoup('<span class="printuser">Broken User</span>', "lxml").select_one("span")
        assert elem is not None

        assert private_message_module._user_onclick_value(elem) == "Broken User"

    def test_user_onclick_value_falls_back_to_text_when_anchor_has_no_onclick(self) -> None:
        elem = BeautifulSoup('<span class="printuser"><a href="#">Broken User</a></span>', "lxml").select_one("span")
        assert elem is not None

        assert private_message_module._user_onclick_value(elem) == "Broken User"

    def test_from_ids_reraises_generic_detail_exception_response(self, mock_client):
        mock_client.amc_client.config.retry_max_retries = 0
        mock_client.amc_client.request.return_value = (ForbiddenException("no access"),)

        with pytest.raises(ForbiddenException, match="no access"):
            PrivateMessage.from_id(mock_client, 1)

    def test_from_ids_reraises_non_no_message_status_exception_response(self, mock_client):
        status_exception = WikidotStatusCodeException("bad request", "bad_request")

        with (
            patch.object(PrivateMessageCollection, "_amc_request_with_retry", return_value=(status_exception,)),
            pytest.raises(WikidotStatusCodeException) as exc_info,
        ):
            PrivateMessage.from_id(mock_client, 1)

        assert exc_info.value.status_code == "bad_request"

    def test_from_ids_missing_message_element_includes_module_message_context(self, mock_client):
        mock_response = MagicMock()
        mock_response.json.return_value = {"body": "<div class='not-message'></div>"}
        mock_client.amc_client.request.return_value = [mock_response]

        with pytest.raises(
            NoElementException,
            match="Message element is not found for module: dashboard/messages/DMViewMessageModule, message: 1",
        ):
            PrivateMessage.from_id(mock_client, 1)

    def test_from_ids_missing_message_header_includes_module_message_context(self, mock_client):
        mock_response = MagicMock()
        mock_response.json.return_value = {"body": "<div class='pmessage'><div class='body'>Test Body</div></div>"}
        mock_client.amc_client.request.return_value = [mock_response]

        with pytest.raises(
            NoElementException,
            match="Message header element is not found for module: dashboard/messages/DMViewMessageModule, message: 1",
        ):
            PrivateMessage.from_id(mock_client, 1)

    def test_from_ids_missing_sender_or_recipient_raises(self, mock_client):
        """送受信者要素が欠けたメッセージ詳細はNoElementException"""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": """
            <div class="pmessage">
                <div class="header">
                    <span class="printuser"><a href="http://www.wikidot.com/user:info/sender" onclick="WIKIDOT.page.listeners.userInfo(11111); return false;">sender</a></span>
                    <span class="subject">Test Subject</span>
                </div>
                <div class="body">Test Body</div>
            </div>
            """
        }
        mock_client.amc_client.request.return_value = [mock_response]

        with pytest.raises(
            NoElementException,
            match=(
                "Expected sender and recipient elements for module: dashboard/messages/DMViewMessageModule, message: 1"
            ),
        ):
            PrivateMessage.from_id(mock_client, 1)

    def test_from_ids_malformed_recipient_user_includes_module_message_field_and_value_context(self, mock_client):
        """メッセージ詳細の受信者値不正はparser例外ではなく文脈付きNoElementException"""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": """
            <div class="pmessage">
                <div class="header">
                    <span class="printuser"><a href="http://www.wikidot.com/user:info/sender" onclick="WIKIDOT.page.listeners.userInfo(11111); return false;">sender</a></span>
                    <span class="printuser"><a href="http://www.wikidot.com/user:info/recipient" onclick="WIKIDOT.page.listeners.userInfo(latest); return false;">recipient</a></span>
                    <span class="subject">Test Subject</span>
                    <span class="odate time_1234567890">01 Jan 2023 12:00</span>
                </div>
                <div class="body">Test Body</div>
            </div>
            """
        }
        mock_client.amc_client.request.return_value = [mock_response]

        with pytest.raises(NoElementException) as exc_info:
            PrivateMessage.from_id(mock_client, 1)

        assert str(exc_info.value) == (
            "Message recipient user is malformed for module: dashboard/messages/DMViewMessageModule, "
            "message: 1, field=recipient, value=WIKIDOT.page.listeners.userInfo(latest); return false;"
        )

    def test_from_ids_missing_detail_response_body_includes_module_and_message_context(self, mock_client):
        """メッセージ詳細レスポンスのbody欠損はmodule/message文脈付きNoElementException"""
        mock_response = MagicMock()
        mock_response.json.return_value = {}
        mock_client.amc_client.request.return_value = [mock_response]

        with pytest.raises(
            NoElementException,
            match=("Message response body is not found for module: dashboard/messages/DMViewMessageModule, message: 1"),
        ):
            PrivateMessage.from_id(mock_client, 1)

    def test_from_ids_malformed_detail_response_body_type_includes_module_message_and_type_context(self, mock_client):
        """メッセージ詳細レスポンスのbody型不正は低レベルparser例外ではなく文脈付きNoElementException"""
        mock_response = MagicMock()
        mock_response.json.return_value = {"body": ["not-html"]}
        mock_client.amc_client.request.return_value = [mock_response]

        with pytest.raises(
            NoElementException,
            match=(
                r"Message response body is malformed for module: dashboard/messages/DMViewMessageModule, "
                r"message: 1 \(field=body, expected=str, actual=list\)"
            ),
        ):
            PrivateMessage.from_id(mock_client, 1)

    def test_from_ids_malformed_detail_response_payload_type_includes_module_message_and_type_context(
        self, mock_client
    ):
        """メッセージ詳細レスポンスpayload型不正は文脈付きNoElementException"""
        mock_response = MagicMock()
        mock_response.json.return_value = ["not", "a", "mapping"]
        mock_client.amc_client.request.return_value = [mock_response]

        with pytest.raises(
            NoElementException,
            match=(
                r"Message response payload is malformed for module: dashboard/messages/DMViewMessageModule, "
                r"message: 1 \(expected=dict, actual=list\)"
            ),
        ):
            PrivateMessage.from_id(mock_client, 1)

    def test_from_ids_missing_odate_includes_module_message_and_field_context(self, mock_client):
        """メッセージ詳細の日時要素欠損はepoch補完ではなく文脈付きNoElementException"""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": """
            <div class="pmessage">
                <div class="header">
                    <span class="printuser"><a href="http://www.wikidot.com/user:info/sender" onclick="WIKIDOT.page.listeners.userInfo(11111); return false;">sender</a></span>
                    <span class="printuser"><a href="http://www.wikidot.com/user:info/recipient" onclick="WIKIDOT.page.listeners.userInfo(22222); return false;">recipient</a></span>
                    <span class="subject">Test Subject</span>
                </div>
                <div class="body">Test Body</div>
            </div>
            """
        }
        mock_client.amc_client.request.return_value = [mock_response]

        with pytest.raises(
            NoElementException,
            match=(
                "Message odate element is not found for module: dashboard/messages/DMViewMessageModule, "
                "message: 1, field=odate"
            ),
        ):
            PrivateMessage.from_id(mock_client, 1)

    def test_from_ids_malformed_odate_includes_module_message_field_and_value_context(self, mock_client):
        """メッセージ詳細の日時値不正はparser例外ではなく文脈付きNoElementException"""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": """
            <div class="pmessage">
                <div class="header">
                    <span class="printuser"><a href="http://www.wikidot.com/user:info/sender" onclick="WIKIDOT.page.listeners.userInfo(11111); return false;">sender</a></span>
                    <span class="printuser"><a href="http://www.wikidot.com/user:info/recipient" onclick="WIKIDOT.page.listeners.userInfo(22222); return false;">recipient</a></span>
                    <span class="subject">Test Subject</span>
                    <span class="odate time_latest">not a time</span>
                </div>
                <div class="body">Test Body</div>
            </div>
            """
        }
        mock_client.amc_client.request.return_value = [mock_response]

        with pytest.raises(
            NoElementException,
            match=(
                "Message odate value is malformed for module: dashboard/messages/DMViewMessageModule, "
                "message: 1, field=odate, value=time_latest"
            ),
        ):
            PrivateMessage.from_id(mock_client, 1)

    def test_from_ids_missing_subject_includes_module_message_and_field_context(self, mock_client):
        """メッセージ詳細の件名要素欠損は空文字補完ではなく文脈付きNoElementException"""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": """
            <div class="pmessage">
                <div class="header">
                    <span class="printuser"><a href="http://www.wikidot.com/user:info/sender" onclick="WIKIDOT.page.listeners.userInfo(11111); return false;">sender</a></span>
                    <span class="printuser"><a href="http://www.wikidot.com/user:info/recipient" onclick="WIKIDOT.page.listeners.userInfo(22222); return false;">recipient</a></span>
                    <span class="odate time_1234567890">01 Jan 2023 12:00</span>
                </div>
                <div class="body">Test Body</div>
            </div>
            """
        }
        mock_client.amc_client.request.return_value = [mock_response]

        with pytest.raises(
            NoElementException,
            match=(
                "Message subject element is not found for module: dashboard/messages/DMViewMessageModule, "
                "message: 1, field=subject"
            ),
        ):
            PrivateMessage.from_id(mock_client, 1)

    def test_from_ids_missing_body_includes_module_message_and_field_context(self, mock_client):
        """メッセージ詳細の本文要素欠損は空文字補完ではなく文脈付きNoElementException"""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": """
            <div class="pmessage">
                <div class="header">
                    <span class="printuser"><a href="http://www.wikidot.com/user:info/sender" onclick="WIKIDOT.page.listeners.userInfo(11111); return false;">sender</a></span>
                    <span class="printuser"><a href="http://www.wikidot.com/user:info/recipient" onclick="WIKIDOT.page.listeners.userInfo(22222); return false;">recipient</a></span>
                    <span class="subject">Test Subject</span>
                    <span class="odate time_1234567890">01 Jan 2023 12:00</span>
                </div>
            </div>
            """
        }
        mock_client.amc_client.request.return_value = [mock_response]

        with pytest.raises(
            NoElementException,
            match=(
                "Message body element is not found for module: dashboard/messages/DMViewMessageModule, "
                "message: 1, field=body"
            ),
        ):
            PrivateMessage.from_id(mock_client, 1)

    def test_acquire_missing_first_page_response_body_includes_module_and_page_context(self, mock_client):
        """一覧初回ページレスポンスのbody欠損はmodule/page文脈付きNoElementException"""
        mock_response = MagicMock()
        mock_response.json.return_value = {}
        mock_client.amc_client.request.return_value = [mock_response]

        with (
            patch.object(PrivateMessageCollection, "from_ids") as mock_from_ids,
            pytest.raises(
                NoElementException,
                match="Message list response body is not found for module: dashboard/messages/DMInboxModule, page: 1",
            ),
        ):
            PrivateMessageInbox.acquire(mock_client)

        mock_from_ids.assert_not_called()

    def test_acquire_malformed_first_page_response_body_type_includes_module_page_and_type_context(self, mock_client):
        """一覧初回ページレスポンスのbody型不正は低レベルparser例外ではなく文脈付きNoElementException"""
        mock_response = MagicMock()
        mock_response.json.return_value = {"body": 123}
        mock_client.amc_client.request.return_value = [mock_response]

        with (
            patch.object(PrivateMessageCollection, "from_ids") as mock_from_ids,
            pytest.raises(
                NoElementException,
                match=(
                    r"Message list response body is malformed for module: dashboard/messages/DMInboxModule, "
                    r"page: 1 \(field=body, expected=str, actual=int\)"
                ),
            ),
        ):
            PrivateMessageInbox.acquire(mock_client)

        mock_from_ids.assert_not_called()

    def test_acquire_malformed_first_page_response_payload_type_includes_module_page_and_type_context(
        self, mock_client
    ):
        """一覧初回ページレスポンスpayload型不正は文脈付きNoElementException"""
        mock_response = MagicMock()
        mock_response.json.return_value = ["not", "a", "mapping"]
        mock_client.amc_client.request.return_value = [mock_response]

        with (
            patch.object(PrivateMessageCollection, "from_ids") as mock_from_ids,
            pytest.raises(
                NoElementException,
                match=(
                    r"Message list response payload is malformed for module: dashboard/messages/DMInboxModule, "
                    r"page: 1 \(expected=dict, actual=list\)"
                ),
            ),
        ):
            PrivateMessageInbox.acquire(mock_client)

        mock_from_ids.assert_not_called()

    def test_acquire_missing_message_href_raises(self, mock_client):
        """メッセージ行のdata-href欠損はNoElementException"""
        mock_response = MagicMock()
        mock_response.json.return_value = {"body": '<table><tr class="message"></tr></table>'}
        mock_client.amc_client.request.return_value = [mock_response]

        with pytest.raises(
            NoElementException,
            match=r"Message data-href attribute is not found for module: dashboard/messages/DMInboxModule "
            r"\(page=1, row=1\)",
        ):
            PrivateMessageCollection._acquire(mock_client, "dashboard/messages/DMInboxModule")

    def test_acquire_malformed_message_href_raises(self, mock_client):
        """メッセージ行のdata-hrefにIDがなければNoElementException"""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": '<table><tr class="message" data-href="/account/messages/view"></tr></table>'
        }
        mock_client.amc_client.request.return_value = [mock_response]

        with pytest.raises(
            NoElementException,
            match=r"Message ID is not found in data-href: /account/messages/view "
            r"for module: dashboard/messages/DMInboxModule \(page=1, row=1\)",
        ):
            PrivateMessageCollection._acquire(mock_client, "dashboard/messages/DMInboxModule")

    def test_acquire_rejects_message_href_with_embedded_id_segment(self, mock_client):
        """メッセージ行のdata-href内IDが非IDセグメントに埋め込まれていればNoElementException"""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": '<table><tr class="message" data-href="/account/messages/view/message-123"></tr></table>'
        }
        mock_client.amc_client.request.return_value = [mock_response]

        with (
            patch.object(PrivateMessageCollection, "from_ids") as mock_from_ids,
            pytest.raises(
                NoElementException,
                match=r"Message ID is malformed in data-href: /account/messages/view/message-123 "
                r"for module: dashboard/messages/DMInboxModule \(page=1, row=1\)",
            ),
        ):
            PrivateMessageCollection._acquire(mock_client, "dashboard/messages/DMInboxModule")

        mock_from_ids.assert_not_called()

    @pytest.mark.parametrize(
        "data_href",
        [
            "http://example.com/account/messages/view/123",
            "https://other-site.wikidot.com/account/messages/view/123",
            "http:account/messages/view/123",
            "javascript:/account/messages/view/123",
            "javascript:#/sent/123",
            "mailto:account/messages/view/123",
            "https://evil.example/#/inbox/123",
            "http://[::1/account/messages/view/123",
            "/account/messages/read/123",
            "/other/messages/view/123",
        ],
    )
    def test_acquire_rejects_malformed_message_href_routes(self, mock_client, data_href: str):
        """メッセージdata-hrefがWikidotダッシュボード閲覧経路でない場合は埋め込みIDを採用しない"""
        mock_response = MagicMock()
        mock_response.json.return_value = {"body": f'<table><tr class="message" data-href="{data_href}"></tr></table>'}
        mock_client.amc_client.request.return_value = [mock_response]

        with (
            patch.object(PrivateMessageCollection, "from_ids") as mock_from_ids,
            pytest.raises(
                NoElementException,
                match=rf"Message ID is malformed in data-href: {re.escape(data_href)} "
                r"for module: dashboard/messages/DMInboxModule \(page=1, row=1\)",
            ),
        ):
            PrivateMessageCollection._acquire(mock_client, "dashboard/messages/DMInboxModule")

        mock_from_ids.assert_not_called()

    def test_acquire_preserves_wikidot_absolute_message_href(self, mock_client):
        """Wikidotダッシュボードの絶対URL data-href は既存どおりメッセージIDとして扱う"""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": (
                '<table><tr class="message" '
                'data-href="https://www.wikidot.com/account/messages/view/123?from=list#row"></tr></table>'
            )
        }
        mock_client.amc_client.request.return_value = [mock_response]

        with patch.object(
            PrivateMessageCollection, "from_ids", return_value=PrivateMessageCollection([])
        ) as mock_from_ids:
            PrivateMessageCollection._acquire(mock_client, "dashboard/messages/DMInboxModule")

        mock_from_ids.assert_called_once_with(mock_client, [123])

    @pytest.mark.parametrize(
        "data_href",
        ["#/sent/123", "#/inbox/123", "https://www.wikidot.com/#/inbox/123", "/account/messages#/sent/123"],
    )
    def test_acquire_accepts_live_hash_message_href(self, mock_client, data_href: str):
        """実Wikidotのhash形式data-hrefからメッセージIDを取得する"""
        mock_response = MagicMock()
        mock_response.json.return_value = {"body": f'<table><tr class="message" data-href="{data_href}"></tr></table>'}
        mock_client.amc_client.request.return_value = [mock_response]

        with patch.object(
            PrivateMessageCollection, "from_ids", return_value=PrivateMessageCollection([])
        ) as mock_from_ids:
            PrivateMessageCollection._acquire(mock_client, "dashboard/messages/DMSentModule")

        mock_from_ids.assert_called_once_with(mock_client, [123])

    def test_acquire_rejects_non_ascii_digit_message_href_id(self, mock_client):
        """メッセージdata-hrefのIDはUnicode数字を通常IDへ正規化しない"""
        fullwidth_message_id = "\uff11\uff12\uff13"
        data_href = f"/account/messages/view/{fullwidth_message_id}"
        mock_response = MagicMock()
        mock_response.json.return_value = {"body": f'<table><tr class="message" data-href="{data_href}"></tr></table>'}
        mock_client.amc_client.request.return_value = [mock_response]

        with (
            patch.object(PrivateMessageCollection, "from_ids") as mock_from_ids,
            pytest.raises(
                NoElementException,
                match=rf"Message ID is malformed in data-href: {re.escape(data_href)} "
                r"for module: dashboard/messages/DMInboxModule \(page=1, row=1\)",
            ),
        ):
            PrivateMessageCollection._acquire(mock_client, "dashboard/messages/DMInboxModule")

        mock_from_ids.assert_not_called()

    def test_acquire_ignores_non_numeric_pager_targets(self, mock_client):
        """数値ページがないpagerでは単一ページとして扱う"""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": """
            <div class="pager"><span class="target">next</span></div>
            <table><tr class="message" data-href="/account/messages/view/123"></tr></table>
            """
        }
        mock_client.amc_client.request.return_value = [mock_response]

        with patch.object(
            PrivateMessageCollection, "from_ids", return_value=PrivateMessageCollection([])
        ) as mock_from_ids:
            PrivateMessageCollection._acquire(mock_client, "dashboard/messages/DMInboxModule")

        mock_from_ids.assert_called_once_with(mock_client, [123])

    def test_acquire_rejects_non_ascii_digit_pager_target(self, mock_client):
        """一覧pagerのUnicode数字を通常ページ番号へ正規化しない"""
        fullwidth_page = "\uff12"
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": f"""
            <div class="pager"><span class="target">1</span><span class="target">{fullwidth_page}</span></div>
            <table><tr class="message" data-href="/account/messages/view/123"></tr></table>
            """
        }
        mock_client.amc_client.request.return_value = [mock_response]

        with (
            patch.object(PrivateMessageCollection, "from_ids") as mock_from_ids,
            pytest.raises(
                NoElementException,
                match=rf"Message list pager page is malformed for module: dashboard/messages/DMInboxModule, "
                rf"page: 1 \(field=page, value={re.escape(fullwidth_page)}\)",
            ),
        ):
            PrivateMessageCollection._acquire(mock_client, "dashboard/messages/DMInboxModule")

        assert mock_client.amc_client.request.call_count == 1
        mock_from_ids.assert_not_called()

    def test_acquire_reuses_first_page_body_for_message_ids(self, mock_client):
        """1ページ目の一覧レスポンスbodyをページャ判定とメッセージID抽出で再利用する"""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": """
            <div class="pager"><span class="target">next</span></div>
            <table><tr class="message" data-href="/account/messages/view/123"></tr></table>
            """
        }
        mock_client.amc_client.request.return_value = [mock_response]

        with patch.object(
            PrivateMessageCollection, "from_ids", return_value=PrivateMessageCollection([])
        ) as mock_from_ids:
            PrivateMessageInbox.acquire(mock_client)

        mock_from_ids.assert_called_once_with(mock_client, [123])
        assert mock_response.json.call_count == 1

    def test_acquire_ignores_message_row_pager_markup(self, mock_client):
        """メッセージ行内のpager風マークアップをページネーションとして扱わない"""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": """
            <table>
                <tr class="message" data-href="/account/messages/view/123">
                    <td>
                        Test message preview
                        <div class="pager"><span class="target">1</span><span class="target">2</span></div>
                    </td>
                </tr>
            </table>
            """
        }
        mock_client.amc_client.request.return_value = [mock_response]

        with patch.object(
            PrivateMessageCollection, "from_ids", return_value=PrivateMessageCollection([])
        ) as mock_from_ids:
            PrivateMessageCollection._acquire(mock_client, "dashboard/messages/DMInboxModule")

        assert mock_client.amc_client.request.call_count == 1
        mock_from_ids.assert_called_once_with(mock_client, [123])

    def test_acquire_ignores_nested_message_row_markup(self, mock_client):
        """メッセージ行内のmessage行風マークアップを別メッセージとして扱わない"""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": """
            <table>
                <tr class="message" data-href="/account/messages/view/123">
                    <td>
                        Test message preview
                        <table>
                            <tr class="message" data-href="/account/messages/view/999"></tr>
                        </table>
                    </td>
                </tr>
            </table>
            """
        }
        mock_client.amc_client.request.return_value = [mock_response]

        with patch.object(
            PrivateMessageCollection, "from_ids", return_value=PrivateMessageCollection([])
        ) as mock_from_ids:
            PrivateMessageCollection._acquire(mock_client, "dashboard/messages/DMInboxModule")

        mock_from_ids.assert_called_once_with(mock_client, [123])

    def test_acquire_retries_transient_first_page_failures(self, mock_client):
        """一時的なAMC失敗後にメッセージ一覧の初回ページをリトライする"""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": '<table><tr class="message" data-href="/account/messages/view/123"></tr></table>'
        }
        mock_client.amc_client.request.side_effect = [(RuntimeError("temporary failure"),), (mock_response,)]

        with patch.object(
            PrivateMessageCollection, "from_ids", return_value=PrivateMessageCollection([])
        ) as mock_from_ids:
            PrivateMessageInbox.acquire(mock_client)

        assert mock_client.amc_client.request.call_count == 2
        mock_from_ids.assert_called_once_with(mock_client, [123])

    def test_acquire_raises_when_first_page_retry_is_exhausted(self, mock_client):
        """初回ページのリトライが尽きた場合はmodule/page付きで失敗する"""
        mock_client.amc_client.config.retry_max_retries = 1
        mock_client.amc_client.request.return_value = (RuntimeError("temporary failure"),)

        with (
            patch.object(PrivateMessageCollection, "from_ids") as mock_from_ids,
            pytest.raises(
                UnexpectedException,
                match="Cannot retrieve private messages for module: dashboard/messages/DMInboxModule, page: 1",
            ),
        ):
            PrivateMessageInbox.acquire(mock_client)

        mock_from_ids.assert_not_called()
        assert mock_client.amc_client.request.call_count == 2

    def test_acquire_reraises_first_page_exception_response(self, mock_client):
        """初回ページ取得が例外レスポンスを返した場合はその例外を送出する"""
        mock_client.amc_client.config.retry_max_retries = 0
        mock_client.amc_client.request.return_value = (ForbiddenException("first page forbidden"),)

        with (
            patch.object(PrivateMessageCollection, "from_ids") as mock_from_ids,
            pytest.raises(ForbiddenException, match="first page forbidden"),
        ):
            PrivateMessageInbox.acquire(mock_client)

        mock_from_ids.assert_not_called()

    def test_acquire_deduplicates_message_ids_preserving_order(self, mock_client):
        """ページをまたいで重複したメッセージIDは詳細取得前に順序保持で重複排除する"""
        first_response = MagicMock()
        first_response.json.return_value = {
            "body": """
            <div class="pager"><span class="target">1</span><span class="target">2</span></div>
            <table>
                <tr class="message" data-href="/account/messages/view/123"></tr>
            </table>
            """
        }
        second_response = MagicMock()
        second_response.json.return_value = {
            "body": """
            <table>
                <tr class="message" data-href="/account/messages/view/123"></tr>
                <tr class="message" data-href="/account/messages/view/456"></tr>
            </table>
            """
        }
        mock_client.amc_client.request.side_effect = [(first_response,), (second_response,)]

        with patch.object(
            PrivateMessageCollection, "from_ids", return_value=PrivateMessageCollection([])
        ) as mock_from_ids:
            PrivateMessageCollection._acquire(mock_client, "dashboard/messages/DMInboxModule")

        mock_from_ids.assert_called_once_with(mock_client, [123, 456])

    def test_acquire_raises_when_paginated_retry_is_exhausted(self, mock_client):
        """追加ページのリトライが尽きた場合は部分一覧を返さない"""
        first_response = MagicMock()
        first_response.json.return_value = {
            "body": """
            <div class="pager"><span class="target">1</span><span class="target">2</span></div>
            <table><tr class="message" data-href="/account/messages/view/123"></tr></table>
            """
        }
        mock_client.amc_client.config.retry_max_retries = 1
        mock_client.amc_client.request.side_effect = [
            (first_response,),
            (RuntimeError("temporary failure"),),
            (RuntimeError("temporary failure"),),
        ]

        with (
            patch.object(PrivateMessageCollection, "from_ids") as mock_from_ids,
            pytest.raises(
                UnexpectedException,
                match="Cannot retrieve private messages for module: dashboard/messages/DMInboxModule, page: 2",
            ),
        ):
            PrivateMessageInbox.acquire(mock_client)

        mock_from_ids.assert_not_called()

    def test_acquire_reraises_paginated_exception_response(self, mock_client):
        """追加ページ取得が例外レスポンスを返した場合はその例外を送出する"""
        first_response = MagicMock()
        first_response.json.return_value = {
            "body": """
            <div class="pager"><span class="target">1</span><span class="target">2</span></div>
            <table><tr class="message" data-href="/account/messages/view/123"></tr></table>
            """
        }
        mock_client.amc_client.config.retry_max_retries = 0
        mock_client.amc_client.request.side_effect = [
            (first_response,),
            (ForbiddenException("page 2 forbidden"),),
        ]

        with (
            patch.object(PrivateMessageCollection, "from_ids") as mock_from_ids,
            pytest.raises(ForbiddenException, match="page 2 forbidden"),
        ):
            PrivateMessageInbox.acquire(mock_client)

        mock_from_ids.assert_not_called()

    def test_acquire_missing_paginated_response_body_includes_module_and_page_context(self, mock_client):
        """一覧追加ページレスポンスのbody欠損はmodule/page文脈付きNoElementException"""
        first_response = MagicMock()
        first_response.json.return_value = {
            "body": """
            <div class="pager"><span class="target">1</span><span class="target">2</span></div>
            <table><tr class="message" data-href="/account/messages/view/123"></tr></table>
            """
        }
        second_response = MagicMock()
        second_response.json.return_value = {}
        mock_client.amc_client.request.side_effect = [(first_response,), (second_response,)]

        with (
            patch.object(PrivateMessageCollection, "from_ids") as mock_from_ids,
            pytest.raises(
                NoElementException,
                match="Message list response body is not found for module: dashboard/messages/DMInboxModule, page: 2",
            ),
        ):
            PrivateMessageInbox.acquire(mock_client)

        mock_from_ids.assert_not_called()


class TestPrivateMessageInbox:
    """PrivateMessageInboxクラスのテスト"""

    def test_from_ids(self, mock_client):
        """from_idsのテスト"""
        with patch.object(
            PrivateMessageCollection, "from_ids", return_value=PrivateMessageCollection([])
        ) as mock_from_ids:
            result = PrivateMessageInbox.from_ids(mock_client, [1, 2])

            mock_from_ids.assert_called_once_with(mock_client, [1, 2])
            assert isinstance(result, PrivateMessageInbox)

    def test_acquire(self, mock_client):
        """acquireのテスト"""
        mock_response = MagicMock()
        mock_response.json.return_value = {"body": "<div class='pager'></div>"}
        mock_client.amc_client.request.return_value = [mock_response]

        with patch.object(PrivateMessageCollection, "from_ids", return_value=PrivateMessageCollection([])):
            result = PrivateMessageInbox.acquire(mock_client)

            assert isinstance(result, PrivateMessageInbox)


class TestPrivateMessageSentBox:
    """PrivateMessageSentBoxクラスのテスト"""

    def test_from_ids(self, mock_client):
        """from_idsのテスト"""
        with patch.object(
            PrivateMessageCollection, "from_ids", return_value=PrivateMessageCollection([])
        ) as mock_from_ids:
            result = PrivateMessageSentBox.from_ids(mock_client, [1, 2])

            mock_from_ids.assert_called_once_with(mock_client, [1, 2])
            assert isinstance(result, PrivateMessageSentBox)

    def test_acquire(self, mock_client):
        """acquireのテスト"""
        mock_response = MagicMock()
        mock_response.json.return_value = {"body": "<div class='pager'></div>"}
        mock_client.amc_client.request.return_value = [mock_response]

        with patch.object(PrivateMessageCollection, "from_ids", return_value=PrivateMessageCollection([])):
            result = PrivateMessageSentBox.acquire(mock_client)

            assert isinstance(result, PrivateMessageSentBox)


class TestPrivateMessageMailboxAcquire:
    """Inbox/SentBox acquire共通のテスト"""

    @pytest.mark.parametrize("collection_cls", [PrivateMessageInbox, PrivateMessageSentBox])
    @pytest.mark.parametrize("client", [None, True, "test-client", {"username": "test-user"}, object()])
    def test_acquire_rejects_malformed_client_before_fetch(self, collection_cls: Any, client: object) -> None:
        bad_client: Any = client

        with (
            patch.object(PrivateMessageCollection, "_amc_request_with_retry") as mock_request,
            pytest.raises(ValueError, match="client must be a Client"),
        ):
            collection_cls.acquire(bad_client)

        mock_request.assert_not_called()


class TestPrivateMessage:
    """PrivateMessageクラスのテスト"""

    def test_str_representation(self, sample_message):
        """文字列表現のテスト"""
        result = str(sample_message)
        assert "PrivateMessage(" in result
        assert "id=1" in result

    @pytest.mark.parametrize("client", [None, True, "test-client", {"username": "test-user"}, object()])
    def test_init_rejects_malformed_client(self, mock_user, client: object) -> None:
        """PrivateMessageの初期化はClientの親だけ受け付ける"""
        bad_client: Any = client

        with pytest.raises(ValueError, match="client must be a Client"):
            PrivateMessage(
                client=bad_client,
                id=1,
                sender=mock_user,
                recipient=mock_user,
                subject="Test Subject",
                body="Test Body",
                created_at=datetime(2023, 1, 1, 12, 0, 0),
            )

    @pytest.mark.parametrize("message_id", [None, True, "1", 1.25])
    def test_init_rejects_non_integer_message_id(self, mock_client, mock_user, message_id):
        """PrivateMessageの初期化は整数IDだけ受け付ける"""
        bad_message_id: Any = message_id

        with pytest.raises(ValueError, match="message_id must be an integer"):
            PrivateMessage(
                client=mock_client,
                id=bad_message_id,
                sender=mock_user,
                recipient=mock_user,
                subject="Test Subject",
                body="Test Body",
                created_at=datetime(2023, 1, 1, 12, 0, 0),
            )

    def test_init_rejects_negative_message_id(self, mock_client, mock_user):
        """PrivateMessageの初期化は負のIDを拒否する"""
        with pytest.raises(ValueError, match="message_id must be non-negative"):
            PrivateMessage(
                client=mock_client,
                id=-1,
                sender=mock_user,
                recipient=mock_user,
                subject="Test Subject",
                body="Test Body",
                created_at=datetime(2023, 1, 1, 12, 0, 0),
            )

    def test_init_accepts_zero_message_id(self, mock_client, mock_user):
        """PrivateMessageの初期化はゼロIDを保持する"""
        message = PrivateMessage(
            client=mock_client,
            id=0,
            sender=mock_user,
            recipient=mock_user,
            subject="Test Subject",
            body="Test Body",
            created_at=datetime(2023, 1, 1, 12, 0, 0),
        )

        assert message.id == 0

    @pytest.mark.parametrize(
        ("field", "value", "message"),
        [
            ("sender", None, "sender must be an AbstractUser"),
            ("sender", True, "sender must be an AbstractUser"),
            ("sender", {"id": 12345}, "sender must be an AbstractUser"),
            ("recipient", None, "recipient must be an AbstractUser"),
            ("recipient", True, "recipient must be an AbstractUser"),
            ("recipient", {"id": 12345}, "recipient must be an AbstractUser"),
        ],
    )
    def test_init_rejects_malformed_message_users(self, mock_client, mock_user, field, value, message):
        """PrivateMessageの初期化は送受信者にAbstractUserだけ受け付ける"""
        inputs = {
            "client": mock_client,
            "id": 1,
            "sender": mock_user,
            "recipient": mock_user,
            "subject": "Test Subject",
            "body": "Test Body",
            "created_at": datetime(2023, 1, 1, 12, 0, 0),
            field: value,
        }

        with pytest.raises(ValueError, match=message):
            PrivateMessage(**inputs)

    @pytest.mark.parametrize("field", ["sender", "recipient"])
    @pytest.mark.parametrize("retained_id", [True, False, "12345", 12345.0, []])
    def test_init_rejects_malformed_retained_user_ids(
        self, mock_client, sender_user, recipient_user, field: str, retained_id: object
    ) -> None:
        """PrivateMessageの初期化は保持済み送受信者IDの型を検証する"""
        inputs = {
            "client": mock_client,
            "id": 1,
            "sender": sender_user,
            "recipient": recipient_user,
            "subject": "Test Subject",
            "body": "Test Body",
            "created_at": datetime(2023, 1, 1, 12, 0, 0),
        }
        _mutate_retained_user_id(inputs[field], retained_id)

        with pytest.raises(ValueError, match=rf"{field}\.id must be an integer or None"):
            PrivateMessage(**inputs)

    @pytest.mark.parametrize("field", ["sender", "recipient"])
    def test_init_rejects_negative_retained_user_id(self, mock_client, sender_user, recipient_user, field: str) -> None:
        """PrivateMessageの初期化は負の保持済み送受信者IDを拒否する"""
        inputs = {
            "client": mock_client,
            "id": 1,
            "sender": sender_user,
            "recipient": recipient_user,
            "subject": "Test Subject",
            "body": "Test Body",
            "created_at": datetime(2023, 1, 1, 12, 0, 0),
        }
        _mutate_retained_user_id(inputs[field], -1)

        with pytest.raises(ValueError, match=rf"{field}\.id must be non-negative or None"):
            PrivateMessage(**inputs)

    @pytest.mark.parametrize("field", ["sender", "recipient"])
    @pytest.mark.parametrize("retained_id", [None, 0])
    def test_init_accepts_optional_retained_user_ids(
        self, mock_client, sender_user, recipient_user, field: str, retained_id: int | None
    ) -> None:
        """PrivateMessageの初期化は欠落またはゼロの保持済み送受信者IDを保持する"""
        inputs = {
            "client": mock_client,
            "id": 1,
            "sender": sender_user,
            "recipient": recipient_user,
            "subject": "Test Subject",
            "body": "Test Body",
            "created_at": datetime(2023, 1, 1, 12, 0, 0),
        }
        _mutate_retained_user_id(inputs[field], retained_id)

        message = PrivateMessage(**inputs)

        assert getattr(message, field).id == retained_id

    @pytest.mark.parametrize(
        ("field", "message"),
        [
            ("sender", "sender must belong to the client"),
            ("recipient", "recipient must belong to the client"),
        ],
    )
    def test_init_rejects_message_users_from_different_client(
        self, mock_client, mock_user, field: str, message: str
    ) -> None:
        """PrivateMessageの送受信者は親Clientと同じClientだけ受け付ける"""
        other_client = create_autospec(Client, instance=True)
        other_user = User(client=other_client, id=67890, name="other-user", unix_name="other-user")
        inputs = {
            "client": mock_client,
            "id": 1,
            "sender": mock_user,
            "recipient": mock_user,
            "subject": "Test Subject",
            "body": "Test Body",
            "created_at": datetime(2023, 1, 1, 12, 0, 0),
            field: other_user,
        }

        with pytest.raises(ValueError, match=message):
            PrivateMessage(**inputs)

    @pytest.mark.parametrize(
        ("field", "value", "message"),
        [
            ("subject", None, "subject must be a string"),
            ("subject", True, "subject must be a string"),
            ("subject", 123, "subject must be a string"),
            ("body", None, "body must be a string"),
            ("body", True, "body must be a string"),
            ("body", 123, "body must be a string"),
        ],
    )
    def test_init_rejects_malformed_message_text_fields(self, mock_client, mock_user, field, value, message):
        """PrivateMessageの初期化は件名と本文に文字列だけ受け付ける"""
        inputs = {
            "client": mock_client,
            "id": 1,
            "sender": mock_user,
            "recipient": mock_user,
            "subject": "Test Subject",
            "body": "Test Body",
            "created_at": datetime(2023, 1, 1, 12, 0, 0),
            field: value,
        }

        with pytest.raises(ValueError, match=message):
            PrivateMessage(**inputs)

    @pytest.mark.parametrize("created_at", [None, True, 1700000000, "2023-01-01", []])
    def test_init_rejects_malformed_created_at(self, mock_client, mock_user, created_at):
        """PrivateMessageの初期化は作成日時にdatetimeだけ受け付ける"""
        bad_created_at: Any = created_at

        with pytest.raises(ValueError, match="created_at must be a datetime"):
            PrivateMessage(
                client=mock_client,
                id=1,
                sender=mock_user,
                recipient=mock_user,
                subject="Test Subject",
                body="Test Body",
                created_at=bad_created_at,
            )

    def test_from_id(self, mock_client, sample_message):
        """from_idのテスト"""
        with patch.object(
            PrivateMessageCollection,
            "from_ids",
            return_value=PrivateMessageCollection([sample_message]),
        ) as mock_from_ids:
            result = PrivateMessage.from_id(mock_client, 123)

            mock_from_ids.assert_called_once_with(mock_client, [123])
            assert result is not None

    @pytest.mark.parametrize("message_id", [None, True, "1"])
    def test_from_id_rejects_non_integer_message_id_before_login(self, mock_client, message_id):
        """単一メッセージIDの非整数値はログイン確認やAMCリクエスト前に拒否する"""
        bad_message_id: Any = message_id
        mock_client.login_check = MagicMock()
        mock_client.amc_client.request = MagicMock()

        with pytest.raises(ValueError, match="message_id must be an integer"):
            PrivateMessage.from_id(mock_client, bad_message_id)

        mock_client.login_check.assert_not_called()
        mock_client.amc_client.request.assert_not_called()

    def test_from_id_rejects_negative_message_id_before_login(self, mock_client):
        """単一メッセージIDの負値はログイン確認やAMCリクエスト前に拒否する"""
        mock_client.login_check = MagicMock()
        mock_client.amc_client.request = MagicMock()

        with pytest.raises(ValueError, match="message_id must be non-negative"):
            PrivateMessage.from_id(mock_client, -1)

        mock_client.login_check.assert_not_called()
        mock_client.amc_client.request.assert_not_called()

    def test_send_requires_login(self, mock_client, mock_user):
        """sendはログインが必要"""
        mock_client.is_logged_in = False
        mock_client.login_check.side_effect = LoginRequiredException("Not logged in")

        with pytest.raises(LoginRequiredException):
            PrivateMessage.send(mock_client, mock_user, "subject", "body")

    def test_send_success(self, mock_client, mock_user):
        """送信成功"""
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok"}
        mock_client.amc_client.request.return_value = (mock_response,)

        PrivateMessage.send(mock_client, mock_user, "Test Subject", "Test Body")

        mock_client.amc_client.request.assert_called_once()
        call_args = mock_client.amc_client.request.call_args[0][0][0]
        assert call_args["source"] == "Test Body"
        assert call_args["subject"] == "Test Subject"
        assert call_args["to_user_id"] == mock_user.id
        assert call_args["event"] == "send"

    def test_send_accepts_zero_recipient_id(self, mock_client):
        """ゼロの送信先ユーザーIDは送信payloadにそのまま使える"""
        recipient = User(
            client=mock_client,
            id=0,
            name="zero-user",
            unix_name="zero-user",
            avatar_url="https://www.wikidot.com/avatar.php?userid=0",
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok"}
        mock_client.amc_client.request.return_value = (mock_response,)

        PrivateMessage.send(mock_client, recipient, "Test Subject", "Test Body")

        call_args = mock_client.amc_client.request.call_args[0][0][0]
        assert call_args["to_user_id"] == 0

    @pytest.mark.parametrize("client", [None, True, "test-client", {"username": "test-user"}, object()])
    def test_send_rejects_malformed_client_before_login(self, mock_user, client: object):
        """直接送信はClient以外の親をログイン確認前に拒否する"""
        bad_client: Any = client

        with pytest.raises(ValueError, match="client must be a Client"):
            PrivateMessage.send(bad_client, mock_user, "Test Subject", "Test Body")

    def test_send_rejects_non_user_recipient_before_login(self, mock_client):
        """送信先がUserでない場合はログイン確認やAMCリクエスト前に拒否する"""
        bad_recipient: Any = {"id": 12345, "name": "test-user"}
        mock_client.login_check = MagicMock()
        mock_client.amc_client.request = MagicMock()

        with pytest.raises(ValueError, match="recipient must be a User"):
            PrivateMessage.send(mock_client, bad_recipient, "Test Subject", "Test Body")

        mock_client.login_check.assert_not_called()
        mock_client.amc_client.request.assert_not_called()

    @pytest.mark.parametrize(
        ("recipient_kwargs", "message"),
        [
            ({"id": None, "name": "test-user"}, "recipient.id must be an integer"),
            ({"id": True, "name": "test-user"}, "recipient.id must be an integer"),
            ({"id": 12345, "name": None}, "recipient.name must be a string"),
        ],
    )
    def test_send_rejects_malformed_user_recipient_before_login(self, mock_client, recipient_kwargs, message):
        """送信先Userの必須フィールド不正はログイン確認やAMCリクエスト前に拒否する"""
        bad_recipient = User(
            client=mock_client,
            id=12345,
            name="test-user",
            unix_name="test-user",
            avatar_url="https://www.wikidot.com/avatar.php?userid=12345",
        )
        for field, value in recipient_kwargs.items():
            setattr(bad_recipient, field, value)
        mock_client.login_check = MagicMock()
        mock_client.amc_client.request = MagicMock()

        with pytest.raises(ValueError, match=message):
            PrivateMessage.send(mock_client, bad_recipient, "Test Subject", "Test Body")

        mock_client.login_check.assert_not_called()
        mock_client.amc_client.request.assert_not_called()

    @pytest.mark.parametrize("recipient_id", [-1, -100])
    def test_send_rejects_negative_user_recipient_id_before_login(self, mock_client, recipient_id: int):
        """送信先Userの保持済みIDが負数の場合はログイン確認やAMCリクエスト前に拒否する"""
        bad_recipient = User(
            client=mock_client,
            id=12345,
            name="test-user",
            unix_name="test-user",
            avatar_url="https://www.wikidot.com/avatar.php?userid=12345",
        )
        bad_recipient.id = recipient_id
        mock_client.login_check = MagicMock()
        mock_client.amc_client.request = MagicMock()

        with pytest.raises(ValueError, match="recipient.id must be non-negative"):
            PrivateMessage.send(mock_client, bad_recipient, "Test Subject", "Test Body")

        mock_client.login_check.assert_not_called()
        mock_client.amc_client.request.assert_not_called()

    def test_send_rejects_recipient_from_different_client_before_login(self, mock_client):
        """送信先Userの親Client不一致はログイン確認やAMCリクエスト前に拒否する"""
        other_client = create_autospec(Client, instance=True)
        recipient = User(
            client=other_client,
            id=12345,
            name="test-user",
            unix_name="test-user",
            avatar_url="https://www.wikidot.com/avatar.php?userid=12345",
        )
        mock_client.login_check = MagicMock()
        mock_client.amc_client.request = MagicMock()

        with pytest.raises(ValueError, match="recipient must belong to the client"):
            PrivateMessage.send(mock_client, recipient, "Test Subject", "Test Body")

        mock_client.login_check.assert_not_called()
        mock_client.amc_client.request.assert_not_called()

    @pytest.mark.parametrize(
        ("kwargs", "message"),
        [
            ({"subject": 3}, "subject must be a string"),
            ({"body": 3}, "body must be a string"),
        ],
    )
    def test_send_rejects_non_string_text_inputs_before_login(self, mock_client, mock_user, kwargs, message):
        """送信の文字列入力不正はログイン確認やAMCリクエスト前に拒否する"""
        mock_client.login_check = MagicMock()
        mock_client.amc_client.request = MagicMock()

        inputs = {"subject": "Test Subject", "body": "Test Body", **kwargs}
        with pytest.raises(ValueError, match=message):
            PrivateMessage.send(mock_client, mock_user, **inputs)

        mock_client.login_check.assert_not_called()
        mock_client.amc_client.request.assert_not_called()

    def test_send_missing_action_status_includes_recipient_event_and_field_context(self, mock_client, mock_user):
        """送信応答のstatus欠落は文脈付きNoElementException"""
        mock_response = MagicMock()
        mock_response.json.return_value = {}
        mock_client.amc_client.request.return_value = (mock_response,)

        with pytest.raises(
            NoElementException,
            match=(
                r"Private message send action response is malformed for recipient: test-user "
                r"\(id=12345, event=send, field=status\)"
            ),
        ):
            PrivateMessage.send(mock_client, mock_user, "Test Subject", "Test Body")

        assert mock_response.json.call_count == 1

    def test_send_malformed_action_response_type_includes_recipient_event_and_type_context(
        self, mock_client, mock_user
    ):
        """送信応答のpayload型不正は文脈付きNoElementException"""
        mock_response = MagicMock()
        mock_response.json.return_value = ["not-ok"]
        mock_client.amc_client.request.return_value = (mock_response,)

        with pytest.raises(
            NoElementException,
            match=(
                r"Private message send action response is malformed for recipient: test-user "
                r"\(id=12345, event=send, expected=dict, actual=list\)"
            ),
        ):
            PrivateMessage.send(mock_client, mock_user, "Test Subject", "Test Body")

        assert mock_response.json.call_count == 1

    def test_send_malformed_action_status_type_includes_recipient_event_and_type_context(self, mock_client, mock_user):
        """送信応答のstatus型不正は文脈付きNoElementException"""
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": ["not-ok"]}
        mock_client.amc_client.request.return_value = (mock_response,)

        with pytest.raises(
            NoElementException,
            match=(
                r"Private message send action response is malformed for recipient: test-user "
                r"\(id=12345, event=send, field=status, expected=str, actual=list\)"
            ),
        ):
            PrivateMessage.send(mock_client, mock_user, "Test Subject", "Test Body")

        assert mock_response.json.call_count == 1

    def test_send_explicit_non_ok_action_status_raises_status_exception(self, mock_client, mock_user):
        """送信応答の明示的な非ok statusはWikidotStatusCodeException"""
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "not_ok"}
        mock_client.amc_client.request.return_value = (mock_response,)

        with pytest.raises(WikidotStatusCodeException) as exc_info:
            PrivateMessage.send(mock_client, mock_user, "Test Subject", "Test Body")

        assert exc_info.value.status_code == "not_ok"

    def test_save_draft_without_recipient_omits_to_user_id(self, mock_client):
        """recipient未指定時はto_user_idキーが送られない"""
        PrivateMessage.save_draft(mock_client, "subj", "body")

        call_args = mock_client.amc_client.request.call_args[0][0][0]
        assert call_args["event"] == "saveDraft"
        assert "to_user_id" not in call_args

    def test_save_draft_with_recipient(self, mock_client, mock_user):
        PrivateMessage.save_draft(mock_client, "subj", "body", mock_user)

        call_args = mock_client.amc_client.request.call_args[0][0][0]
        assert call_args["to_user_id"] == mock_user.id

    def test_check_can_send(self, mock_client, mock_user):
        PrivateMessage.check_can_send(mock_client, mock_user)

        call_args = mock_client.amc_client.request.call_args[0][0][0]
        assert call_args["action"] == "DashboardMessageAction"
        assert call_args["event"] == "checkCan"
        assert call_args["userId"] == mock_user.id

    def test_preview(self, mock_client):
        mock_response = MagicMock()
        mock_response.json.return_value = {"body": "<p>preview</p>"}
        mock_client.amc_client.request.return_value = [mock_response]

        result = PrivateMessage.preview(mock_client, "subj", "body")

        call_args = mock_client.amc_client.request.call_args[0][0][0]
        assert call_args["moduleName"] == "dashboard/messages/DMPreviewModule"
        assert result == "<p>preview</p>"

    def test_fetch_reply_form_html(self, mock_client):
        mock_response = MagicMock()
        mock_response.json.return_value = {"body": "<form></form>"}
        mock_client.amc_client.request.return_value = [mock_response]

        result = PrivateMessage.fetch_reply_form_html(mock_client, 555)

        call_args = mock_client.amc_client.request.call_args[0][0][0]
        assert call_args["moduleName"] == "dashboard/messages/DMNewMessageModule"
        assert call_args["replyMessageId"] == 555
        assert result == "<form></form>"

    def test_mark_as_read_instance_method(self, sample_message, mock_client):
        sample_message.client = mock_client
        sample_message.mark_as_read()

        call_args = mock_client.amc_client.request.call_args[0][0][0]
        assert call_args["event"] == "setAsReaded"
        assert call_args["selected"] == [sample_message.id]

    def test_mark_as_unread_instance_method(self, sample_message, mock_client):
        sample_message.client = mock_client
        sample_message.mark_as_unread()

        call_args = mock_client.amc_client.request.call_args[0][0][0]
        assert call_args["event"] == "setAsUnreaded"

    def test_delete_instance_method(self, sample_message, mock_client):
        sample_message.client = mock_client
        sample_message.delete()

        call_args = mock_client.amc_client.request.call_args[0][0][0]
        assert call_args["event"] == "removeMessages"
        assert call_args["messages"] == [sample_message.id]


class TestPrivateMessageCollectionBulkOperations:
    """PrivateMessageCollectionのメッセージ一括操作のテスト"""

    def test_mark_as_read_uses_selected_key(self, mock_client):
        """setAsReadedはselected[]で送られる（messages[]ではない）"""
        PrivateMessageCollection.mark_as_read(mock_client, [1, 2, 3])

        call_args = mock_client.amc_client.request.call_args[0][0][0]
        assert call_args["action"] == "DashboardMessageAction"
        assert call_args["event"] == "setAsReaded"
        assert call_args["selected"] == [1, 2, 3]

    def test_mark_as_unread_uses_selected_key(self, mock_client):
        PrivateMessageCollection.mark_as_unread(mock_client, [1, 2])

        call_args = mock_client.amc_client.request.call_args[0][0][0]
        assert call_args["event"] == "setAsUnreaded"
        assert call_args["selected"] == [1, 2]

    def test_remove_messages_uses_messages_key(self, mock_client):
        """removeMessagesはmessages[]で送られる（selected[]ではない）"""
        PrivateMessageCollection.remove_messages(mock_client, [4, 5])

        call_args = mock_client.amc_client.request.call_args[0][0][0]
        assert call_args["event"] == "removeMessages"
        assert call_args["messages"] == [4, 5]

    def test_remove_messages_requires_login(self, mock_client):
        mock_client.is_logged_in = False
        mock_client.login_check.side_effect = LoginRequiredException("Not logged in")

        with pytest.raises(LoginRequiredException):
            PrivateMessageCollection.remove_messages(mock_client, [1])


class TestInvitationsApplicationsContacts:
    """招待・申請・連絡先系のモジュール関数のテスト"""

    def test_get_invitations_html(self, mock_client):
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": """
            <table id="messages-list">
                <tr class="message" data-href="#/invitations/105964">
                    <td><span class="from">scpaiueouiuiuiui</span></td>
                    <td><span class="preview"><span class="subject">https://sandbox-for-codex.wikidot.com</span> — hi</span></td>
                    <td><span class="date"><span class="odate time_1797903276">22 Dec 2026 01:34</span></span></td>
                </tr>
            </table>
            """
        }
        mock_client.amc_client.request.return_value = [mock_response]

        result = get_invitations_html(mock_client)

        call_args = mock_client.amc_client.request.call_args[0][0][0]
        assert call_args["moduleName"] == "dashboard/messages/DMInvitationsModule"
        assert call_args["page"] == 1
        assert 'data-href="#/invitations/105964"' in result

    def test_get_invitation_detail_html(self, mock_client):
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": '<div class="pmessage"><a onclick="WIKIDOT.modules.DMViewInvitationModule.accept(105964)">Accept</a></div>'
        }
        mock_client.amc_client.request.return_value = [mock_response]

        result = get_invitation_detail_html(mock_client, 9)

        call_args = mock_client.amc_client.request.call_args[0][0][0]
        assert call_args["moduleName"] == "dashboard/messages/DMViewInvitationModule"
        assert call_args["item"] == 9
        assert "accept(105964)" in result

    def test_get_applications_parses_rows(self, mock_client):
        """DMApplicationsModuleの行マークアップ（live 2026-12-22実測）に基づくfixture"""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": """
            <table id="messages-list">
            <tr class="message" data-href="#/applications/650237">
                <td>
                    <span class="from">pending</span>
                </td>
                <td>
                    <span class="preview"><span class="subject">https://sandbox-for-codex.wikidot.com</span> — wikidotpy wire verify join application</span>
                </td>
                <td>
                    <span class="date"><span class="odate time_1797903990">22 Dec 2026 01:46</span></span>
                </td>
            </tr>
            </table>
            """
        }
        mock_client.amc_client.request.return_value = [mock_response]

        result = get_applications(mock_client)

        call_args = mock_client.amc_client.request.call_args[0][0][0]
        assert call_args["moduleName"] == "dashboard/messages/DMApplicationsModule"
        assert len(result) == 1
        application = result[0]
        assert isinstance(application, SiteJoinApplication)
        assert application.item_id == 650237
        assert application.from_site == "pending"
        assert application.subject == "https://sandbox-for-codex.wikidot.com"
        assert application.preview == "https://sandbox-for-codex.wikidot.com — wikidotpy wire verify join application"
        assert application.submitted_at == datetime.fromtimestamp(1797903990, tz=timezone.utc).replace(tzinfo=None)

    def test_get_applications_skips_rows_without_from(self, mock_client):
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": '<table><tr class="message" data-href="#/applications/1"><td>no from span here</td></tr></table>'
        }
        mock_client.amc_client.request.return_value = [mock_response]

        result = get_applications(mock_client)

        assert result == []

    def test_get_applications_skips_rows_without_data_href(self, mock_client):
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": '<table><tr class="message"><td><span class="from">Foo</span></td></tr></table>'
        }
        mock_client.amc_client.request.return_value = [mock_response]

        result = get_applications(mock_client)

        assert result == []

    def test_get_applications_skips_rows_with_non_numeric_item_id(self, mock_client):
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": (
                '<table><tr class="message" data-href="#/applications/not-a-number">'
                '<td><span class="from">Foo</span></td></tr></table>'
            )
        }
        mock_client.amc_client.request.return_value = [mock_response]

        result = get_applications(mock_client)

        assert result == []

    def test_get_applications_fetches_additional_pages(self, mock_client):
        first_response = MagicMock()
        first_response.json.return_value = {
            "body": """
            <div class="pager">
                <span class="target">1</span><span class="target">2</span><span class="target">next</span>
            </div>
            <table>
            <tr class="message" data-href="#/applications/1">
                <td><span class="from">First Site</span><span class="subject">First</span></td>
            </tr>
            </table>
            """
        }
        second_response = MagicMock()
        second_response.json.return_value = {
            "body": """
            <table>
            <tr class="message"><td>not an application row</td></tr>
            <tr class="message" data-href="#/applications/2">
                <td><span class="from">Second Site</span><span class="subject">Second</span></td>
            </tr>
            </table>
            """
        }
        mock_client.amc_client.request.side_effect = [[first_response], [second_response]]

        result = get_applications(mock_client)

        assert [application.item_id for application in result] == [1, 2]
        assert mock_client.amc_client.request.call_args_list[1][0][0] == [
            {"page": 2, "moduleName": "dashboard/messages/DMApplicationsModule"}
        ]

    def test_site_join_application_fetch_detail_html(self, mock_client):
        mock_response = MagicMock()
        mock_response.json.return_value = {"body": "<div>detail</div>"}
        mock_client.amc_client.request.return_value = [mock_response]
        application = SiteJoinApplication(
            client=mock_client,
            item_id=463303,
            from_site="pending",
            subject="https://sandbox-for-codex.wikidot.com",
            preview="https://sandbox-for-codex.wikidot.com — Please let me join!",
            submitted_at=datetime.fromtimestamp(1700000000),
        )

        result = application.fetch_detail_html()

        call_args = mock_client.amc_client.request.call_args[0][0][0]
        assert call_args["moduleName"] == "dashboard/messages/DMViewApplicationModule"
        assert call_args["item"] == 463303
        assert result == "<div>detail</div>"

    def test_site_join_application_str_representation(self, mock_client):
        application = SiteJoinApplication(
            client=mock_client,
            item_id=463303,
            from_site="Foo Site",
            subject="Membership application",
            preview="Please let me join!",
            submitted_at=datetime.fromtimestamp(1700000000),
        )

        assert str(application) == (
            "SiteJoinApplication(item_id=463303, from_site=Foo Site, subject=Membership application)"
        )

    def test_site_join_application_fetch_site_id(self, mock_client):
        """live 2026-12-22 detail HTML carries site ID in Delete action's onclick"""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": """
            <div class="pmessage">
                <div class="header"><dl>
                    <dt>You are applying to</dt>
                    <dd><a target="_blank" href="https://sandbox-for-codex.wikidot.com">Sandbox For Codex</a></dd>
                </dl></div>
                <div class="body">
                    <dl class="list-inline">
                        <dt>Body:</dt>
                        <dd>I'm debugging DMViewMessageModule.replyMessage(12)</dd>
                    </dl>
                    <div class="message-actions text-center">
                        <div class="btn-group">
                            <a href="javascript:;" class="awesome btn"
                               onclick="WIKIDOT.modules.DMViewMessageModule.somethingElse(99)">
                                Help</a>
                            <a href="javascript:;" class="awesome btn"
                               onclick="WIKIDOT.modules.DMViewMessageModule.replyMessage(5301522)">
                                <i class="icon-trash"></i> Delete</a>
                        </div>
                    </div>
                </div>
            </div>
            """
        }
        mock_client.amc_client.request.return_value = [mock_response]
        application = SiteJoinApplication(
            client=mock_client,
            item_id=650237,
            from_site="pending",
            subject="https://sandbox-for-codex.wikidot.com",
            preview="https://sandbox-for-codex.wikidot.com — hi",
            submitted_at=datetime.fromtimestamp(1700000000),
        )

        assert application.fetch_site_id() == 5301522

    def test_site_join_application_fetch_site_id_missing(self, mock_client):
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": "<div class='pmessage'><div class='body'>DMViewMessageModule.replyMessage(12)</div></div>"
        }
        mock_client.amc_client.request.return_value = [mock_response]
        application = SiteJoinApplication(
            client=mock_client,
            item_id=650237,
            from_site="pending",
            subject="https://sandbox-for-codex.wikidot.com",
            preview="",
            submitted_at=datetime.fromtimestamp(1700000000),
        )

        with pytest.raises(NoElementException):
            application.fetch_site_id()

    def test_site_join_application_fetch_site_id_ambiguous(self, mock_client):
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": """
            <div class="pmessage"><div class="body"><div class="message-actions">
                <a href="javascript:;" onclick="WIKIDOT.modules.DMViewMessageModule.replyMessage(12)">Delete</a>
                <a href="javascript:;" onclick="WIKIDOT.modules.DMViewMessageModule.replyMessage(34)">Delete</a>
            </div></div></div>
            """
        }
        mock_client.amc_client.request.return_value = [mock_response]
        application = SiteJoinApplication(
            client=mock_client,
            item_id=650237,
            from_site="pending",
            subject="https://sandbox-for-codex.wikidot.com",
            preview="",
            submitted_at=datetime.fromtimestamp(1700000000),
        )

        with pytest.raises(NoElementException):
            application.fetch_site_id()

    def test_get_application_detail_html(self, mock_client):
        mock_response = MagicMock()
        mock_response.json.return_value = {"body": "<div>detail</div>"}
        mock_client.amc_client.request.return_value = [mock_response]

        get_application_detail_html(mock_client, 3)

        call_args = mock_client.amc_client.request.call_args[0][0][0]
        assert call_args["moduleName"] == "dashboard/messages/DMViewApplicationModule"
        assert call_args["item"] == 3

    def test_get_contacts_parses_rows(self, mock_client):
        """DMContactsModuleの行マークアップ（2026-07-29実測）に基づくfixture"""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": """
            <table>
            <tr>
                <td>
                    <span class="printuser avatarhover">
                        <a href="http://www.wikidot.com/user:info/contact-user"
                           onclick="WIKIDOT.page.listeners.userInfo(54321); return false;">contact-user</a>
                    </span>
                </td>
                <td><a class="awesome red small" href="#">x</a></td>
            </tr>
            </table>
            """
        }
        mock_client.amc_client.request.return_value = [mock_response]

        result = get_contacts(mock_client)

        call_args = mock_client.amc_client.request.call_args[0][0][0]
        assert call_args["moduleName"] == "dashboard/messages/DMContactsModule"
        assert len(result) == 1
        contact = result[0]
        assert isinstance(contact, Contact)
        assert contact.user.id == 54321
        assert contact.user.name == "contact-user"

    def test_contact_remove_delegates_to_remove_contact(self, mock_client):
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": """
            <span class="printuser avatarhover">
                <a href="http://www.wikidot.com/user:info/contact-user"
                   onclick="WIKIDOT.page.listeners.userInfo(54321); return false;">contact-user</a>
            </span>
            """
        }
        mock_client.amc_client.request.return_value = [mock_response]
        user = MagicMock(id=54321)
        contact = Contact(client=mock_client, user=user)

        contact.remove()

        call_args = mock_client.amc_client.request.call_args[0][0][0]
        assert call_args["action"] == "ContactsAction"
        assert call_args["event"] == "removeContact"
        assert call_args["userId"] == 54321

    def test_contact_str_representation(self, mock_client, mock_user):
        contact = Contact(client=mock_client, user=mock_user)

        assert str(contact) == f"Contact(user={mock_user})"

    def test_get_contacts_skips_rows_without_printuser(self, mock_client):
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": """
            <table>
            <tr><th>Contacts</th></tr>
            <tr>
                <td>
                    <span class="printuser avatarhover">
                        <a href="http://www.wikidot.com/user:info/contact-user"
                           onclick="WIKIDOT.page.listeners.userInfo(54321); return false;">contact-user</a>
                    </span>
                </td>
            </tr>
            </table>
            """
        }
        mock_client.amc_client.request.return_value = [mock_response]

        result = get_contacts(mock_client)

        assert len(result) == 1
        assert result[0].user.id == 54321

    def test_get_contacts_list_html(self, mock_client):
        mock_response = MagicMock()
        mock_response.json.return_value = {"body": "<div>picker</div>"}
        mock_client.amc_client.request.return_value = [mock_response]

        get_contacts_list_html(mock_client)

        call_args = mock_client.amc_client.request.call_args[0][0][0]
        assert call_args["moduleName"] == "dashboard/messages/DMContactsListModule"

    def test_add_contact(self, mock_client, mock_user):
        add_contact(mock_client, mock_user)

        call_args = mock_client.amc_client.request.call_args[0][0][0]
        assert call_args["action"] == "ContactsAction"
        assert call_args["event"] == "addContact"
        assert call_args["userId"] == mock_user.id

    def test_remove_contact(self, mock_client, mock_user):
        remove_contact(mock_client, mock_user)

        call_args = mock_client.amc_client.request.call_args[0][0][0]
        assert call_args["action"] == "ContactsAction"
        assert call_args["event"] == "removeContact"

    def test_add_contact_via_profile(self, mock_client, mock_user):
        mock_response = MagicMock()
        mock_response.json.return_value = {"body": "<div>added</div>"}
        mock_client.amc_client.request.return_value = [mock_response]

        result = add_contact_via_profile(mock_client, mock_user)

        call_args = mock_client.amc_client.request.call_args[0][0][0]
        assert call_args["moduleName"] == "userinfo/UserAddToContactsModule"
        assert call_args["userId"] == mock_user.id
        assert result == "<div>added</div>"


MESSAGE_HTML = """
<div class="pmessage">
    <div class="header">
        <span class="printuser"><a href="http://www.wikidot.com/user:info/sender" onclick="WIKIDOT.page.listeners.userInfo(11111); return false;">sender</a></span>
        <span class="printuser"><a href="http://www.wikidot.com/user:info/recipient" onclick="WIKIDOT.page.listeners.userInfo(22222); return false;">recipient</a></span>
        <span class="subject">Test Subject</span>
        <span class="odate time_1234567890">01 Jan 2023 12:00</span>
    </div>
    <div class="body">Test Body</div>
</div>
"""

UNPARSEABLE_HTML = '<div class="pmessage"><div class="header"></div></div>'


def _ok_response(body: str = MESSAGE_HTML) -> MagicMock:
    response = MagicMock()
    response.json.return_value = {"body": body}
    return response


class TestFromIdsPartialSuccess:
    """from_idsの部分成功契約のテスト（リリース条件テスト）"""

    def test_parser_failure_is_skipped_and_reported(self, mock_client):
        """解析不能な1件はスキップされfailuresに記録され、残りは返る"""
        mock_client.amc_client.request.return_value = [
            _ok_response(),
            _ok_response(UNPARSEABLE_HTML),
            _ok_response(),
        ]

        result = PrivateMessageCollection.from_ids(mock_client, [1, 2, 3])

        assert [message.id for message in result] == [1, 3]
        assert [failure.id for failure in result.failures] == [2]
        assert isinstance(result.failures[0].error, NoElementException)

    def test_transport_failure_is_skipped_and_reported(self, mock_client):
        """個別リクエストのtransport失敗はスキップされfailuresに記録される"""
        from wikidot.common.exceptions import AMCHttpStatusCodeException

        transport_error = AMCHttpStatusCodeException("AMC request failed", 500)
        mock_client.amc_client.request.side_effect = [
            [_ok_response(), transport_error, _ok_response()],
            [transport_error],
            [transport_error],
            [transport_error],
        ]

        result = PrivateMessageCollection.from_ids(mock_client, [10, 20, 30])

        assert [message.id for message in result] == [10, 30]
        assert [failure.id for failure in result.failures] == [20]
        assert isinstance(result.failures[0].error, (AMCHttpStatusCodeException, UnexpectedException))

    def test_all_failed_returns_empty_collection_with_failures(self, mock_client):
        """全件失敗でも例外にならず空collection + 全failuresを返す"""
        from wikidot.common.exceptions import AMCHttpStatusCodeException

        transport_error = AMCHttpStatusCodeException("AMC request failed", 500)
        mock_client.amc_client.request.side_effect = [
            [transport_error, _ok_response(UNPARSEABLE_HTML)],
            [transport_error],
            [transport_error],
            [transport_error],
        ]

        result = PrivateMessageCollection.from_ids(mock_client, [1, 2])

        assert len(result) == 0
        assert [failure.id for failure in result.failures] == [1, 2]

    def test_input_order_is_preserved(self, mock_client):
        """成功分は入力ID順を維持する"""
        mock_client.amc_client.request.return_value = [
            _ok_response(),
            _ok_response(),
            _ok_response(),
        ]

        result = PrivateMessageCollection.from_ids(mock_client, [30, 10, 20])

        assert [message.id for message in result] == [30, 10, 20]
        assert result.failures == []

    def test_missing_body_is_recorded_as_failure(self, mock_client):
        """body欠落応答はResponseDataExceptionとしてfailuresに記録される"""
        response = MagicMock()
        response.json.return_value = {"status": "ok"}
        mock_client.amc_client.request.return_value = [response]

        result = PrivateMessageCollection.from_ids(mock_client, [1])

        assert len(result) == 0
        assert isinstance(result.failures[0].error, NoElementException)

    def test_from_id_raises_recorded_failure(self, mock_client):
        """from_id（単一取得）は記録されたfailureを例外として送出する"""
        mock_client.amc_client.request.return_value = [_ok_response(UNPARSEABLE_HTML)]

        with pytest.raises(NoElementException):
            PrivateMessage.from_id(mock_client, 42)

    def test_from_id_raises_not_found_when_no_failures_recorded(self, mock_client):
        """failureが記録されていない空collectionはメッセージ不在として送出する"""
        with (
            patch.object(PrivateMessageCollection, "from_ids", return_value=PrivateMessageCollection([])),
            pytest.raises(NoElementException, match="Message not found: 42"),
        ):
            PrivateMessage.from_id(mock_client, 42)

    def test_from_id_raises_not_found_when_failure_is_for_another_message(self, mock_client):
        """別メッセージのfailureしかない場合は対象メッセージの例外を漏らさない"""
        from wikidot.module.private_message import PrivateMessageFetchFailure

        inner = PrivateMessageCollection(
            [],
            failures=[PrivateMessageFetchFailure(id=99, error=ForbiddenException("other message"))],
        )
        with (
            patch.object(PrivateMessageCollection, "from_ids", return_value=inner),
            pytest.raises(NoElementException, match="Message not found: 42"),
        ):
            PrivateMessage.from_id(mock_client, 42)

    def test_inbox_factory_propagates_failures(self, mock_client):
        """PrivateMessageInbox.from_idsはfailuresを伝播する"""
        from wikidot.module.private_message import PrivateMessageFetchFailure

        inner = PrivateMessageCollection(
            [],
            failures=[PrivateMessageFetchFailure(id=2, error=ForbiddenException("Failed to get message: 2"))],
        )
        with patch.object(PrivateMessageCollection, "from_ids", return_value=inner):
            result = PrivateMessageInbox.from_ids(mock_client, [2])

        assert isinstance(result, PrivateMessageInbox)
        assert [failure.id for failure in result.failures] == [2]


# 実機採取markup（2026-08-05）の縮約版: div.bodyの内側に返信/削除ボタン
# （div.message-actions）が本文より前に入っている
MESSAGE_HTML_WITH_ACTIONS = """
<div class="pmessage">
    <div class="header">
        <span class="printuser"><a href="http://www.wikidot.com/user:info/sender" onclick="WIKIDOT.page.listeners.userInfo(11111); return false;">sender</a></span>
        <span class="printuser"><a href="http://www.wikidot.com/user:info/recipient" onclick="WIKIDOT.page.listeners.userInfo(22222); return false;">recipient</a></span>
        <span class="subject">markup test</span>
        <span class="odate time_1234567890">01 Jan 2023 12:00</span>
    </div>
    <div class="body">
        <div class="message-actions text-center">
            <div class="btn-group">
                <a href="javascript:;" class="awesome btn btn-default btn-xs" onclick="WIKIDOT.modules.DMViewMessageModule.replyMessage(1)"><i class="icon-reply"></i> 返信</a>
                <a href="javascript:;" class="awesome btn btn-default btn-xs" onclick="WIKIDOT.modules.DMViewMessageModule.removeMessage(1, '#/inbox/p1')"><i class="icon-trash"></i> 削除</a>
            </div>
        </div>
<p>1行目の本文です。<br/>
2行目の本文です。</p>
    </div>
</div>
"""


class TestBodyExtraction:
    """DMViewMessageModuleの本文抽出のテスト"""

    def test_body_excludes_action_buttons(self, mock_client):
        """本文に返信/削除ボタンのラベルが混入しない（回帰: bug-triggering input）"""
        mock_client.amc_client.request.return_value = [_ok_response(MESSAGE_HTML_WITH_ACTIONS)]

        result = PrivateMessageCollection.from_ids(mock_client, [1])

        assert len(result) == 1
        message = result[0]
        assert message.body == "1行目の本文です。\n2行目の本文です。"
        assert "返信" not in message.body
        assert "削除" not in message.body
        assert message.subject == "markup test"
