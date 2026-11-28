"""Bounded, local-only article extraction behind the existing safe HTML formatter.

Trafilatura selects article content; our formatter keeps the established URL and image rules.
Neither adapter fetches URLs. Download limits, DNS checks and redirects belong to the egress
gate. The basic reader remains the fallback for fragments, very large pages and parser failures.

有界的、仅在本地的文章提取，建在现有的安全 HTML 格式化器后面。

Trafilatura 选出文章内容；我们的格式化器保持已经确立的 URL 和图片规则。两个适配器都不抓取 URL。下载
限制、DNS 检查和重定向，属于出口关卡。对于片段、特别大的页面和解析器失败，基础读取器仍然是兜底。
"""

from __future__ import annotations

import logging
import re
import sys
from configparser import ConfigParser
from threading import BoundedSemaphore
from typing import Any, Literal

from personal_agent.tools.htmltext import html_to_text

Extractor = Literal["auto", "basic", "trafilatura"]
MAX_ARTICLE_CHARS = 512_000
MAX_ARTICLE_TAGS = 5_000
MIN_ARTICLE_CHARS = 120
AUTO_MIN_HTML_CHARS = 4_096
TABLE_SPAN = re.compile(r"\b(?:rowspan|colspan)\s*=", re.IGNORECASE)
_slots = BoundedSemaphore(2)
log = logging.getLogger(__name__)
# Upstream DEBUG messages can contain whole paragraphs, and even warning/error messages can
# echo malformed input. Keep that branch out of application/root handlers at every log level.
# Do not temporarily change levels per request: extraction runs concurrently across spaces.
# 上游的 DEBUG 消息可能包含整段文字，连 warning 和 error 消息，也可能回显格式错误的输入。在任何日志
# 级别下，都不要让这一支流进应用或根处理器。不要为每个请求临时改级别：提取是跨空间并发运行的。
_upstream_log = logging.getLogger("trafilatura")
_upstream_log.addHandler(logging.NullHandler())
_upstream_log.propagate = False
_PARSER_LOG_ROOTS = {"trafilatura", "htmldate", "courlan", "justext", "charset_normalizer"}


def _silence_parser_logs() -> None:
    # Disable at the source too: instrumentation may install a handler directly on a child
    # logger, bypassing its parent's propagation setting. These libraries are used only for
    # private parsing here. Keep this setting stable across overlapping calls, never restore it.
    # 在源头也关掉：插桩可能直接在子日志器上装一个处理器，绕过它父级的传播设置。这些库在这里只用于私
    # 有解析。让这个设置在重叠的调用之间保持稳定，绝不还原。
    for name in tuple(logging.Logger.manager.loggerDict):
        if name.partition(".")[0] in _PARSER_LOG_ROOTS:
            logging.getLogger(name).disabled = True


def _load() -> None:
    """Import the article library now, before `_silence_parser_logs` looks for its loggers: they
    only exist once the modules that create them have been imported.

    现在就导入文章库，赶在 `_silence_parser_logs` 去找它的日志器之前：创建日志器的模块被导入之后，它
    们才存在。
    """
    import trafilatura
    import trafilatura.meta
    import trafilatura.settings  # noqa: F401


def extract(*args: Any, **kwargs: Any) -> Any:
    """Trafilatura's `extract`, with the library imported by the first page that needs it. With the
    parsers it pulls in (HTML, dates, language data) it is about a tenth of the server's memory,
    and most days not one page needs it.

    Trafilatura 的 `extract`，库由第一个需要它的页面导入。连同它带进来的解析器（HTML、日期、语言数
    据），它大约占服务器内存的十分之一，而大多数日子里，没有一个页面需要它。
    """
    from trafilatura import extract as upstream

    return upstream(*args, **kwargs)


def reset_caches() -> None:
    """Clear the library's caches, if it has been loaded at all: there is nothing to clear
    otherwise, and the clean-up must never be what imports it.

    清掉库的缓存，如果它被加载过的话：否则没有什么可清的，而且清理动作绝不能是导入它的那一步。
    """
    meta = sys.modules.get("trafilatura.meta")
    if meta is not None:
        meta.reset_caches()


