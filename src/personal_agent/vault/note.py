"""Reading and writing Obsidian-style Markdown: properties, headings, `[[links]]` and `#tags`.

A note is a text file. This module never needs the file system, so it can be tested on strings.
Three rules keep it safe to run on notes other people (and other agents) wrote:

- The properties block is read with `yaml.safe_load` under a budget of nodes and depth, so a
  hostile block cannot grow when it is walked.
- Links and tags are looked for outside code blocks, code spans and `%%comments%%`, as Obsidian does.
- A note's own formatting is left alone. Only notes the product generates are re-rendered; for the
  rest, the product edits one section or appends.

读写 Obsidian 风格的 Markdown：属性、标题、`[[链接]]` 和 `#标签`。

笔记就是一个文本文件。这个模块从不需要文件系统，所以可以用字符串来测试。三条规则，让它可以安全地用在
别人（以及别的 agent）写的笔记上：

- 属性块用 `yaml.safe_load` 读取，有节点数和深度的预算，所以一个恶意的块在被遍历时没法膨胀。
- 链接和标签只在代码块、代码片段和 `%%注释%%` 之外查找，和 Obsidian 一样。
- 笔记自己的格式保持不动。只有产品生成的笔记才会重新渲染；其余的，产品只编辑某一节，或者追加。
"""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
from dataclasses import dataclass
from typing import Any

import yaml

MAX_FRONT_CHARS = 8_000
MAX_FRONT_NODES = 2_000
MAX_FRONT_DEPTH = 6
_FRONT_LINES = 200


@dataclass(frozen=True)
class Parsed:
    front: dict[str, Any]
    """The note's properties (empty when there are none or they cannot be read)."""
    front_raw: str | None
    """The properties block exactly as written, without the `---` lines."""
    front_error: str | None
    body: str


class _Budget:
    def __init__(self) -> None:
        self.nodes = 0


def _plain(value: Any, budget: _Budget, depth: int = 0) -> Any:
    budget.nodes += 1
    if budget.nodes > MAX_FRONT_NODES or depth > MAX_FRONT_DEPTH:
        raise ValueError("too much nesting")
    if isinstance(value, dt.datetime | dt.date):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _plain(v, budget, depth + 1) for k, v in value.items()}
    if isinstance(value, list | tuple | set):
        return [_plain(v, budget, depth + 1) for v in value]
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return str(value)


def split_front(text: str) -> tuple[str | None, str]:
    """`(properties block or None, the rest)`. The block must open on the very first line.

    `(属性块或 None, 其余部分)`。属性块必须在第一行就打开。
    """
    if text.startswith("\ufeff"):
        text = text[1:]
    first, _, rest = text.partition("\n")
    if first.rstrip() != "---":
        return None, text
    lines = rest.split("\n")
    for index, line in enumerate(lines[:_FRONT_LINES]):
        if line.rstrip() in ("---", "..."):
            raw = "\n".join(lines[:index]).rstrip("\r")
            body = "\n".join(lines[index + 1 :])
            return raw, body
    return None, text


def parse(text: str) -> Parsed:
    raw, body = split_front(text)
    front: dict[str, Any] = {}
    error: str | None = None
    if raw is not None:
        if len(raw) > MAX_FRONT_CHARS:
            error = "属性区太长，没有读取"
        elif raw.strip():
            try:
                data = yaml.safe_load(raw)
                if data is None:
                    data = {}
                if isinstance(data, dict):
                    front = _plain(data, _Budget())
                else:
                    error = "属性区不是「名称: 值」的格式"
            except (yaml.YAMLError, ValueError, RecursionError):
                error = "属性区读不懂"
    return Parsed(front, raw, error, body)


class _Properties(yaml.SafeDumper):
    """Properties the way Obsidian shows them: one `key: value` to a line (never `{key: value}`),
    short lists of words on one line.

    属性按 Obsidian 显示的方式：每行一个 `key: value`（绝不是 `{key: value}`），短的词列表写在一行里。
    """


def _one_per_line(dumper: yaml.SafeDumper, data: dict[Any, Any]) -> yaml.MappingNode:
    return dumper.represent_mapping("tag:yaml.org,2002:map", data, flow_style=False)


