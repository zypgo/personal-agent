"""Python plugins: extra tools that ship as installable packages.

A plugin declares an entry point in the group `personal_agent.plugins`:

    [project.entry-points."personal_agent.plugins"]
    weather = "my_weather:register"

and its `register(api)` function adds what it provides through `PluginApi`. Two rules keep this
from becoming a way to run unreviewed code:

* Installing a package does not switch it on. Only the names in `[plugins] enabled` are loaded,
  because a plugin is ordinary code running inside the agent with the owner's rights (unlike an
  MCP server or a skill, it is not in a separate process). Prefer MCP when a tool can live there.
* A plugin's tools are registered like every other tool: they get the `plugin__<name>__` prefix,
  they go through the same guard (policy, approval, audit, output limits, timeouts), and they
  are offered to runs the owner is part of (`full`, `scheduled`), never to runs woken by outside
  content. Rules in `[policy]` apply to them by name.

A plugin may also add a *channel* (a chat app the owner can talk to the agent through). A channel
is switched on by the same list: it exists only if its plugin is enabled. The plugin decides who
the owner is on its side, and hands what they say to `Ingress`, the single door every channel uses
(see `PluginApi.add_channel`).

A plugin that fails to load costs only its own tools and channels: the others, and the agent,
carry on.

Python 插件：以可安装的包的形式提供的额外工具。

插件在 `personal_agent.plugins` 这一组里声明一个入口点（上面的
`[project.entry-points."personal_agent.plugins"]` 示例），它的 `register(api)` 函数，通过
`PluginApi` 加上它提供的东西。两条规则，让它不会变成运行未经审阅的代码的办法：

* 安装一个包，并不会把它打开。只有 `[plugins] enabled` 里的名字才会被加载，因为插件是在 agent 里面、
  以主人的权限运行的普通代码
（和 MCP 服务器或技能不同，它不在单独的进程里）。工具能放在 MCP 里的时候，优先用 MCP。
* 插件的工具和其他工具一样注册：它们有 `plugin__<name>__` 前缀，经过同一个守卫（策略、审批、审计、输
  出限制、超时），
只提供给主人参与的运行（`full`、`scheduled`），绝不提供给被外部内容唤醒的运行。`[policy]` 里的规则按
名字对它们生效。

插件还可以加一个*渠道*（主人可以通过它和 agent 说话的聊天应用）。渠道由同一份列表打开：只有它的插件
启用了，它才存在。谁是主人，由插件在它那一边决定，并把他们说的话交给 `Ingress`，也就是每个渠道都要用
的唯一一道门（见 `PluginApi.add_channel`）。

加载失败的插件，损失的只是它自己的工具和渠道：其他的，以及 agent，照常运行。
"""

from __future__ import annotations

import copy
import dataclasses
import logging
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path
from typing import Any

from agents import FunctionTool

from personal_agent.config import PluginsConfig
from personal_agent.paths import Paths
from personal_agent.tools.base import FULL, SCHEDULED, Category, ToolDef, ToolRegistry

log = logging.getLogger(__name__)

GROUP = "personal_agent.plugins"
API_VERSION = 1
NAME = re.compile(r"[A-Za-z][A-Za-z0-9-]{0,23}")
CHANNEL_NAME = re.compile(r"[a-z][a-z0-9-]{1,23}")
RESERVED_CHANNELS = frozenset({"cli", "web", "telegram", "dingtalk", "feishu", "webhooks", "auto"})
_NOT_NAME = re.compile(r"[^A-Za-z0-9_-]")


class PluginError(Exception):
    """A plugin asked for something the API does not allow.  一个插件要求了 API 不允许的事。"""


@dataclass(frozen=True)
class ChannelSpec:
    """A channel a plugin offers: built (with the app) only when the daemon starts.

    插件提供的一个渠道：只在守护进程启动时才（连同 app 一起）构建。
    """

    name: str
    factory: Callable[[Any], Any]
    push: bool
    plugin: str