def _settings() -> ConfigParser:
    """Each extraction gets its own options; no cross-space mutable cache or configuration.

    每次提取有自己的选项；没有跨空间的可变缓存或配置。
    """
    from trafilatura.settings import DEFAULT_CONFIG

    config = ConfigParser()
    config.read_dict({"DEFAULT": dict(DEFAULT_CONFIG.defaults())})
    config.set("DEFAULT", "MAX_FILE_SIZE", str(MAX_ARTICLE_CHARS * 4))
    config.set("DEFAULT", "MAX_TREE_SIZE", str(MAX_ARTICLE_TAGS))
    return config


def extract_html(html: str, base_url: str = "", *, backend: Extractor = "auto") -> str:
    """Read already-downloaded HTML without a network request or shared deduplication state.

    Use the linear basic reader for oversized/markup-heavy input. A bounded number of article
    parsers may run concurrently, including ones whose async caller has already been cancelled.
    Failures never log page content, URLs or exception messages, which may contain credentials.

    读取已经下载好的 HTML，不发网络请求，也不共享去重状态。

    对过大的、标记很多的输入，用线性的基础读取器。可以并发运行有限数量的文章解析器，包括那些异步调用
    方已经被取消的。失败时绝不记录页面内容、URL 或异常消息，因为它们可能含有凭据。
    """
    if backend not in ("auto", "basic", "trafilatura"):
        raise ValueError("Unknown HTML extractor")
    basic = html_to_text(html, base_url)
    if (
        backend == "basic"
        or len(html) > MAX_ARTICLE_CHARS
        or html.count("<") > MAX_ARTICLE_TAGS
        # Article heuristics may turn preformatted code into quotations. Keep the proven
        # whitespace-preserving path for source listings instead of damaging runnable examples.
        # 文章启发式可能把预格式化的代码变成引文。对源码清单，保留已经验证过的、保持空白的路径，而不
        # 是破坏可运行的示例。
        or "<pre" in html.lower()
        # A small source table can expand to millions of internal cells before upstream's
        # tree-size check. The basic formatter does not expand spans or allocate that grid.
        # 一个小的源表格，在上游检查树大小之前，就可能扩展成几百万个内部单元格。基础格式化器不展开跨
        # 行跨列，也不分配那张网格。
        or TABLE_SPAN.search(html) is not None
        or (backend == "auto" and len(html) < AUTO_MIN_HTML_CHARS)
    ):
        return basic
    if not _slots.acquire(blocking=False):
        return basic
    try:
        _load()
        _silence_parser_logs()
        selected = extract(
            html,
            # Relative URLs are resolved later by our formatter. The article library never
            # receives the source URL (which can contain query credentials) for its own logs.
            # 相对 URL 之后由我们的格式化器解析。文章库从不接收源 URL（它可能含有查询串里的凭据），
            # 供它自己的日志使用。
            url=None,
            output_format="html",
            include_comments=False,
            include_tables=True,
            include_formatting=True,
            include_links=True,
            include_images=False,
            with_metadata=False,
            deduplicate=False,
            config=_settings(),
        )
        if not isinstance(selected, str) or not selected or len(selected) > MAX_ARTICLE_CHARS * 4:
            return basic
        # Formatting and permitted link schemes remain identical to the basic reader. Never
        # feed library-generated HTML directly to a browser or render external images.
        # 格式和允许的链接协议，与基础读取器保持一致。绝不把库生成的 HTML 直接交给浏览器，也不渲染外
        # 部图片。
        text = html_to_text(selected, base_url).strip()
        if len(text) < MIN_ARTICLE_CHARS:
            return basic
        title, separator, _ = basic.partition("\n\n")
        return f"{title}\n\n{text}" if separator and title.startswith("Title: ") else text
    except Exception:
        log.debug("Article extraction failed; using the basic reader")
        return basic
    finally:
        try:
            # deduplicate=False disables article deduplication but upstream pure-function LRUs
            # still retain text. The official reset hook clears its own and dependency caches;
            # the last concurrent extraction also clears any entries left by earlier work.
            # deduplicate=False 会关掉文章去重，但上游的纯函数 LRU 仍然保留文本。官方的重置钩子会清
            # 掉它自己和依赖的缓存；最后一次并发的提取，也会清掉更早的工作留下的任何条目。
            reset_caches()
        finally:
            _slots.release()
