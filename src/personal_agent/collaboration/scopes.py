"""Each new space gets its own data folder and a deliberately limited configuration.

每个新空间都有自己的数据文件夹，和一份有意受限的配置。
"""

from __future__ import annotations

import re

from personal_agent.collaboration.models import OWNER_SPACE, IdentityError
from personal_agent.config import AgentConfig, Config
from personal_agent.paths import Paths

SPACE_ID = re.compile(r"s_[a-f0-9]{32}\Z")


def space_paths(root: Paths, space_id: str) -> Paths:
    """Generated identifiers only. Never resolve a user path into a data-directory capability.

    只用生成的标识符。绝不把用户给的路径，解析成数据目录的访问能力。
    """
    if space_id == OWNER_SPACE:
        return root
    if not SPACE_ID.fullmatch(space_id):
        raise IdentityError("Invalid space identifier.")
    parent = root.home / "spaces"
    destination = parent / space_id
    for directory in (parent, destination):
        if directory.is_symlink():
            raise IdentityError("Space directories must not be symbolic links.")
        if directory.exists() and not directory.is_dir():
            raise IdentityError("Space directory is unavailable.")
        directory.mkdir(mode=0o700, parents=False, exist_ok=True)
        directory.chmod(0o700)
    if (
        destination.resolve().parent != parent.resolve()
        or parent.resolve().parent != root.home.resolve()
    ):
        raise IdentityError("Space directory is outside the instance.")
    return Paths(home=destination)


def derive_space_config(root: Config) -> Config:
    """Copy operational limits/model routing, never owner capabilities or private identity.

    Each App loads preferences and skills only from its own physical root. The caller must use
    build_app(read_env=False, config=...), and disable local sandbox probing. Model inference is
    an intentionally shared service; the parent applies an aggregate instance budget.

    复制运行上的限额和模型路由，绝不复制主人的能力或私人身份。

    每个 App 只从它自己的物理根目录加载偏好和技能。调用方必须使用 build_app(read_env=False,
    config=...)，并关闭本地沙箱探测。模型推理是有意共享的服务；由上一级施加一个整体的实例预算。
    """
    data = root.model_dump(mode="python")
    data["agent"]["owner_name"] = None
    # 产品自己的名字，不是主人的
    data["agent"]["name"] = AgentConfig().name  # the product's own name, not the owner's
    data["tools"]["shell"] = False
    data["sandbox"]["extra_read"] = []
    data["sandbox"]["extra_write"] = []
    data["sandbox"]["backend"] = "auto"
    data["secrets"] = {}
    data["mcp"] = {"enabled": False, "servers": []}
    data["plugins"] = {"enabled": [], "settings": {}}
    data["skills"]["enabled"] = False
    data["net"]["allow_private"] = []
    data["policy"] = {
        "mode": "supervised",
        "approval_timeout_hours": root.policy.approval_timeout_hours,
    }
    data["telegram"] = {"enabled": False}
    data["dingtalk"] = {"enabled": False}
    data["feishu"] = {"enabled": False}
    data["webhooks"] = {"enabled": False, "routes": {}}
    data["web"]["enabled"] = False
    # 一个空间把它的笔记放在它自己的文件夹里
    data["vault"]["path"] = None  # a space keeps its notes in its own folder
    data["vault"]["exclude"] = []
    data["notify"]["channel"] = "web"
    data["runtime"]["concurrency"] = 1
    return Config.model_validate(data)
