"""Who may open the web page: pairing links, and the browser sessions they turn into.

The page can run the agent, so getting in is the one thing that must be hard. The flow, in the
order it happens:

1. At the computer the owner runs `pa web pair`. That makes a random code (192 bits) and prints it
   as a link, `https://.../#pair=CODE`. The code is in the link's *fragment*: browsers never send a
   fragment to a server, so it cannot appear in an access log, a proxy log or a Referer header.
2. The page reads the fragment and trades it for a session once. The code then stops working.
3. The session is a second random token in an HttpOnly cookie. This store keeps only the SHA-256 of
   both tokens: a copy of the database (a backup, a stolen laptop image) cannot open the page.
4. A session lasts a while after it was last used, and the owner can end any of them, from the
   computer, at any time.

Both tokens are long random strings, so a fast hash is the right one (nothing here is a password
that a person picked) and looking them up by their hash leaks nothing useful.

谁可以打开网页：配对链接，以及它们换来的浏览器会话。

页面可以运行 agent，所以进门是唯一必须难的事。流程按发生的顺序是：

1. 主人在电脑上运行 `pa web pair`。它生成一个随机码（192 位），打印成一个链接
   `https://.../#pair=CODE`。
码在链接的*片段*里：浏览器从不把片段发给服务器，所以它不会出现在访问日志、代理日志或 Referer 头里。
2. 页面读取片段，用它换一个会话，只能换一次。之后这个码就失效了。
3. 会话是放在 HttpOnly cookie 里的第二个随机 token。这个存储只保留两个 token 的 SHA-256：拿到数据库
   的副本
（一份备份、一台被偷的笔记本的镜像），也打不开页面。
4. 会话在最后一次使用之后能保持一段时间，主人可以随时在电脑上结束其中任何一个。

两个 token 都是很长的随机字符串，所以用快速哈希就对了（这里没有任何东西是人挑的密码），而且按哈希去
查找，不会泄露任何有用的信息。
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import sqlite3
from dataclasses import dataclass, replace

from personal_agent.channels.pairing import clean_label
from personal_agent.clock import Clock, SystemClock
from personal_agent.collaboration.models import OWNER_ID, AccessDenied, InvalidInvite
from personal_agent.collaboration.store import IdentityStore
from personal_agent.db import Database
from personal_agent.security.sanitize import strip_invisible

log = logging.getLogger(__name__)

TOUCH_EVERY_S = 60.0
"""Using a session pushes its expiry forward, at most once a minute (not a write per request)."""
MAX_CODE_CHARS = 200
"""Longer than any code we make, shorter than something worth hashing."""
KEEP_DEAD_S = 7 * 86400.0
"""How long ended sessions stay visible in `pa web sessions` before they are forgotten."""
MAX_LIVE_INVITES = 5
"""Links that wait to be used. More than that is somebody mashing the command."""


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def clean_agent(text: str) -> str:
    """A browser's own description of itself, reduced to something safe to print and easy to
    recognise ("Safari on iPhone"). It is only ever shown to the owner.

    浏览器对自己的描述，精简成可以放心打印、又容易辨认的样子（“iPhone 上的 Safari”）。它只会显示给主
    人。
    """
    flat = " ".join(strip_invisible(text, formatting=True).split())
    for needle, name in (
        ("Edg/", "Edge"),
        ("Firefox/", "Firefox"),
        ("CriOS/", "Chrome"),
        ("Chrome/", "Chrome"),
        ("Safari/", "Safari"),
    ):
        if needle in flat:
            browser = name
            break
    else:
        browser = flat[:30] or "unknown browser"
    for needle, name in (
        ("iPhone", "iPhone"),
        ("iPad", "iPad"),
        ("Android", "Android"),
        ("Macintosh", "Mac"),
        ("Windows", "Windows"),
        ("Linux", "Linux"),
    ):
        if needle in flat:
            return f"{browser} on {name}"
    return browser


@dataclass(frozen=True)
class Invite:
    code: str
    """Shown once, when it is made; only its hash is stored."""
    label: str
    expires_at: float


@dataclass(frozen=True)
class PendingInvite:
    label: str
    created_at: float
    expires_at: float


@dataclass(frozen=True)
class WebSession:
    id: int
    label: str
    agent: str
    created_at: float
    last_seen_at: float
    expires_at: float
    revoked_at: float | None = None
    principal_id: str = OWNER_ID
    authz_version: int = 1

    def state(self, now: float) -> str:
        if self.revoked_at is not None:
            return "revoked"
        return "expired" if self.expires_at <= now else "active"


@dataclass(frozen=True)
class NewSession:
    token: str
    """What goes in the cookie. Not stored anywhere on this side."""
    session: WebSession


def _session(row: sqlite3.Row) -> WebSession:
    return WebSession(
        id=row["id"],
        label=row["label"],
        agent=row["agent"],
        created_at=row["created_at"],
        last_seen_at=row["last_seen_at"],
        expires_at=row["expires_at"],
        revoked_at=row["revoked_at"],
        principal_id=row["principal_id"],
        authz_version=row["authz_version"],
    )


class WebAuth:
    def __init__(
        self,
        db: Database,
        clock: Clock | None = None,
        *,
        session_days: float = 30.0,
        invite_minutes: float = 10.0,
    ) -> None:
        self.db = db
        self.clock = clock or SystemClock()
        self.session_s = session_days * 86400.0
        self.invite_s = invite_minutes * 60.0

    # ---- links ------------------------------------------------------------------------
    # ---- 链接 ----
    def invite(
        self, label: str = "", *, principal_id: str = OWNER_ID, issued_by: str | None = None
    ) -> Invite:
        """A one-time code for a browser to trade for a session.

        一个一次性的码，让浏览器去换会话。
        """
        now = self.clock.now()
        code = secrets.token_urlsafe(24)
        with self.db.tx():
            identities = IdentityStore(self.db, self.clock)
            issuer = identities.principal(issued_by or principal_id)
            identities.principal(principal_id)
            if issuer.id != principal_id:
                identities.require_admin(issuer.id)
            self._purge(now)
            waiting = self.db.scalar(
                "SELECT COUNT(*) FROM web_invites WHERE used_at IS NULL AND expires_at > ? AND principal_id = ?",
                (now, principal_id),
                default=0,
            )
            if waiting >= MAX_LIVE_INVITES:
                raise TooManyInvites(
                    f"{waiting} pairing links are still waiting to be used; use one, or wait for "
                    "them to expire"
                )
            self.db.execute(
                "INSERT INTO web_invites(token_hash, label, created_at, expires_at, principal_id, issued_by, issuer_version) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    digest(code),
                    clean_label(label),
                    now,
                    now + self.invite_s,
                    principal_id,
                    issuer.id,
                    issuer.authz_version,
                ),
            )
        return Invite(code, clean_label(label), now + self.invite_s)

    def pending_invites(self, *, principal_id: str | None = None) -> list[PendingInvite]:
        rows = self.db.query(
            "SELECT * FROM web_invites WHERE used_at IS NULL AND expires_at > ? "
            "AND (? IS NULL OR principal_id = ?) ORDER BY created_at",
            (self.clock.now(), principal_id, principal_id),
        )
        return [PendingInvite(r["label"], r["created_at"], r["expires_at"]) for r in rows]

    def cancel_invites(self, *, principal_id: str | None = None) -> int:
        """Make every unused pairing link stop working.  让每一个没用过的配对链接都失效。"""
        with self.db.tx():
            cur = self.db.execute(
                "UPDATE web_invites SET used_at = ? WHERE used_at IS NULL AND (? IS NULL OR principal_id = ?)",
                (self.clock.now(), principal_id, principal_id),
            )
        return cur.rowcount

    def redeem(self, code: str, *, agent: str = "") -> NewSession | None:
        """Trade a pairing code for a session. The code is used up whether or not anything else
        goes wrong afterwards; a wrong, used or expired code returns None.

        用配对码换一个会话。不管之后有没有出别的问题，这个码都已经用掉了；错的、已用过的或已过期的码，
        返回 None。
        """
        code = code.strip()
        if not code or len(code) > MAX_CODE_CHARS:
            return None
        now = self.clock.now()
        with self.db.tx():
            identities = IdentityStore(self.db, self.clock)
            invite = self.db.one(
                "SELECT * FROM web_invites WHERE token_hash = ? AND used_at IS NULL AND expires_at > ?",
                (digest(code), now),
            )
            if invite is None:
                try:
                    principal_id = identities.redeem_device(code)
                except (InvalidInvite, AccessDenied):
                    return None
                return self.create_session(principal_id, label="Paired device", agent=agent)
            try:
                issuer = identities.principal(invite["issued_by"])
                identities.principal(invite["principal_id"])
                if issuer.authz_version != invite["issuer_version"]:
                    return None
                if issuer.id != invite["principal_id"]:
                    identities.require_admin(issuer.id)
            except AccessDenied:
                return None
            claimed = self.db.execute(
                "UPDATE web_invites SET used_at = ? "
                "WHERE token_hash = ? AND used_at IS NULL AND expires_at > ?",
                (now, digest(code), now),
            )
            if claimed.rowcount != 1:
                return None
            return self.create_session(invite["principal_id"], label=invite["label"], agent=agent)

    def create_session(self, principal_id: str, *, label: str = "", agent: str = "") -> NewSession:
        """Issue only after an authenticated invitation/recovery flow, in its transaction.

        This is an internal capability, not a public endpoint that accepts a principal ID.

        只能在经过认证的邀请或找回流程里，在它的事务中签发。

        这是一个内部能力，不是一个接受任意主体 ID 的公开端点。
        """
        with self.db.tx():
            principal = IdentityStore(self.db, self.clock).principal(principal_id)
            now = self.clock.now()
            token = secrets.token_urlsafe(32)
            new_id = self.db.insert(
                """INSERT INTO web_sessions(token_hash, label, agent, created_at, last_seen_at,
                                            expires_at, principal_id, authz_version)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    digest(token),
                    clean_label(label),
                    clean_agent(agent),
                    now,
                    now,
                    now + self.session_s,
                    principal.id,
                    principal.authz_version,
                ),
            )
            row = self.db.row("SELECT * FROM web_sessions WHERE id = ?", (new_id,))
        return NewSession(token, _session(row))

    # ---- sessions ---------------------------------------------------------------------
    # ---- 会话 ----
    def lookup(self, token: str) -> WebSession | None:
        """The session a cookie belongs to, or None. Never raises: a database that cannot be read
        lets nobody in.

        一个 cookie 所属的会话，没有就返回 None。永不抛出异常：数据库读不出来，就不放任何人进来。
        """
        if not token or len(token) > MAX_CODE_CHARS:
            return None
        now = self.clock.now()
        try:
            row = self.db.one(
                "SELECT s.* FROM web_sessions s JOIN principals p ON p.id = s.principal_id "
                "WHERE s.token_hash = ? AND s.revoked_at IS NULL AND s.expires_at > ? "
                "AND p.disabled_at IS NULL AND p.authz_version = s.authz_version",
                (digest(token), now),
            )
            if row is None:
                return None
            session = _session(row)
            if now - session.last_seen_at >= TOUCH_EVERY_S:
                self.db.execute(
                    "UPDATE web_sessions SET last_seen_at = ?, expires_at = ? WHERE id = ?",
                    (now, now + self.session_s, session.id),
                )
                session = replace(session, last_seen_at=now, expires_at=now + self.session_s)
        except sqlite3.Error:
            log.warning("could not read the web sessions; letting nobody in", exc_info=True)
            return None
        return session

    def sessions(
        self, *, include_ended: bool = False, principal_id: str | None = None
    ) -> list[WebSession]:
        if include_ended:
            rows = self.db.query(
                "SELECT * FROM web_sessions WHERE (? IS NULL OR principal_id = ?) ORDER BY created_at",
                (principal_id, principal_id),
            )
        else:
            rows = self.db.query(
                "SELECT * FROM web_sessions WHERE revoked_at IS NULL AND expires_at > ? "
                "AND (? IS NULL OR principal_id = ?) ORDER BY created_at",
                (self.clock.now(), principal_id, principal_id),
            )
        return [_session(r) for r in rows]

    def revoke(self, session_id: int, *, principal_id: str | None = None) -> bool:
        with self.db.tx():
            cur = self.db.execute(
                "UPDATE web_sessions SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL "
                "AND (? IS NULL OR principal_id = ?)",
                (self.clock.now(), session_id, principal_id, principal_id),
            )
        return cur.rowcount > 0

    def revoke_token(self, token: str) -> bool:
        """Sign out the browser that holds this cookie.  让持有这个 cookie 的浏览器退出登录。"""
        with self.db.tx():
            cur = self.db.execute(
                "UPDATE web_sessions SET revoked_at = ? WHERE token_hash = ? AND revoked_at IS NULL",
                (self.clock.now(), digest(token)),
            )
        return cur.rowcount > 0

    def revoke_all(self, *, principal_id: str | None = None) -> int:
        with self.db.tx():
            cur = self.db.execute(
                "UPDATE web_sessions SET revoked_at = ? WHERE revoked_at IS NULL AND (? IS NULL OR principal_id = ?)",
                (self.clock.now(), principal_id, principal_id),
            )
        return cur.rowcount

    # ---- housekeeping -----------------------------------------------------------------
    # ---- 清理 ----
    def _purge(self, now: float) -> None:
        """Forget what has been dead for a while. Done whenever a link is made (the daily upkeep,
        maintenance.py, does the same by the owner's retention settings).

        忘掉那些已经失效一段时间的东西。每次生成链接时都会做（每日维护 maintenance.py 也会按主人设定
        的保留期做同样的事）。
        """
        old = now - KEEP_DEAD_S
        self.db.execute(
            "DELETE FROM web_invites WHERE expires_at < ? OR (used_at IS NOT NULL AND used_at < ?)",
            (old, old),
        )
        self.db.execute(
            "DELETE FROM web_sessions WHERE expires_at < ? OR (revoked_at IS NOT NULL AND revoked_at < ?)",
            (old, old),
        )


class TooManyInvites(Exception):
    """Too many unused pairing links at once.  同时存在的未使用配对链接太多了。"""
