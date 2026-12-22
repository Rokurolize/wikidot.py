"""
Module for parsing Wikidot site user/IP block listings

`managesite/blocks/{ManageSiteUserBlocksModule,ManageSiteIpBlocksModule}`
render these lists; there is no pagination parameter for either (unlike the
member lists in site_member_admin.py) per this project's JS research
(`managesite_blocks_ManageSiteUserBlocksModule.js` /
`managesite_blocks_ManageSiteIpBlocksModule.js` take no `page` argument).

Access these through `Site.member.get_blocked_users()` /
`Site.member.get_blocked_ips()`, not directly.
"""

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from bs4 import BeautifulSoup

from ..util.parser import user as user_parser

if TYPE_CHECKING:
    from .site import Site
    from .user import AbstractUser

#: Matches the `deleteBlock(event, <id>, ...)` onclick handlers Wikidot's
#: client embeds per row (see forum_post_revision.py's showRevision(event, id)
#: for the same onclick-parsing pattern used elsewhere in this codebase).
_DELETE_BLOCK_ID_RE = re.compile(r"deleteBlock\s*\(\s*event\s*,\s*(\d+)")


@dataclass
class UserBlock:
    """
    A single blocked-user entry

    Row markup verified live 2026-12-22 on sandbox-for-codex.wikidot.com
    (account A blocked non-member account B, reason "wikidotpy wire verify
    temp user block"): each data row under
    `managesite/blocks/ManageSiteUserBlocksModule` is a 4-`td` row:
    `span.printuser` (user), `span.odate` (date, in a `td.hidden-phone`),
    the reason text, and an action cell with the `deleteBlock(event,
    <userId>, '<name>')` link. The empty table has a header `tr` (th-only)
    and a colspan-4 "no blocked users" row, both skipped by `_parse_all`.
    The block request itself (`blockUser`) rejects current site members
    with status `user_member`; blocking a non-member succeeded live.

    Attributes
    ----------
    site : Site
        The site the block applies to
    user : AbstractUser
        The blocked user
    reason : str
        Block reason (3rd `td` of the live row)
    """

    site: "Site"
    user: "AbstractUser"
    reason: str

    @staticmethod
    def _parse_all(site: "Site", html: BeautifulSoup) -> list["UserBlock"]:
        """Internal method to extract blocked-user entries from list HTML"""
        blocks: list[UserBlock] = []

        for row in html.select("table tr"):
            user_elem = row.select_one("span.printuser")
            if user_elem is None:
                continue

            user = user_parser(site.client, user_elem)

            cells = row.select("td")
            if not cells:
                continue
            # Live rows: [user, date, reason, action]; fall back to the
            # last cell for older/simpler 2-cell shapes.
            reason_cell = cells[2] if len(cells) >= 3 else cells[-1]
            reason = reason_cell.get_text(" ", strip=True)

            blocks.append(UserBlock(site, user, reason))

        return blocks


@dataclass
class IpBlock:
    """
    A single blocked-IP entry

    Row markup verified live 2026-12-22 on sandbox-for-codex.wikidot.com
    (account A blocked IP 203.0.113.77, reason "wikidotpy wire verify temp
    ip block"): each data row under
    `managesite/blocks/ManageSiteIpBlocksModule` is a 4-`td` row: IP text,
    `span.odate` (date), reason text, and an action cell with the
    `deleteBlock(event, <blockId>, '<ip>')` link. `block_id` is the first
    numeric argument of that onclick handler (confirmed live as a block ID,
    not the IP itself -- asymmetric with `UserBlock`, whose equivalent
    argument is a user ID; see site_member_admin.py's
    `unblock_user`/`unblock_ip` docstrings).

    Attributes
    ----------
    site : Site
        The site the block applies to
    block_id : int
        Block ID (required by `unblock_ip`)
    ip : str
        Blocked IP address/range (1st `td` of the live row)
    reason : str
        Block reason (3rd `td` of the live row)
    """

    site: "Site"
    block_id: int
    ip: str
    reason: str

    @staticmethod
    def _parse_all(site: "Site", html: BeautifulSoup) -> list["IpBlock"]:
        """Internal method to extract blocked-IP entries from list HTML"""
        blocks: list[IpBlock] = []

        for row in html.select("table tr"):
            link = row.select_one("a[onclick*='deleteBlock']")
            if link is None:
                continue

            match = _DELETE_BLOCK_ID_RE.search(str(link.get("onclick", "")))
            if match is None:
                continue
            block_id = int(match.group(1))

            cells = row.select("td")
            if not cells:
                continue
            ip = cells[0].get_text(strip=True)
            # Live rows: [ip, date, reason, action]; fall back to the last
            # cell for simpler shapes.
            reason_cell = cells[2] if len(cells) >= 3 else cells[-1]
            reason = reason_cell.get_text(" ", strip=True)

            blocks.append(IpBlock(site, block_id, ip, reason))

        return blocks
