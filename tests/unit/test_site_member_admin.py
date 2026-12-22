"""MemberAccessor（site.member）のユニットテスト"""

from unittest.mock import MagicMock, patch

import pytest

from wikidot.common.exceptions import WikidotStatusCodeException
from wikidot.module.site import Site
from wikidot.module.site_block import IpBlock, UserBlock
from wikidot.module.site_member_admin import MemberAccessor, UserSearchResult, _user_id
from wikidot.module.user import User


class TestUserId:
    """_user_id ヘルパのテスト"""

    def test_int_passthrough(self):
        assert _user_id(42) == 42

    def test_user_object(self):
        user = MagicMock()
        user.id = 42
        assert _user_id(user) == 42

    def test_user_without_id_raises(self):
        user = MagicMock()
        user.id = None

        with pytest.raises(ValueError, match="User has no id"):
            _user_id(user)


class TestGetPaginated:
    """管理ビューの一覧取得（Task 2-1）のテスト"""

    def test_single_page(self):
        site = MagicMock(spec=Site)
        site.client = MagicMock()
        response = MagicMock()
        response.json.return_value = {
            "body": """
                <table>
                    <tr>
                        <td><span class="printuser">
                            <a onclick="WIKIDOT.page.listeners.userInfo(12345)" href="#">User1</a>
                        </span></td>
                    </tr>
                </table>
            """
        }
        site.amc_request.return_value = [response]

        accessor = MemberAccessor(site)
        with patch("wikidot.module.site_member.user_parser") as mock_user_parser:
            mock_user = MagicMock(spec=User)
            mock_user.client = site.client
            mock_user.id = 12345
            mock_user_parser.return_value = mock_user
            members = accessor.get_members()

        assert len(members) == 1
        call_body = site.amc_request.call_args[0][0][0]
        assert call_body["moduleName"] == "managesite/members/ManageSiteMembersListModule"
        assert call_body["page"] == 1

    def test_pager_with_only_one_page_returns_without_extra_request(self):
        site = MagicMock(spec=Site)
        site.client = MagicMock()
        response = MagicMock()
        response.json.return_value = {
            "body": """
                <table><tr><td><span class="printuser">
                    <a onclick="WIKIDOT.page.listeners.userInfo(1)" href="#">User1</a>
                </span></td></tr></table>
                <div class="pager"><a href="#">1</a><a href="#">next</a></div>
            """
        }
        site.amc_request.return_value = [response]

        accessor = MemberAccessor(site)
        with patch("wikidot.module.site_member.user_parser") as mock_user_parser:
            mock_user = MagicMock(spec=User)
            mock_user.client = site.client
            mock_user.id = 1
            mock_user_parser.return_value = mock_user
            members = accessor.get_members()

        assert len(members) == 1
        assert site.amc_request.call_count == 1

    def test_pagination(self):
        site = MagicMock(spec=Site)
        site.client = MagicMock()
        first_response = MagicMock()
        first_response.json.return_value = {
            "body": """
                <table><tr><td><span class="printuser">
                    <a onclick="WIKIDOT.page.listeners.userInfo(1)" href="#">User1</a>
                </span></td></tr></table>
                <div class="pager"><a href="#">1</a><a href="#">2</a><a href="#">next</a></div>
            """
        }
        second_response = MagicMock()
        second_response.json.return_value = {
            "body": """
                <table><tr><td><span class="printuser">
                    <a onclick="WIKIDOT.page.listeners.userInfo(2)" href="#">User2</a>
                </span></td></tr></table>
            """
        }
        site.amc_request.side_effect = [[first_response], [second_response]]

        accessor = MemberAccessor(site)
        with patch("wikidot.module.site_member.user_parser") as mock_user_parser:
            mock_user = MagicMock(spec=User)
            mock_user.client = site.client
            mock_user.id = 1
            mock_user_parser.return_value = mock_user
            moderators = accessor.get_moderators()

        assert len(moderators) == 2
        assert site.amc_request.call_count == 2

    def test_get_admins_uses_admins_module(self):
        site = MagicMock()
        response = MagicMock()
        response.json.return_value = {"body": "<table></table>"}
        site.amc_request.return_value = [response]

        MemberAccessor(site).get_admins()

        call_body = site.amc_request.call_args[0][0][0]
        assert call_body["moduleName"] == "managesite/members/ManageSiteAdminsModule"


