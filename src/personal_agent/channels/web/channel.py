"""The web page as a channel: a server the daemon runs, and a place the agent's messages go.

Delivery here means something different from a chat app's. The page does not receive messages; it
reads the owner's history (the `transcript` table), and the dispatcher writes a message there the
moment `send` returns. So `send` has nothing to do and nothing that can fail: what it confirms is
that the message is where the page will show it, whether or not a browser happens to be open.

That is also why this channel is "pull only" (see `PULL_ONLY`): a message waits until the owner
opens the page, nothing taps their shoulder. Unprompted news therefore prefers a chat app that can.

作为渠道的网页：一个由守护进程运行的服务器，也是 agent 消息的去处。

这里的“投递”和聊天应用的意思不一样。页面不接收消息；它读主人的历史（`transcript` 表），分发器在
`send` 返回的那一刻，就把消息写到那里。所以 `send` 没有事可做，也没有会失败的地方：它确认的是消息已
经在页面会显示它的地方，不管此刻有没有浏览器开着。

这也是这个渠道是“只能拉取”的原因（见 `PULL_ONLY`）：消息一直等到主人打开页面，没有东西会去拍他的肩膀。
所以主动的消息，会优先选一个能做到这一点的聊天应用。
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from personal_agent.channels.base import ChannelCapabilities
from personal_agent.channels.http import HttpListener
from personal_agent.channels.ingress import Ingress
from personal_agent.channels.web.api import build_web_app
from personal_agent.channels.web.security import allowed_hosts, allowed_origins
from personal_agent.core.outbox import OutMessage

if TYPE_CHECKING:
    from personal_agent.app import App
    from personal_agent.daemon import Daemon

log = logging.getLogger(__name__)


class WebChannel:
    name = "web"
    capabilities = ChannelCapabilities(
        markdown=True,
        images_in=True,
        audio_in=True,
        documents_out=True,
        approval_buttons=True,
        streaming=True,
    )

    def __init__(self, app: App, *, host: str | None = None, port: int | None = None) -> None:
        self.app = app
        cfg = app.config.web
        self.host = host or cfg.host
        self.port = cfg.port if port is None else port
        self.listener: HttpListener | None = None

    async def send(self, message: OutMessage) -> None:
        """Nothing to deliver: the dispatcher records the message in the transcript, which is what
        the page shows. Returning means it is there.

        没有要投递的东西：分发器把消息记进对话记录，那就是页面显示的内容。返回，就说明它已经在那里了。
        """

    async def run(self, daemon: Daemon) -> None:
        """Serve the page until the daemon stops. Called under supervision (restarted on a crash).

        提供页面服务，直到守护进程停止。在看管之下被调用（崩溃后会重启）。
        """
        app, cfg = self.app, self.app.config.web
        stop = asyncio.Event()
        listener = HttpListener(
            name="web",
            host=self.host,
            port=self.port,
            stopping=stop,
            # 唤醒每一个打开的流
            on_stop=lambda: app.live.publish({"type": "stop"}),  # wakes every open stream
        )
        self.listener = listener
        try:
            # 端口被占用，在这里就报告，先于其他任何事
            port = listener.bind()  # a taken port is reported here, before anything else
            asgi = build_web_app(
                app,
                Ingress(app, wake=daemon.wake),
                hosts=allowed_hosts(self.host, cfg.public_url, cfg.allowed_hosts),
                origins=allowed_origins(self.host, port, cfg.public_url, cfg.allowed_hosts),
                stop=stop,
                secure=bool(cfg.public_url and cfg.public_url.startswith("https://")),
                wake=daemon.wake,
            )
            log.info("web page at %s (listening on %s:%s)", app.config.web.address, self.host, port)
            await listener.serve(asgi)
        finally:
            listener.close()
            self.listener = None