_Properties.add_representer(dict, _one_per_line)


def render(front: dict[str, Any], body: str) -> str:
    """A note from properties and text. Keys keep their order; lists of words stay on one line.

    由属性和正文组成的一条笔记。键保持它们的顺序；词列表保持在一行里。
    """
    if not front:
        return body
    block = yaml.dump(
        front,
        Dumper=_Properties,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=None,
        width=1_000,
    ).rstrip("\n")
    return f"---\n{block}\n---\n{body.lstrip(chr(10))}"


def truthy(value: Any) -> bool:
    """A property that means yes: `true`, `yes`, `1`, `是`, or a real boolean."""
    if isinstance(value, str):
        return value.strip().casefold() in {"true", "yes", "1", "是"}
    return bool(value)


_PRIVATE_LINE = re.compile(
    r"^[ \t]*private[ \t]*:[ \t]*[\"']?(?:true|yes|on|1|是)[\"']?[ \t]*(?:#.*)?$", re.I | re.M
)


def declares_private(parsed: Parsed) -> bool:
    """Whether the note's properties mark it private. When the properties cannot be read (a typo
    in another line, a colon in a title), a line that says `private: true` still counts: a slip
    elsewhere in the block must not open the note up.

    这条笔记的属性是否把它标成私有。属性读不出来时（另一行里有笔误、标题里有冒号），一行写着
    `private: true` 的内容仍然算数：块里别处的一个失误，不能让这条笔记被公开。
    """
    if truthy(parsed.front.get("private")):
        return True
    return bool(parsed.front_error and parsed.front_raw and _PRIVATE_LINE.search(parsed.front_raw))


def as_list(value: Any) -> list[str]:
    """A property that may be a list or one string ("a, b") as a list of words.

    一个可能是列表、也可能是一个字符串（"a, b"）的属性，转成词的列表。
    """
    if value is None:
        return []
    if isinstance(value, list):
        found = [
            str(v).strip() for v in value if isinstance(v, str | int | float) and str(v).strip()
        ]
    elif isinstance(value, str):
        found = [part.strip() for part in re.split(r"[,\n]", value) if part.strip()]
    else:
        found = []
    return found


# ---- code-aware scanning -------------------------------------------------------------
# ---- 识别代码的扫描 ----
_FENCE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")
# A code span opens at the start of a run of backticks and closes at a run of the same length.
# Without the first `(?<!`)` a long run was tried again from every one of its backticks, which
# made a line of 60 000 backticks take minutes.
# 代码片段在一串反引号的开头打开，在同样长度的一串反引号处关闭。没有最前面的 `(?<!`)`，一长串反引号
# 会从其中每一个反引号处重新试一遍，那会让一行 60 000 个反引号的内容花上几分钟。
_INLINE_CODE = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")
_COMMENT = re.compile(r"%%.*?%%", re.S)


def _blank(match: re.Match[str]) -> str:
    return re.sub(r"[^\n]", " ", match.group(0))


def mask_code(body: str, *, spans: bool = True) -> str:
    """The text with code blocks, code spans and `%%comments%%` replaced by spaces, so that what
    is looked for (links, tags) is not found inside them. Positions and line numbers stay.

    `spans=False` leaves the code spans in place: a heading's own words can hold one.

    把代码块、代码片段和 `%%注释%%` 换成空格之后的文本，这样要找的东西（链接、标签）就不会在它们里面
    被找到。位置和行号保持不变。

    `spans=False` 会保留代码片段：标题自己的字里可以有一个。
    """
    out: list[str] = []
    fence: str | None = None
    for line in body.split("\n"):
        marker = _FENCE.match(line)
        if fence is None:
            if marker:
                fence = marker.group(1)
                out.append(" " * len(line))
            else:
                out.append(line)
        else:
            out.append(" " * len(line))
            if marker and marker.group(1)[0] == fence[0] and len(marker.group(1)) >= len(fence):
                fence = None
    text = "\n".join(out)
    text = _COMMENT.sub(_blank, text)
    return _INLINE_CODE.sub(_blank, text) if spans else text


@dataclass(frozen=True)
class Heading:
    level: int
    text: str
    line: int
    """Line number inside the body, from 0."""