class TestRemoveAndChangeMaster:
    """Task 2-2: removeMember / changeMaster / moderator permissions"""

    def test_remove_without_ban_omits_key(self):
        site = MagicMock()
        MemberAccessor(site).remove(42)

        body = site.amc_request.call_args[0][0][0]
        assert body["action"] == "ManageSiteMembershipAction"
        assert body["event"] == "removeMember"
        assert body["user_id"] == 42
        assert "ban" not in body

    def test_remove_with_ban_sends_yes(self):
        site = MagicMock()
        MemberAccessor(site).remove(42, ban=True)

        body = site.amc_request.call_args[0][0][0]
        assert body["ban"] == "yes"

    def test_change_master_uses_camel_case_userid(self):
        site = MagicMock()
        MemberAccessor(site).change_master(99)

        body = site.amc_request.call_args[0][0][0]
        assert body["event"] == "changeMaster"
        assert body["userId"] == 99
        assert "user_id" not in body

    def test_get_moderator_permissions_form_returns_raw_body(self):
        site = MagicMock()
        response = MagicMock()
        response.json.return_value = {"body": "<form>raw</form>"}
        site.amc_request.return_value = [response]

        result = MemberAccessor(site).get_moderator_permissions_form(7)

        assert result == {"body": "<form>raw</form>"}
        call_body = site.amc_request.call_args[0][0][0]
        assert call_body["moduleName"] == "managesite/ManageSiteModeratorPermissionsModule"
        assert call_body["moderatorId"] == 7

    def test_get_moderator_permissions_form_resolves_user_id_to_record_id(self):
        """live 2026-12-22: module keys on moderator record ID, not user ID"""
        site = MagicMock()
        site.client = MagicMock()
        no_such_moderator = WikidotStatusCodeException(
            "not_ok", "not_ok", {"status": "not_ok", "message": "No such moderator."}
        )
        moderators_response = MagicMock()
        moderators_response.json.return_value = {
            "body": """
                <table><tr>
                    <td>
                        <span class="printuser avatarhover">
                            <a href="https://www.wikidot.com/user:info/lambert-eggman"
                               onclick="WIKIDOT.page.listeners.userInfo(10382670); return false;">lambert-eggman</a>
                        </span>
                    </td>
                    <td>
                        <a href="javascript:;"
                           onclick="WIKIDOT.modules.ManageSiteModeratorsModule.listeners.moderatorPermissions(event, 31193)">
                            <i class="icon-cog"></i> Manage</a>
                    </td>
                </tr></table>
            """
        }
        form_response = MagicMock()
        form_response.json.return_value = {"body": '<form id="sm-mod-perms-form"></form>'}
        site.amc_request.side_effect = [
            no_such_moderator,
            [moderators_response],
            [form_response],
        ]

        with patch("wikidot.module.site_member_admin.user_parser") as mock_user_parser:
            parsed_user = MagicMock()
            parsed_user.id = 10382670
            mock_user_parser.return_value = parsed_user
            result = MemberAccessor(site).get_moderator_permissions_form(10382670)

        assert result == {"body": '<form id="sm-mod-perms-form"></form>'}
        first_call, list_call, retry_call = site.amc_request.call_args_list
        assert first_call[0][0][0]["moderatorId"] == 10382670
        assert list_call[0][0][0]["moduleName"] == "managesite/members/ManageSiteModeratorsModule"
        assert retry_call[0][0][0]["moderatorId"] == 31193

    def test_save_moderator_permissions_passes_fields_verbatim(self):
        site = MagicMock()
        MemberAccessor(site).save_moderator_permissions(foo="bar", baz=1)

        body = site.amc_request.call_args[0][0][0]
        assert body["action"] == "ManageSiteMembershipAction"
        assert body["event"] == "saveModeratorPermissions"
        assert body["foo"] == "bar"
        assert body["baz"] == 1

    def test_resolve_moderator_record_id_handles_malformed_rows_and_no_match(self):
        site = MagicMock()
        site.client = MagicMock()
        response = MagicMock()
        response.json.return_value = {
            "body": """
                <table>
                    <tr><th>header</th></tr>
                    <tr><td><span class="printuser">
                        <a onclick="WIKIDOT.page.listeners.userInfo(1)" href="#">U1</a>
                    </span></td></tr>
                    <tr><td><a onclick="moderatorPermissions(event, 1)">Manage</a></td></tr>
                    <tr><td><span class="printuser">
                        <a onclick="WIKIDOT.page.listeners.userInfo(2)" href="#">U2</a>
                    </span></td>
                    <td><a onclick="moderatorPermissions(event, notanumber)">Manage</a></td></tr>
                    <tr><td><span class="printuser">
                        <a onclick="WIKIDOT.page.listeners.userInfo(3)" href="#">U3</a>
                    </span></td>
                    <td><a onclick="moderatorPermissions(event, 33)">Manage</a></td></tr>
                    <tr><td><span class="printuser">
                        <a onclick="WIKIDOT.page.listeners.userInfo(4)" href="#">U4</a>
                    </span></td>
                    <td><a onclick="moderatorPermissions(event, 44)">Manage</a></td></tr>
                </table>
            """
        }
        site.amc_request.return_value = [response]
        other_user = MagicMock()
        other_user.id = 4
        with patch(
            "wikidot.module.site_member_admin.user_parser",
            side_effect=[ValueError("bad user"), other_user],
        ):
            assert MemberAccessor(site)._resolve_moderator_record_id(2) is None

    def test_get_moderator_permissions_form_reraises_other_errors(self):
        site = MagicMock()
        error = WikidotStatusCodeException("not_ok", "not_ok", {"message": "An error occurred"})
        site.amc_request.side_effect = error

        with pytest.raises(WikidotStatusCodeException) as exc_info:
            MemberAccessor(site).get_moderator_permissions_form(7)

        assert exc_info.value is error

    def test_get_moderator_permissions_form_reraises_when_moderator_not_found(self):
        site = MagicMock()
        site.client = MagicMock()
        error = WikidotStatusCodeException("not_ok", "not_ok", {"message": "No such moderator."})
        empty_moderators = MagicMock()
        empty_moderators.json.return_value = {"body": "<table></table>"}
        site.amc_request.side_effect = [error, [empty_moderators]]

        with pytest.raises(WikidotStatusCodeException) as exc_info:
            MemberAccessor(site).get_moderator_permissions_form(7)

        assert exc_info.value is error

    def test_get_moderator_permissions_form_reraises_when_record_id_equals_input(self):
        site = MagicMock()
        site.client = MagicMock()
        error = WikidotStatusCodeException("not_ok", "not_ok", {"message": "No such moderator."})
        moderators_response = MagicMock()
        moderators_response.json.return_value = {
            "body": """
                <table><tr>
                    <td><span class="printuser">
                        <a onclick="WIKIDOT.page.listeners.userInfo(7)" href="#">U7</a>
                    </span></td>
                    <td><a onclick="moderatorPermissions(event, 7)">Manage</a></td>
                </tr></table>
            """
        }
        site.amc_request.side_effect = [error, [moderators_response]]
        parsed_user = MagicMock()
        parsed_user.id = 7
        with (
            patch("wikidot.module.site_member_admin.user_parser", return_value=parsed_user),
            pytest.raises(WikidotStatusCodeException) as exc_info,
        ):
            MemberAccessor(site).get_moderator_permissions_form(7)

        assert exc_info.value is error


