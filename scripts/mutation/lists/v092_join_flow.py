"""Mutations for 0.9.2: sharing a project with another person, from the link to the first message.

Run: uv run python scripts/mutation/run.py scripts/mutation/lists/v092_join_flow.py
Format and meaning: scripts/mutation/run.py.

Every entry breaks one line that makes the join work: what an invitation lives for, what joining
tells the page, what looking at an invitation costs, and the two places where the project's own
chat had to be made to look like the page the person already has. The listed tests must then
fail. Names start with the area (`invite:`, `join:`, `chat:`).

0.9.2 的变异：把一个项目分享给另一个人，从链接到第一条消息。

运行：uv run python scripts/mutation/run.py scripts/mutation/lists/v092_join_flow.py 格式和含义：
scripts/mutation/run.py。

每个条目都会破坏让加入功能成立的一行：邀请的有效期、加入之后告诉页面什么、查看一个邀请要付出什么代价，
以及项目自己的聊天，必须被做成看起来像那个人已经有的页面的那两处地方。列出的测试这时必须失败。名字以
所属区域开头（`invite:`、`join:`、`chat:`）。
"""

# ruff: noqa

# Left out on purpose, because no caller can tell the mutation from the original:
# - the `manage=True` of the route that takes invitations back: `revoke_invites` asks the store
#   for the same right, and refuses with the same 403.
# - the project check in `_invited_project`: `create_member_invite` never makes an invitation for
#   a personal space, so there is none to refuse.
# 有意没写，因为没有任何调用方能把这个变异和原来的区分开：
# - 收回邀请的那个路由里的 `manage=True`：`revoke_invites` 向存储要的是同样的权限，并且会用同样的
#   403 拒绝。
# - `_invited_project` 里的项目检查：`create_member_invite` 从不为个人空间创建邀请，所以没有什么可拒
#   绝的。

ID = "src/personal_agent/collaboration/store.py"
WEB = "src/personal_agent/channels/web/collaboration.py"
API = "src/personal_agent/channels/web/api.py"
RUN = "src/personal_agent/collaboration/runtime.py"
CON = "src/personal_agent/channels/web/contracts.py"

TJ = ["tests/test_v3_join_flow.py"]
TI = ["tests/test_collaboration_identity.py"]
TA = ["tests/test_assistant_http.py"]

M = [
    # ---- what an invitation lives for ----------------------------------------------------
    # ---- 邀请的有效期 ----
    (
        "invite: a link sent to another person lasts a day, not ten minutes",
        ID,
        "lifetime_s=MEMBER_INVITE_SECONDS,",
        "lifetime_s=INVITE_SECONDS,",
        TJ + TI,
    ),
    (
        "invite: taking invitations back counts only the ones that could still be used",
        ID,
        'AND used_at IS NULL AND revoked_at IS NULL AND expires_at > ?",\n'
        "                    (now, space_id, kind, kind, now),",
        'AND used_at IS NULL AND revoked_at IS NULL AND expires_at < ?",\n'
        "                    (now, space_id, kind, kind, now),",
        TJ,
    ),
    (
        "invite: taking invitations back leaves the other kinds of code alone",
        ID,
        "(? IS NULL OR kind = ?) ",
        "(? IS NULL OR kind != ?) ",
        TJ,
    ),
    # ---- what joining tells the page ---------------------------------------------------------
    # ---- 加入之后告诉页面什么 ----
    (
        "join: someone already in the project does not use the invitation up",
        ID,
        'if existing is not None and existing["revoked_at"] is None:',
        'if False and existing is not None and existing["revoked_at"] is None:',
        TJ + TI,
    ),
    (
        "join: the answer says whether anyone was joined",
        ID,
        'return Enrollment(principal, space, False, None, _role(existing["role"]), False)',
        'return Enrollment(principal, space, False, None, _role(existing["role"]), True)',
        TJ,
    ),
    (
        "join: the answer says whether anyone was joined (the page's copy of it)",
        WEB,
        '"joined": enrolled.joined,',
        '"joined": True,',
        TJ,
    ),
    (
        "join: someone already signed in keeps the one session they have",
        WEB,
        "            if existing is not None:\n                # Already signed in as this person",
        "            if False:\n                # Already signed in as this person",
        TJ + TA,
    ),
    # ---- looking at an invitation ----------------------------------------------------------
    # ---- 查看一个邀请 ----
    (
        "join: reading an invitation does not use it up",
        ID,
        "        space = self._invited_project(row)\n        inside = (",
        "        space = self._invited_project(row)\n        self._consume(row)\n        inside = (",
        TJ,
    ),
    (
        "join: the preview says who is already in the project",
        ID,
        "            principal_id is not None\n            and self.db.one(",
        "            False\n            and self.db.one(",
        TJ,
    ),
    (
        "join: the preview names the person who sent the invitation",
        ID,
        'self.principal(row["issued_by"]).display_name,\n            float(row["expires_at"]),',
        '"",\n            float(row["expires_at"]),',
        TJ,
    ),
    (
        "join: the preview needs no sign-in",
        CON,
        '        InvitePreviewResponse,\n        authority="public",',
        '        InvitePreviewResponse,\n        authority="session",',
        TJ,
    ),
    (
        "join: a right look at an invitation costs nothing",
        WEB,
        "self.throttle(request, count=False)",
        "self.throttle(request)",
        TJ,
    ),
    (
        "join: a wrong code costs an attempt, even when only looking",
        WEB,
        "        except InvalidInvite:\n            self.strike(request)\n            raise",
        "        except InvalidInvite:\n            raise",
        TJ,
    ),
    # ---- the project's chat is the page the person already has -------------------------------
    # ---- 项目的聊天，就是那个人已经有的页面 ----
    (
        "chat: a project's chat reports the version of the page it was served with",
        WEB,
        "assets=(self.api.assets, self.api.version),",
        "assets=None,",
        TJ,
    ),
    (
        "chat: a project's chat uses the files it was handed, not its own copy",
        API,
        "assets or load_assets(agent=app.config.agent.name)",
        "load_assets(agent=app.config.agent.name)",
        TJ,
    ),
    (
        "chat: a personal space keeps the product's name",
        RUN,
        'if space.kind == "project":',
        "if True:",
        TJ,
    ),
]