_ATX_OPEN = re.compile(r"(#{1,6})[ \t]+")


def _atx(line: str) -> tuple[int, str] | None:
    """`(level, text)` of a heading line such as `## 标题 ##`, else None.

    The text is cut by hand: one regular expression for "the text, then optional spaces and
    closing hashes" has to try every way of splitting a long line, and takes minutes on a line of
    a few thousand spaces."""
    opened = _ATX_OPEN.match(line)
    if opened is None:
        return None
    text = line[opened.end() :].rstrip()
    bare = text.rstrip("#")
    if bare != text and (not bare or bare[-1] in " \t"):
        # 结尾的一串井号；紧贴着最后一个词的 # 属于标题的内容
        text = bare.rstrip()  # a closing run of hashes; a # glued to the last word is part of it
    return (len(opened.group(1)), text) if text else None


def headings(body: str) -> list[Heading]:
    found = []
    # Code blocks and comments hide headings, but a code span does not: it is part of the heading's
    # text, and a heading made of nothing else (`## `config.toml``) is still a heading.
    # 代码块和注释会隐藏标题，但代码片段不会：它是标题文字的一部分，一个只由它构成的标题（`## `
    # config.toml``）仍然是标题。
    for number, line in enumerate(mask_code(body, spans=False).split("\n")):
        parts = _atx(line)
        if parts:
            found.append(Heading(parts[0], parts[1], number))
    return found


@dataclass(frozen=True)
class Link:
    target: str
    """What stands before `#` and `|`: a note name, or a path without `.md`."""
    heading: str
    alias: str
    embed: bool


_WIKILINK = re.compile(r"(!?)\[\[([^\[\]|#^\n]+?)(?:#([^\[\]|\n]*?))?(?:\|([^\[\]\n]*?))?\]\]")


def links(parsed: Parsed) -> list[Link]:
    """Every `[[link]]` and `![[embed]]`, in order, properties included (Obsidian counts them).

    每一个 `[[链接]]` 和 `![[嵌入]]`，按顺序，包括属性里的（Obsidian 会计入它们）。
    """
    sources = [mask_code(parsed.body)]
    if parsed.front_raw:
        sources.append(parsed.front_raw)
    found = []
    for source in sources:
        for match in _WIKILINK.finditer(source):
            target = unicodedata.normalize("NFC", match.group(2).strip())
            if target:
                found.append(
                    Link(
                        target,
                        (match.group(3) or "").strip(),
                        (match.group(4) or "").strip(),
                        bool(match.group(1)),
                    )
                )
    return found


_TAG = re.compile(r"(?:(?<=^)|(?<=[\s(\[{,;，；。（]))#([\w/\-]+)", re.M)


def inline_tags(body: str) -> list[str]:
    found: list[str] = []
    for match in _TAG.finditer(mask_code(body)):
        tag = match.group(1).strip("/-")
        if tag and not tag.isdigit() and tag not in found:
            found.append(tag)
    return found


def tags_of(parsed: Parsed) -> list[str]:
    found = []
    for raw in as_list(parsed.front.get("tags")) + as_list(parsed.front.get("tag")):
        tag = raw.lstrip("#").strip()
        if tag and tag not in found:
            found.append(tag)
    for tag in inline_tags(parsed.body):
        if tag not in found:
            found.append(tag)
    return found


# ---- names ---------------------------------------------------------------------------
_BAD_NAME = re.compile(r'[\\/:*?"<>|#^\[\]\x00-\x1f\x7f]')


def slugify(text: str, *, limit: int = 40) -> str:
    """A file-name-friendly version of a title that keeps Chinese as it is.

    一个标题的、适合做文件名的版本，中文保持原样。
    """
    text = unicodedata.normalize("NFC", text)
    text = _BAD_NAME.sub(" ", text)
    text = re.sub(r"\s+", "-", text.strip())
    text = text.strip("-.")
    if len(text) > limit:
        text = text[:limit].rstrip("-.")
    return text or "笔记"


def title_of(parsed: Parsed, stem: str) -> str:
    title = parsed.front.get("title")
    if isinstance(title, str) and title.strip():
        return title.strip()[:200]
    for heading in headings(parsed.body):
        if heading.level == 1:
            return _plain_text(heading.text)[:200]
    return stem