class TestInvitations:
    """Task 2-4: 招待"""

    def test_search_users_looks_up_names_by_id_string(self):
        """userNames is an object keyed by user ID as a string, not a parallel array
        (confirmed live 2026-07-29; see 40_admin-managesite.md)"""
        site = MagicMock()
        response = MagicMock()
        response.json.return_value = {
            "userIds": [3396310, 9625925],
            "userNames": {"3396310": "ukwhatn", "9625925": "ukwhatn Bot - test"},
        }
        site.amc_request.return_value = [response]

        results = MemberAccessor(site).search_users("a")

        assert results == [
            UserSearchResult(id=3396310, name="ukwhatn"),
            UserSearchResult(id=9625925, name="ukwhatn Bot - test"),
        ]

    def test_search_users_missing_name_falls_back_to_empty_string(self):
        site = MagicMock()
        response = MagicMock()
        response.json.return_value = {"userIds": [1], "userNames": {}}
        site.amc_request.return_value = [response]

        results = MemberAccessor(site).search_users("a")

        assert results == [UserSearchResult(id=1, name="")]

    def test_send_email_invitations_encodes_addresses_as_json_array_of_arrays(self):
        site = MagicMock()
        MemberAccessor(site).send_email_invitations([("a@example.com", "A", True)], message="hi")

        body = site.amc_request.call_args[0][0][0]
        assert body["addresses"] == '[["a@example.com", "A", true]]'
        assert body["message"] == "hi"

    def test_delete_email_invitation(self):
        site = MagicMock()
        MemberAccessor(site).delete_email_invitation(123)

        body = site.amc_request.call_args[0][0][0]
        assert body["event"] == "deleteEmailInvitation"
        assert body["invitationId"] == 123

    def test_resend_email_invitation(self):
        site = MagicMock()
        MemberAccessor(site).resend_email_invitation(123, message="again")

        body = site.amc_request.call_args[0][0][0]
        assert body["event"] == "resendEmailInvitation"
        assert body["invitationId"] == 123
        assert body["message"] == "again"

    def test_set_let_users_invite_always_sends_string_bool(self):
        site = MagicMock()
        MemberAccessor(site).set_let_users_invite(False)

        body = site.amc_request.call_args[0][0][0]
        assert body["enableLetUsersInvite"] == "false"

    def test_invite_admin_returns_user_id(self):
        site = MagicMock()
        response = MagicMock()
        response.json.return_value = {"result": "invited", "userId": 55}
        site.amc_request.return_value = [response]

        result = MemberAccessor(site).invite_admin(55)

        assert result == 55
        body = site.amc_request.call_args[0][0][0]
        assert body["action"] == "ManageSiteAction"
        assert body["event"] == "inviteAdmin"
        assert body["user_id"] == 55