class PluginApi:
    """What a plugin's `register` function is given. Version 1.

    交给插件的 `register` 函数的东西。第 1 版。
    """

    version = API_VERSION

    def __init__(
        self,
        name: str,
        registry: ToolRegistry,
        paths: Paths,
        settings: dict[str, Any] | None = None,
        channels: dict[str, ChannelSpec] | None = None,
    ) -> None:
        self.name = name
        self._registry = registry
        self._paths = paths
        self._settings = settings or {}
        self._channels = channels if channels is not None else {}
        self.added: list[str] = []
        self.added_channels: list[str] = []
        self.log = logging.getLogger(f"personal_agent.plugin.{name}")

    @property
    def settings(self) -> dict[str, Any]:
        """The plugin's own table from config.toml (`[plugins.settings.<name>]`), as a copy.
        Secrets do not belong there: read them from the environment.

        插件自己在 config.toml 里的表（`[plugins.settings.<name>]`），是一份副本。秘密不该放在那里：
        从环境变量里读。
        """
        return copy.deepcopy(self._settings)

    @property
    def data_dir(self) -> Path:
        """A private folder for the plugin's own files (inside the agent's home).

        给插件自己的文件用的私有文件夹（在 agent 的家目录里面）。
        """
        folder = self._paths.home / "plugins" / self.name
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        return folder

    def add_tool(
        self,
        tool: FunctionTool,
        *,
        category: Category | str,
        taints: bool = False,
        detail: Callable[[dict[str, Any]], str] | None = None,
        validate: Callable[[Any, dict[str, Any]], str | None] | None = None,
        floor: Callable[[Any, dict[str, Any]], str | None] | None = None,
        available: Callable[[Any], str | None] | None = None,
        timeout: Callable[[Any, dict[str, Any]], float] | None = None,
    ) -> str:
        """Offer a tool (an Agents SDK `FunctionTool`, e.g. from `@function_tool`). Returns the
        name the model sees.

        `category` says what the tool can do: one of `read`, `write`, `exec`, `net_write`, ...
        It decides whether a call needs the owner's approval, so declare the strictest truth.
        `taints=True` marks a tool that returns content the owner did not write (web pages,
        mail): a run that read it asks before acting.

        提供一个工具（一个 Agents SDK 的 `FunctionTool`，比如来自 `@function_tool`）。返回模型看到的
        名字。

        `category` 说明这个工具能做什么：`read`、`write`、`exec`、`net_write` 等之一。它决定一次调用
        要不要主人批准，所以要照最严格的实情声明。`taints=True` 标记一个会返回不是主人写的内容的工具
        （网页、邮件）：读过它的运行，在行动之前要先问。
        """
        try:
            kind = Category(category)
        except ValueError:
            allowed = ", ".join(c.value for c in Category)
            raise PluginError(f"unknown category {category!r} (use one of: {allowed})") from None
        if not isinstance(tool, FunctionTool):
            raise PluginError("add_tool takes a FunctionTool (for example from @function_tool)")
        short = _NOT_NAME.sub("_", tool.name) or "_"
        public = f"plugin__{self.name}__{short}"
        if len(public) > 64:
            raise PluginError(f"the tool name {public!r} is longer than the 64 characters allowed")
        renamed = dataclasses.replace(tool, name=public)
        self._registry.register(
            ToolDef(
                name=public,
                category=kind,
                tool=renamed,
                profiles=frozenset({FULL, SCHEDULED}),
                taints=taints,
                source=f"plugin:{self.name}",
                detail=detail,
                validate=validate,
                floor=floor,
                available=available,
                timeout=timeout,
            )
        )
        self.added.append(public)
        return public

    def add_channel(self, name: str, factory: Callable[[Any], Any], *, push: bool = True) -> str:
        """Offer a channel: a way for the owner to talk to the agent from some app.

        `factory(app)` is called once when the daemon starts and returns an object with

        * `name` (the same as here) and `async send(message)`: deliver an outbox message. Return
          normally only when the app really took it; raise `personal_agent.channels.base.
          ChannelError` when it definitely did not, anything else when the outcome is unknown.
        * optionally `async run(daemon)`: listen for the owner (it is supervised and restarted).

        Who may talk is the channel's decision: only an account the owner approved may reach
        `Ingress(app, wake=daemon.wake).owner_message(channel=name, text=..., external_id=...,
        recipient=...)`, and `app.pairing` is there to do the approving (`pa channels approve`).
        A stranger's message must never be passed on: it would reach the model.

        `push=False` says the app shows a message only when the owner opens it, so unprompted news
        prefers one that can ping them.

        提供一个渠道：主人从某个应用和 agent 说话的办法。

        `factory(app)` 在守护进程启动时调用一次，返回一个对象，它有：

        * `name`（和这里的相同）和 `async send(message)`：投递一条发件箱消息。只有应用真的收下了才正
          常返回；
        肯定没送到时抛出 `personal_agent.channels.base.ChannelError`，结果未知时抛出其他任何异常。
        * 可选的 `async run(daemon)`：监听主人（它受看管，崩溃会重启）。

        谁可以说话，由渠道决定：只有主人批准过的账号，才能到达
        `Ingress(app, wake=daemon.wake).owner_message(channel=name, text=..., external_id=..., recipient=...)`，
        `app.pairing` 就是用来做批准的（`pa channels approve`）。陌生人的消息绝不能转交：它会到达模
        型。

        `push=False` 表示这个应用只有在主人打开时才显示消息，所以主动的新闻会优先选一个能提醒到他们
        的。
        """
        if not CHANNEL_NAME.fullmatch(name):
            raise PluginError("a channel name is 2-24 lowercase letters, digits and hyphens")
        if name in RESERVED_CHANNELS:
            raise PluginError(f"{name!r} is a built-in channel name")
        if name in self._channels:
            raise PluginError(f"another plugin already provides a channel called {name!r}")
        if not callable(factory):
            raise PluginError("add_channel takes a function that builds the channel")
        self._channels[name] = ChannelSpec(name, factory, bool(push), self.name)
        self.added_channels.append(name)
        return name

    def rollback(self) -> None:
        for name in self.added:
            self._registry.unregister(name)
        self.added.clear()
        for channel in self.added_channels:
            self._channels.pop(channel, None)
        self.added_channels.clear()