# Neither pattern lets a text run over another `[`, so an unclosed one costs only the way to the
# next, not the way to the end of the line.
# 两个模式都不让一段文字越过另一个 `[`，所以一个没闭合的，只会花到下一个的代价，而不是到行尾的代价。
_MD_LINK = re.compile(r"\[([^\[\]\n]*)\]\([^)\n]*\)")
_WIKI_SHOWN = re.compile(r"\[\[(?:[^\[\]|\n]*\|)?([^\[\]\n]*)\]\]")
_PLAIN_CHARS = 4_000


def _plain_text(text: str) -> str:
    text = _WIKI_SHOWN.sub(r"\1", text[:_PLAIN_CHARS])
    text = _MD_LINK.sub(r"\1", text)
    text = re.sub(r"[*_`~]+", "", text)
    return re.sub(r"\s+", " ", text).strip()


def summary_of(parsed: Parsed, *, chars: int = 80) -> str:
    for key in ("summary", "description"):
        value = parsed.front.get(key)
        if isinstance(value, str) and value.strip():
            return _plain_text(value)[:chars]
    in_fence = False
    for line in parsed.body.split("\n"):
        stripped = line.strip()
        if _FENCE.match(line):
            in_fence = not in_fence
            continue
        if in_fence or not stripped:
            continue
        if stripped.startswith(("#", ">", "|", "---", "***", "<!--", "%%")):
            continue
        text = re.sub(r"^([-*+]|\d+[.)])\s+(\[[ xX]\]\s+)?", "", stripped)
        text = _plain_text(text)
        if text:
            return text if len(text) <= chars else text[: chars - 1] + "…"
    return ""


# ---- sections ------------------------------------------------------------------------
def _section_bounds(body: str, heading: str) -> tuple[int, int, int] | None:
    """`(first line, line after the last, level)` of the section under `heading`.

    `heading` 下面那一节的 `(第一行, 最后一行之后的那一行, 层级)`。
    """
    wanted = _plain_text(heading).casefold()
    lines = body.split("\n")
    marks = headings(body)
    for index, mark in enumerate(marks):
        if _plain_text(mark.text).casefold() != wanted:
            continue
        end = len(lines)
        for later in marks[index + 1 :]:
            if later.level <= mark.level:
                end = later.line
                break
        return mark.line, end, mark.level
    return None


def has_section(body: str, heading: str) -> bool:
    return _section_bounds(body, heading) is not None


def read_section(body: str, heading: str) -> str | None:
    bounds = _section_bounds(body, heading)
    if bounds is None:
        return None
    start, end, _ = bounds
    return "\n".join(body.split("\n")[start + 1 : end]).strip("\n")


def replace_section(body: str, heading: str, content: str, *, level: int = 2) -> str:
    """The section's text replaced (its heading kept); added at the end when there is none.

    这一节的文本被替换（标题保留）；没有这一节时，添加到末尾。
    """
    content = content.strip("\n")
    lines = body.split("\n")
    bounds = _section_bounds(body, heading)
    if bounds is None:
        head = "#" * level + " " + heading
        tail = body.rstrip("\n")
        sep = "\n\n" if tail else ""
        return f"{tail}{sep}{head}\n\n{content}\n" if content else f"{tail}{sep}{head}\n"
    start, end, _ = bounds
    new = [lines[start], "", *content.split("\n"), ""] if content else [lines[start], ""]
    return "\n".join([*lines[:start], *new, *lines[end:]]).rstrip("\n") + "\n"


def append_section(body: str, heading: str, content: str, *, level: int = 2) -> str:
    """`content` added at the end of the section; the section is created when it is missing.

    `content` 添加到这一节的末尾；这一节不存在时就创建它。
    """
    content = content.strip("\n")
    bounds = _section_bounds(body, heading)
    if bounds is None:
        return replace_section(body, heading, content, level=level)
    lines = body.split("\n")
    start, end, _ = bounds
    existing = "\n".join(lines[start + 1 : end]).strip("\n")
    merged = f"{existing}\n{content}" if existing else content
    return replace_section(body, heading, merged, level=level)