class TestBlocks:
    """Task 2-5: ブロック"""

    def test_get_blocked_users_parses_rows(self):
        """live 2026-12-22 row shape: user, date, reason, action (4 tds)"""
        site = MagicMock()
        response = MagicMock()
        response.json.return_value = {
            "body": """
                <table>
                    <tr><th>User</th><th>Date</th><th>Reason</th><th></th></tr>
                    <tr>
                        <td><span class="printuser">
                            <a onclick="WIKIDOT.page.listeners.userInfo(1)" href="#">U1</a>
                        </span></td>
                        <td class="hidden-phone"><span class="odate time_1797903269">22 Dec 2026 01:34</span></td>
                        <td style="width: 50%;">spam</td>
                        <td>
                            <a onclick="WIKIDOT.modules.ManageSiteUserBlocksModule.listeners.deleteBlock(event, 1, 'U1')">Remove</a>
                        </td>
                    </tr>
                </table>
            """
        }
        site.amc_request.return_value = [response]

        with patch("wikidot.module.site_block.user_parser") as mock_user_parser:
            mock_user_parser.return_value = MagicMock()
            blocks = MemberAccessor(site).get_blocked_users()

        assert len(blocks) == 1
        assert isinstance(blocks[0], UserBlock)
        assert blocks[0].reason == "spam"
        call_body = site.amc_request.call_args[0][0][0]
        assert call_body["moduleName"] == "managesite/blocks/ManageSiteUserBlocksModule"

    def test_get_blocked_ips_extracts_block_id_from_onclick(self):
        """live 2026-12-22 row shape: ip, date, reason, action (4 tds)"""
        site = MagicMock()
        response = MagicMock()
        response.json.return_value = {
            "body": """
                <table>
                    <tr><th>IP</th><th>Date</th><th>Reason</th><th></th></tr>
                    <tr>
                        <td>1.2.3.4</td>
                        <td class="hidden-phone"><span class="odate time_1797903272">22 Dec 2026 01:34</span></td>
                        <td style="width: 50%">abuse</td>
                        <td>
                            <a onclick="WIKIDOT.modules.ManageSiteIpBlocksModule.listeners.deleteBlock(event, 999, '1.2.3.4')">Remove</a>
                        </td>
                    </tr>
                </table>
            """
        }
        site.amc_request.return_value = [response]

        blocks = MemberAccessor(site).get_blocked_ips()

        assert len(blocks) == 1
        assert isinstance(blocks[0], IpBlock)
        assert blocks[0].block_id == 999
        assert blocks[0].ip == "1.2.3.4"
        assert blocks[0].reason == "abuse"

    def test_get_blocked_users_skips_printuser_without_td(self):
        site = MagicMock()
        response = MagicMock()
        response.json.return_value = {
            "body": """
                <table>
                    <tr><th><span class="printuser">
                        <a onclick="WIKIDOT.page.listeners.userInfo(1)" href="#">U1</a>
                    </span></th></tr>
                </table>
            """
        }
        site.amc_request.return_value = [response]

        with patch("wikidot.module.site_block.user_parser") as mock_user_parser:
            mock_user_parser.return_value = MagicMock()
            blocks = MemberAccessor(site).get_blocked_users()

        assert blocks == []

    def test_get_blocked_users_skips_rows_without_printuser(self):
        site = MagicMock()
        response = MagicMock()
        response.json.return_value = {
            "body": """
                <table>
                    <tr><th>User</th><th>Reason</th></tr>
                    <tr>
                        <td><span class="printuser">
                            <a onclick="WIKIDOT.page.listeners.userInfo(1)" href="#">U1</a>
                        </span></td>
                        <td>spam</td>
                    </tr>
                </table>
            """
        }
        site.amc_request.return_value = [response]

        with patch("wikidot.module.site_block.user_parser") as mock_user_parser:
            mock_user_parser.return_value = MagicMock()
            blocks = MemberAccessor(site).get_blocked_users()

        assert len(blocks) == 1
        assert blocks[0].user is mock_user_parser.return_value

    def test_get_blocked_ips_skips_rows_without_matching_link_or_cells(self):
        site = MagicMock()
        response = MagicMock()
        response.json.return_value = {
            "body": """
                <table>
                    <tr><td>header</td></tr>
                    <tr>
                        <td>bad</td>
                        <td><a onclick="deleteBlock(event, notanumber)">unblock</a></td>
                    </tr>
                    <tr>
                        <a onclick="deleteBlock(event, 7)">no cell row</a>
                    </tr>
                    <tr>
                        <td>5.6.7.8</td>
                        <td><a onclick="deleteBlock(event, 42)">unblock</a></td>
                        <td>reason</td>
                    </tr>
                </table>
            """
        }
        site.amc_request.return_value = [response]

        blocks = MemberAccessor(site).get_blocked_ips()

        assert len(blocks) == 1
        assert blocks[0].block_id == 42
        assert blocks[0].ip == "5.6.7.8"
        assert blocks[0].reason == "reason"

    def test_block_user(self):
        site = MagicMock()
        MemberAccessor(site).block_user(1, reason="spam")

        body = site.amc_request.call_args[0][0][0]
        assert body["action"] == "ManageSiteBlockAction"
        assert body["event"] == "blockUser"
        assert body["userId"] == 1
        assert body["reason"] == "spam"

    def test_unblock_user_uses_user_id_not_block_id(self):
        site = MagicMock()
        MemberAccessor(site).unblock_user(1)

        body = site.amc_request.call_args[0][0][0]
        assert body["event"] == "deleteBlock"
        assert body["userId"] == 1

    def test_block_ip(self):
        site = MagicMock()
        MemberAccessor(site).block_ip("1.2.3.4", reason="abuse")

        body = site.amc_request.call_args[0][0][0]
        assert body["event"] == "blockIp"
        assert body["ips"] == "1.2.3.4"

    def test_unblock_ip_uses_block_id_not_user_id(self):
        site = MagicMock()
        MemberAccessor(site).unblock_ip(999)

        body = site.amc_request.call_args[0][0][0]
        assert body["event"] == "deleteIpBlock"
        assert body["blockId"] == 999
        assert "userId" not in body