@dataclass(frozen=True)
class PluginInfo:
    name: str
    status: str
    """`loaded`, `failed`, `missing` (enabled but nothing installed provides it) or `off`."""
    detail: str = ""
    tools: tuple[str, ...] = field(default_factory=tuple)
    channels: tuple[str, ...] = field(default_factory=tuple)


def installed() -> dict[str, metadata.EntryPoint]:
    """Plugins that are installed, by name, without importing any of them.

    已安装的插件，按名字列出，不导入其中任何一个。
    """
    return {ep.name: ep for ep in metadata.entry_points(group=GROUP)}


def load_plugins(
    config: PluginsConfig,
    *,
    registry: ToolRegistry,
    paths: Paths,
    entry_points: Iterable[Any] | None = None,
    channels: dict[str, ChannelSpec] | None = None,
) -> list[PluginInfo]:
    """Load the enabled plugins. Never raises: what went wrong is in the returned report.
    Channels the plugins offer are added to `channels`.

    加载启用的插件。绝不抛出异常：出了什么问题，都在返回的报告里。插件提供的渠道会加进 `channels`。
    """
    found = {
        ep.name: ep for ep in (entry_points if entry_points is not None else installed().values())
    }
    report: list[PluginInfo] = []
    for name in dict.fromkeys(config.enabled):
        if not NAME.fullmatch(name):
            report.append(
                PluginInfo(name, "failed", "plugin names are letters, digits and hyphens")
            )
            continue
        entry = found.get(name)
        if entry is None:
            report.append(
                PluginInfo(
                    name, "missing", f"no installed package provides a plugin called {name!r}"
                )
            )
            continue
        api = PluginApi(name, registry, paths, config.settings.get(name), channels)
        try:
            entry.load()(api)
        except (Exception, SystemExit) as exc:
            api.rollback()
            text = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
            log.warning("plugin %s could not be loaded: %r", name, exc)
            report.append(PluginInfo(name, "failed", f"{type(exc).__name__}: {text}"[:300]))
            continue
        report.append(PluginInfo(name, "loaded", "", tuple(api.added), tuple(api.added_channels)))
    enabled = set(config.enabled)
    report.extend(
        PluginInfo(name, "off", "installed, not listed in [plugins] enabled")
        for name in sorted(found)
        if name not in enabled
    )
    return report
