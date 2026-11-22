"""Characters that hide text from a person but not from a model.

A tool description or a web page can carry instructions the owner cannot see: "tag" characters
(U+E0000 block) that render as nothing but that language models read as plain ASCII, bidirectional
overrides that make text display in a different order than it is read, and control characters
that rewrite what a terminal shows. Review is only worth something if what the owner reviews is
what the model gets, so text from outside passes through here before either of them sees it.

对人隐藏文字、但对模型不隐藏的字符。

工具描述或网页，可以带着主人看不到的指令：显示为空白、但语言模型当作普通 ASCII 来读的“标签”字符
（U+E0000 区块），让文字按和读取顺序不同的顺序显示的双向覆盖字符，以及会改写终端显示内容的控制字符。
只有主人审阅的，就是模型拿到的，审阅才有价值，所以来自外部的文本，要先经过这里，才会被他们任何一方看
到。
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

_ALWAYS = re.compile(
    "["
    # 控制字符（不含制表符和换行），包括 ESC 和 CR
    "\x00-\x08\x0b-\x1f"  # control characters (not tab and newline), including ESC and CR
    # DEL 和 C1 控制字符（有些终端会对这些作出反应）
    "\x7f-\x9f"  # DEL and the C1 controls (some terminals act on these)
    # 阿拉伯字母标记、从左到右和从右到左的标记
    "\u061c\u200e\u200f"  # Arabic letter mark, left-to-right and right-to-left marks
    # 双向嵌入、覆盖和隔离字符
    "\u202a-\u202e\u2066-\u2069"  # bidirectional embeddings, overrides and isolates
    "\U000e0000-\U000e007f"  # tag characters: invisible ASCII / 标签字符：不可见的 ASCII
    "\U000e0100-\U000e01ef"  # supplementary variation selectors / 补充变体选择符
    "]"
)
_FORMATTING = frozenset({"Cf", "Co", "Cs", "Cn"})
"""Format (zero-width and the like), private use, surrogates, unassigned."""


def strip_invisible(text: str, *, formatting: bool = False) -> str:
    """`text` without characters that can hide or reorder it.

    Tabs and newlines stay (CRLF becomes LF; the line and paragraph separators become newlines).
    With `formatting=True` every zero-width and other format character goes as well: right for
    short descriptions that are read by the owner and the model, too blunt for prose in
    scripts that need joiners (Persian, Indic), which is why it is not the default.

    去掉了可能隐藏或重排它的字符之后的 `text`。

    制表符和换行保留（CRLF 变成 LF；行分隔符和段分隔符变成换行）。带 `formatting=True` 时，每个零宽
    字符和其他格式字符也都会去掉：对主人和模型都要读的短描述正合适，但对需要连接符的文字（波斯语、印
    度系文字）里的正文来说太粗暴，所以它不是默认值。
    """
    text = text.replace("\r\n", "\n").replace("\u2028", "\n").replace("\u2029", "\n")
    text = _ALWAYS.sub("", text)
    if formatting and not text.isascii():
        text = "".join(
            ch for ch in text if ch in "\n\t" or unicodedata.category(ch) not in _FORMATTING
        )
    return text


_LONE_SURROGATE = re.compile("[\ud800-\udfff]")


def scrub_surrogates(text: str) -> str:
    """`text` with each lone surrogate replaced by U+FFFD (the replacement character).

    A lone surrogate is a legal Python string and legal JSON (`"\\ud83d"`: half an emoji, what a
    truncated string leaves behind: webhook payloads, web pages' JSON, tool arguments from a model),
    but it cannot be written as UTF-8. It makes saving, sending or printing the text fail, so one
    such message would otherwise be a message that can never be stored: refused again on every
    retry. This is where it stops being a problem.

    把每个孤立的代理字符替换成 U+FFFD（替换字符）之后的 `text`。

    孤立的代理字符是合法的 Python 字符串，也是合法的 JSON（半个 emoji，被截断的字符串留下的东西：
    webhook 的负载、网页里的 JSON、模型给的工具参数），但它没法写成 UTF-8。它会让保存、发送或打印这
    段文字失败，所以这样的一条消息，就会变成一条永远存不下的消息：每次重试都被再次拒绝。问题到这里就
    终止了。
    """
    return text if text.isascii() else _LONE_SURROGATE.sub("\ufffd", text)


def scrub_tree(value: Any) -> Any:
    """`value` (parsed JSON, or statement parameters: strings, lists, tuples, dicts, numbers) with
    `scrub_surrogates` applied to every string, keys included. Anything else comes back as it is.

    `value`（解析出来的 JSON，或语句的参数：字符串、列表、元组、字典、数字），对每个字符串（包括键）
    都应用 `scrub_surrogates`。别的东西原样返回。
    """
    if isinstance(value, str):
        return scrub_surrogates(value)
    if isinstance(value, list):
        return [scrub_tree(item) for item in value]
    if isinstance(value, tuple):
        return tuple(scrub_tree(item) for item in value)
    if isinstance(value, dict):
        return {scrub_tree(key): scrub_tree(item) for key, item in value.items()}
    return value


def hides_text(text: str) -> bool:
    """Whether `text` contains anything `strip_invisible(text, formatting=True)` would remove.

    `text` 里有没有 `strip_invisible(text, formatting=True)` 会去掉的东西。
    """
    return strip_invisible(text, formatting=True) != text.replace("\r\n", "\n")


def clipped(text: str, limit: int) -> str:
    """`text` cut to `limit` characters, and saying so: whatever is not shown is never silently
    missing, because a person who approves what they can see is approving all of it.

    裁成 `limit` 个字符的 `text`，并且说明裁过了：没有显示出来的内容，绝不会悄无声息地缺失，因为一个
    人批准的是他看得到的，就是批准了全部。
    """
    if len(text) <= limit:
        return text
    return f"{text[:limit]} ...[+{len(text) - limit} more characters]"


LINE_BREAK_MARK = " ↵ "


def one_line(text: str) -> str:
    """`text` on a single line, each line break shown as a mark. A text that is read as one line
    cannot then start a second one that looks like something else (a fake `#3 shell: ls` under the
    real request).

    `text` 压成一行，每个换行显示成一个标记。被当作一行来读的文字，就不能再冒出第二行，看起来像别的
    东西（比如真正的请求下面，冒出一个假的 `#3 shell: ls`）。
    """
    flat = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    return LINE_BREAK_MARK.join(flat.split("\n"))


def fenced(tag: str, text: str) -> str:
    """`text` between <tag> lines, with nothing inside able to close the fence early.

    Used for notes the agent wrote itself (memory index, task files, a summary of its own
    conversation): they are data, and some of them were written after reading a web page, so they
    must not be able to step out of the block and speak as the prompt.

    `text` 夹在 <tag> 行之间，里面没有任何东西能提前把围栏关上。

    用于 agent 自己写的笔记（记忆索引、任务文件、对自己对话的摘要）：它们是数据，其中一些是读过网页
    之后写的，所以绝不能让它们跳出这个块，冒充提示词说话。
    """
    safe = re.sub(rf"(?i)</\s*{tag}", f"</ {tag}", text)
    return f"<{tag}>\n{safe}\n</{tag}>"