class TestAbuseAndWatching:
    """Task 2-6: フラグ解除・自動監視・ブロックリンク"""

    def test_clear_user_flags(self):
        site = MagicMock()
        MemberAccessor(site).clear_user_flags(1)

        body = site.amc_request.call_args[0][0][0]
        assert body["action"] == "ManageSiteAbuseAction"
        assert body["event"] == "clearUserFlags"
        assert body["userId"] == 1

    def test_clear_page_flags(self):
        site = MagicMock()
        MemberAccessor(site).clear_page_flags("component:scp-173")

        body = site.amc_request.call_args[0][0][0]
        assert body["event"] == "clearPageFlags"
        assert body["path"] == "component:scp-173"

    def test_clear_anonymous_flags_without_proxy_omits_key(self):
        site = MagicMock()
        MemberAccessor(site).clear_anonymous_flags("1.2.3.4")

        body = site.amc_request.call_args[0][0][0]
        assert body["address"] == "1.2.3.4"
        assert "proxy" not in body

    def test_clear_anonymous_flags_with_proxy_sends_yes(self):
        site = MagicMock()
        MemberAccessor(site).clear_anonymous_flags("1.2.3.4", proxy=True)

        body = site.amc_request.call_args[0][0][0]
        assert body["proxy"] == "yes"

    def test_set_members_watching_with_categories(self):
        site = MagicMock()
        MemberAccessor(site).set_members_watching(watch_all=False, selected_categories=[1, 2])

        body = site.amc_request.call_args[0][0][0]
        assert body["event"] == "saveMembersWatching"
        assert body["selected_categories"] == [1, 2]
        assert "watch_all" not in body

    def test_set_members_watching_watch_all(self):
        site = MagicMock()
        MemberAccessor(site).set_members_watching(watch_all=True)

        body = site.amc_request.call_args[0][0][0]
        assert body["watch_all"] == "on"

    def test_set_block_link(self):
        site = MagicMock()
        MemberAccessor(site).set_block_link(3, block_link=True)

        body = site.amc_request.call_args[0][0][0]
        assert body["action"] == "ManageSiteAction"
        assert body["event"] == "saveBlockLink"
        assert body["karmaLevel"] == 3
        assert body["blockLink"] == "true"
