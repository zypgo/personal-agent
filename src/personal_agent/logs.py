"""Logging: a private rotating file, with secrets scrubbed from every line (tracebacks included).

Interactive commands keep the terminal clean (the user sees friendly messages instead); the
long-running service also logs to the console so `pa service logs` and launchd capture it.

日志：一个私有的、会轮转的文件，每一行都清洗掉秘密（包括 traceback）。

交互式命令保持终端干净（用户看到的是友好的消息）；长期运行的服务还会往控制台写日志，这样
`pa service logs` 和 launchd 能捕获到。
"""

from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path

from personal_agent.paths import Paths
from personal_agent.security.redact import known_secret_values, redact

LOGGER_NAME = "personal_agent"
_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
OWN_LOG = "pa.log"
"""The agent's own log. It rotates itself; the other files in the log directory do not."""
CAP_BYTES = 5_000_000
"""A log that nothing rotates is cut back once it is longer than this."""
KEEP_BYTES = 1_000_000
"""... to about this much of its end."""


class RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record), known_secret_values(os.environ))


def setup_logging(paths: Paths, *, console: bool = False, level: int = logging.INFO) -> None:
    """Idempotent: calling it again only adds a console handler if one is now wanted.

    幂等：再调用一次，只会在现在需要时加一个控制台处理器。
    """
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level)
    logger.propagate = False
    for noisy in ("httpx", "httpcore"):
        # At INFO, httpx logs every request address, and a Telegram address carries the bot token.
        # INFO 级别时，httpx 会记录每个请求的地址，而 Telegram 的地址里带着机器人的 token。
        logging.getLogger(noisy).setLevel(logging.WARNING)
    formatter = RedactingFormatter(_FORMAT)
    if not any(isinstance(h, RotatingFileHandler) for h in logger.handlers):
        paths.logs_dir.mkdir(parents=True, exist_ok=True)
        log_file = paths.logs_dir / OWN_LOG
        handler = RotatingFileHandler(log_file, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
        handler.setFormatter(formatter)
        logger.addHandler(handler)
        try:
            log_file.chmod(0o600)
        except OSError:
            pass
    if console and not any(type(h) is logging.StreamHandler for h in logger.handlers):
        stream = logging.StreamHandler()
        stream.setFormatter(formatter)
        logger.addHandler(stream)


def trim_logs(paths: Paths, *, cap: int = CAP_BYTES, keep: int = KEEP_BYTES) -> dict[str, int]:
    """Cut every log that nothing rotates back to its end, and say how much was dropped, by file.

    Those are what launchd keeps of the service's output (the same lines as `pa.log`, which would
    otherwise be the only one of the two with a limit) and what each MCP server says on its error
    stream. An agent that is meant to run for months must not fill the disk with them.

    把每个没有别的东西在轮转的日志，裁回到它的末尾，并按文件说明丢掉了多少。

    这些是 launchd 保留的服务输出（和 `pa.log` 是同样的行，否则两者里只有它没有上限），以及每个 MCP
    服务器在错误流上说的话。一个打算运行好几个月的 agent，不能让它们把磁盘填满。
    """
    dropped: dict[str, int] = {}
    for path in sorted(paths.logs_dir.glob("*.log")):
        if path.name != OWN_LOG:
            lost = trim(path, cap=cap, keep=keep)
            if lost:
                dropped[path.name] = lost
    return dropped


def trim(path: Path, *, cap: int, keep: int) -> int:
    """`path` cut to roughly its last `keep` bytes, from the start of a line, if it is longer than
    `cap`; the number of bytes dropped.

    Done in the file itself: whatever is writing to it (launchd, an MCP server) holds it open for
    appending, and keeps appending to this file, which a rename or a new file would not be.

    如果 `path` 比 `cap` 长，就把它裁到大约最后 `keep` 个字节，从一行的开头算起；返回丢掉的字节数。

    就在文件本身里做：正在往里写的东西（launchd、MCP 服务器）以追加方式一直开着它，并且会继续往这个
    文件里追加，而改名或换一个新文件，就做不到这一点。
    """
    try:
        size = path.stat().st_size
        if size <= cap:
            return 0
        with path.open("r+b") as handle:
            handle.seek(size - keep)
            tail = handle.read()
            if b"\n" in tail:
                tail = tail.split(b"\n", 1)[1]
            handle.seek(0)
            handle.write(tail)
            handle.truncate()
        return size - len(tail)
    except OSError:
        # 现在裁不了的日志，以后再试；这不算失败
        return 0  # a log that cannot be trimmed now is tried again later; it is not a failure
