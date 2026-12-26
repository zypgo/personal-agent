"""Turning what an MCP server says into what the model is shown, and back.

Everything here is text the server wrote, so it is shortened, stripped of control characters and
(for results) fenced as outside content by the caller. Nothing is trusted because the server
asserts it.

把 MCP 服务器说的话，变成展示给模型看的内容，以及反过来。

这里的一切都是服务器写的文字，所以要缩短、去掉控制字符，（对结果来说）由调用方围起来当外部内容。没有
任何东西，会因为服务器自己这么断言就被信任。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator
from copy import deepcopy
from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import Any

from personal_agent.security.sanitize import strip_invisible

MAX_TOOL_NAME = 64
"""OpenAI function names are at most 64 characters of letters, digits, underscore and hyphen."""
DESCRIPTION_CHARS = 1_200
SCHEMA_DESCRIPTION_CHARS = 400
_NOT_NAME = re.compile(r"[^A-Za-z0-9_-]")


def safe_part(text: str) -> str:
    return _NOT_NAME.sub("_", text) or "_"


def public_name(server: str, tool: str, taken: set[str]) -> str:
    """`mcp__<server>__<tool>`: unique, within the 64-character limit, only legal characters.

    `mcp__<server>__<tool>`：唯一，不超过 64 个字符的限制，只用合法的字符。
    """
    name = f"mcp__{server}__{safe_part(tool)}"
    needs_suffix = len(name) > MAX_TOOL_NAME or name in taken or safe_part(tool) != tool
    if not needs_suffix:
        return name
    # A hash of the real name keeps two tools that clean up to the same text apart, and keeps
    # a name stable between runs (approvals and rules refer to it).
    # 真名的哈希，让清理之后变成同一段文本的两个工具能区分开，也让名字在各次运行之间保持稳定（审批和
    # 规则都按它来引用）。
    digest = hashlib.sha256(f"{server}\0{tool}".encode()).hexdigest()[:8]
    stem = name[: MAX_TOOL_NAME - 9].rstrip("_-")
    return f"{stem}_{digest}"


def clean_text(text: str, limit: int) -> str:
    """Server text the model will read as a description: nothing the owner cannot see.

    模型会当作描述来读的服务器文本：没有任何主人看不到的东西。
    """
    text = strip_invisible(text or "", formatting=True).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def describe(tool_description: str | None, title: str | None) -> str:
    text = clean_text(tool_description or "", DESCRIPTION_CHARS)
    if not text and title:
        text = clean_text(title, 200)
    return text or "(this tool has no description)"


class UnsupportedSchema(ValueError):
    """A tool definition that cannot be represented within the local schema budget."""


def _schema_target(root: dict[str, Any], ref: object) -> dict[str, Any] | bool:
    """Resolve local JSON pointers only. Never hand unknown URIs to a resolver."""
    if not isinstance(ref, str) or not ref.startswith("#/") or "%" in ref:
        raise UnsupportedSchema("only local JSON pointers are supported")
    target: Any = root
    for raw in ref[2:].split("/"):
        if re.search(r"~(?![01])", raw):
            raise UnsupportedSchema("invalid JSON pointer")
        key = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(target, dict) and key in target:
            target = target[key]
        elif (
            isinstance(target, list)
            and re.fullmatch(r"0|[1-9][0-9]{0,5}", key)
            and int(key) < len(target)
        ):
            target = target[int(key)]
        else:
            raise UnsupportedSchema("unresolved schema pointer")
    if not isinstance(target, dict | bool):
        raise UnsupportedSchema("invalid schema target")
    return target


def _children(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Walk schema locations only. Never interpret const, enum, default or examples as schemas."""
    for key, value in node.items():
        if key in (
            "properties",
            "patternProperties",
            "dependentSchemas",
            "dependencies",
            "$defs",
            "definitions",
        ):
            if isinstance(value, dict):
                yield from (item for item in value.values() if isinstance(item, dict))
        elif key in ("allOf", "oneOf", "anyOf", "prefixItems", "items") and isinstance(value, list):
            yield from (item for item in value if isinstance(item, dict))
        elif key in (
            "not",
            "if",
            "then",
            "else",
            "additionalItems",
            "additionalProperties",
            "unevaluatedItems",
            "unevaluatedProperties",
            "items",
            "contains",
            "propertyNames",
            "contentSchema",
        ) and isinstance(value, dict):
            yield value


def check_schema(schema: dict[str, Any]) -> None:
    """Limit document size and reference expansion before handing anything to an SDK."""
    if not isinstance(schema, dict):
        raise UnsupportedSchema("invalid schema")
    budget = 4096

    def bound(value: Any, depth: int) -> None:
        nonlocal budget
        budget -= 1
        if depth > 32 or budget < 0:
            raise UnsupportedSchema("schema exceeds the complexity limit")
        if isinstance(value, dict | list):
            for child in value.values() if isinstance(value, dict) else value:
                bound(child, depth + 1)

    bound(schema, 0)
    if len(json.dumps(schema, ensure_ascii=False, allow_nan=False).encode()) > 131072:
        raise UnsupportedSchema("schema is too large")
    expansion = 4096

    def visit(node: dict[str, Any], depth: int) -> None:
        nonlocal expansion
        expansion -= 1
        if depth > 32 or expansion < 0:
            raise UnsupportedSchema("schema reference expansion exceeds the limit")
        if "$dynamicRef" in node or "$recursiveRef" in node:
            raise UnsupportedSchema("dynamic references are unsupported")
        if depth and ("$id" in node or "$schema" in node or "id" in node):
            raise UnsupportedSchema("nested schema scopes are unsupported")
        if "$ref" in node:
            target = _schema_target(schema, node["$ref"])
            if isinstance(target, dict):
                visit(target, depth + 1)
        for key in ("allOf", "anyOf", "oneOf"):
            if isinstance(node.get(key), list) and len(node[key]) > 32:
                raise UnsupportedSchema("too many schema alternatives")
        for child in _children(node):
            visit(child, depth + 1)

    visit(schema, 0)
    # The MCP SDK already depends on jsonschema. Resolve only a bundled
    # metaschema. Do not look up an unknown dialect or retrieve a remote URI.
    from jsonschema.validators import Draft202012Validator, validator_for  # type: ignore[import-untyped]

    try:
        validator = (
            validator_for(schema, default=None) if "$schema" in schema else Draft202012Validator
        )
        if validator is None:
            raise UnsupportedSchema("unknown schema dialect")
        validator.check_schema(schema)
    except Exception:
        raise UnsupportedSchema("invalid or unsupported schema") from None


def _shorten_schema_text(schema: dict[str, Any]) -> None:
    if isinstance(schema.get("description"), str):
        schema["description"] = clean_text(schema["description"], SCHEMA_DESCRIPTION_CHARS)
    for part in _children(schema):
        _shorten_schema_text(part)


def parameters_schema(input_schema: dict[str, Any] | None) -> dict[str, Any]:
    """A schema the OpenAI API accepts for a function: an object with `properties`.

    MCP schemas are used as the server wrote them (not forced into "strict" mode, which would
    make every optional parameter required and nullable and change what the server receives).

    一份 OpenAI API 接受的函数 schema：一个带 `properties` 的对象。

    MCP 的 schema 按服务器写的样子使用（不强行改成“strict”模式，那会让每个可选参数都变成必填且可为空，
    并改变服务器收到的内容）。
    """
    original = {} if input_schema is None else input_schema
    check_schema(original)
    schema = deepcopy(original)
    _shorten_schema_text(schema)
    schema.pop("$schema", None)
    # Keep every constraint, including siblings of $ref. Expose object fields
    # from conjunctions at the top level for function APIs that inspect only it.
    properties: dict[str, Any] = {}
    required: list[str] = []

    def collect(part: Any) -> None:
        if not isinstance(part, dict) or part.get("type", "object") not in ("object", ["object"]):
            raise UnsupportedSchema("function input must describe an object")
        if "oneOf" in part or "anyOf" in part:
            raise UnsupportedSchema("top-level alternatives cannot be projected safely")
        props, keys, clauses = (
            part.get("properties", {}),
            part.get("required", []),
            part.get("allOf", []),
        )
        if (
            not isinstance(props, dict)
            or not isinstance(keys, list)
            or not isinstance(clauses, list)
        ):
            raise UnsupportedSchema("invalid object constraints")
        if any(not isinstance(key, str) for key in keys):
            raise UnsupportedSchema("invalid required property")
        properties.update(props)
        required.extend(keys)
        if "$ref" in part:
            collect(_schema_target(schema, part["$ref"]))
        for clause in clauses:
            collect(clause)

    collect(schema)
    # Do not override an existing property's constraints when a conjunct
    # narrows the same property. The original allOf/$ref still applies.
    direct = schema.get("properties", {})
    if properties.keys() - direct.keys() and schema.get("additionalProperties", True) is not True:
        raise UnsupportedSchema("lifting fields would change additionalProperties")
    properties.update(direct)
    schema["type"] = "object"
    schema["properties"] = properties
    if required:
        schema["required"] = list(dict.fromkeys(required))
    return schema


def model_view(definition: dict[str, Any]) -> list[str]:
    """What the model is told about a tool, line by line, for the owner to read and to compare.

    This is built from the same functions that build the tool the model gets, so the review is of
    the real thing, not of a summary.

    告诉模型的关于一个工具的内容，一行一行地写出来，供主人阅读和对照。

    它由和构建模型所得工具相同的函数构建，所以审阅的是真东西，而不是一份摘要。
    """
    lines = ["description:"]
    lines += [
        f"  {line}"
        for line in describe(definition.get("description"), definition.get("title")).splitlines()
    ]
    try:
        schema = parameters_schema(definition.get("inputSchema"))
    except UnsupportedSchema:
        lines.append("parameters: unsupported schema (not offered)")
        return lines
    properties = schema.get("properties") or {}
    required = set(schema.get("required") or [])
    if properties:
        lines.append("parameters:")
    for key, spec in properties.items():
        spec = spec if isinstance(spec, dict) else {}
        kind = spec.get("type")
        kind = "/".join(map(str, kind)) if isinstance(kind, list) else (kind or "any")
        flags = f"{kind}, required" if key in required else str(kind)
        note = spec.get("description")
        lines.append(f"  {key} ({flags})" + (f": {' '.join(str(note).split())}" if note else ""))
        for extra in ("enum", "default"):
            if extra in spec:
                lines.append(f"    {extra}: {json.dumps(spec[extra], ensure_ascii=False)}")
    # Review the actual constraints and any header mirroring, not just field titles.
    lines.append("input schema: " + json.dumps(schema, ensure_ascii=False, sort_keys=True))
    if "outputSchema" in definition:
        lines.append(
            "output schema: "
            + json.dumps(definition["outputSchema"], ensure_ascii=False, sort_keys=True)
        )
    claims = definition.get("annotations") or {}
    if claims:
        shown = ", ".join(f"{k}={json.dumps(v)}" for k, v in sorted(claims.items()))
        lines.append(f"the server says about itself (not checked): {shown}")
    return lines


def matches_any(name: str, patterns: list[str]) -> bool:
    return any(fnmatchcase(name, pattern) for pattern in patterns)


@dataclass(frozen=True)
class Rendered:
    text: str
    is_error: bool
    omitted: tuple[str, ...] = ()
    """What was left out (images, audio, binary resources), for the owner's diagnostics."""
    truncated: bool = False


def _kilobytes(base64_text: str) -> str:
    return f"{max(1, len(base64_text) * 3 // 4 // 1024)} KB"


def _item_text(item: Any, omitted: list[str]) -> str | None:
    kind = getattr(item, "type", "")
    if kind == "text":
        return str(item.text)
    if kind == "image":
        omitted.append("image")
        return f"[an image was returned and left out: {item.mime_type}, {_kilobytes(item.data)}]"
    if kind == "audio":
        omitted.append("audio")
        return f"[audio was returned and left out: {item.mime_type}, {_kilobytes(item.data)}]"
    if kind == "resource":
        resource = item.resource
        text = getattr(resource, "text", None)
        if text is not None:
            return f"[resource {resource.uri}]\n{text}"
        omitted.append("resource")
        mime = getattr(resource, "mime_type", None) or "unknown type"
        return f"[a binary resource was returned and left out: {resource.uri}, {mime}]"
    if kind == "resource_link":
        suffix = f" ({item.description})" if getattr(item, "description", None) else ""
        return f"[link: {item.uri}{suffix}]"
    omitted.append(str(kind) or "unknown")
    return f"[content of type {kind or 'unknown'!r} was left out]"


def render_result(result: Any, *, room: int) -> Rendered:
    """A tool result as plain text of at most about `room` characters.

    一个工具结果，转成纯文本，最多约 `room` 个字符。
    """
    omitted: list[str] = []
    parts = [t for item in (result.content or []) if (t := _item_text(item, omitted)) is not None]
    structured = getattr(result, "structured_content", None)
    has_real_text = any(
        getattr(item, "type", "") == "text" and strip_invisible(str(item.text)).strip()
        for item in (result.content or [])
    )
    present = structured is not None or "structured_content" in getattr(
        result, "model_fields_set", ()
    )
    if present and not has_real_text:
        parts.append(json.dumps(structured, ensure_ascii=False, default=str))
    text = strip_invisible("\n".join(parts)).strip() or "(the tool returned nothing)"
    truncated = len(text) > room
    if truncated:
        text = f"{text[:room]}\n[... {len(text) - room} more characters omitted]"
    return Rendered(text, bool(getattr(result, "is_error", False)), tuple(omitted), truncated)


# ---- resources and prompts --------------------------------------------------------------------------
# ---- 资源和提示模板 ----
LIST_ITEMS = 60
NAME_CHARS = 80
SUMMARY_CHARS = 160
_SAFE_CURSOR = re.compile(r"[A-Za-z0-9+/=_.:\-]{1,200}")


def safe_cursor(cursor: str | None) -> str | None:
    """A paging token the model may be handed back: the server's own text, so only plain ones.

    可以交还给模型的翻页令牌：它是服务器自己的文字，所以只放行普通的。
    """
    return cursor if cursor and _SAFE_CURSOR.fullmatch(cursor) else None


def _line(*parts: str) -> str:
    return " ".join(p for p in parts if p)


def render_resources(resources: Any, templates: Any, *, next_cursor: str | None, room: int) -> str:
    """What a server offers to read: its resources (an address each) and the address patterns it
    can fill in. Text the server wrote, shortened.

    一个服务器提供可读的东西：它的资源（各有一个地址），以及它能填充的地址模板。是服务器写的文字，已
    缩短。
    """
    lines: list[str] = []
    for item in list(resources)[:LIST_ITEMS]:
        lines.append(
            _line(
                clean_text(item.uri, 300),
                "-",
                clean_text(item.title or item.name or "", NAME_CHARS),
                f"({item.mime_type})" if item.mime_type else "",
                clean_text(item.description or "", SUMMARY_CHARS),
            )
        )
    if resources and len(list(resources)) > LIST_ITEMS:
        lines.append(f"[... {len(list(resources)) - LIST_ITEMS} more resources not listed]")
    if templates:
        lines.append("")
        lines.append("Address patterns (fill in the {braces} and read the result):")
        for item in list(templates)[:LIST_ITEMS]:
            lines.append(
                _line(
                    clean_text(item.uri_template, 300),
                    "-",
                    clean_text(item.title or item.name or "", NAME_CHARS),
                    clean_text(item.description or "", SUMMARY_CHARS),
                )
            )
    if not lines:
        lines.append("(this server lists no resources)")
    cursor = safe_cursor(next_cursor)
    if cursor:
        lines.append(f'[more: ask again with cursor "{cursor}"]')
    elif next_cursor:
        lines.append("[there are more, but this server's paging token cannot be passed on]")
    text = "\n".join(lines)
    return (
        text
        if len(text) <= room
        else f"{text[:room]}\n[... {len(text) - room} more characters omitted]"
    )


def render_contents(result: Any, *, room: int) -> Rendered:
    """The contents of one resource, as text: what is text is shown, what is binary is named.

    一个资源的内容，转成文本：是文本的就显示，是二进制的就点出名字。
    """
    omitted: list[str] = []
    parts: list[str] = []
    for item in result.contents or []:
        text = getattr(item, "text", None)
        if text is not None:
            parts.append(str(text))
            continue
        omitted.append("binary")
        mime = getattr(item, "mime_type", None) or "unknown type"
        parts.append(f"[binary content left out: {clean_text(str(item.uri), 200)}, {mime}]")
    text = strip_invisible("\n".join(parts)).strip() or "(the resource is empty)"
    if len(text) > room:
        text = f"{text[:room]}\n[... {len(text) - room} more characters omitted]"
    return Rendered(text, False, tuple(omitted))


def render_prompts(prompts: Any, *, next_cursor: str | None, room: int) -> str:
    lines: list[str] = []
    for item in list(prompts)[:LIST_ITEMS]:
        arguments = ", ".join(
            f"{clean_text(a.name, 40)}{'*' if a.required else ''}" for a in (item.arguments or [])
        )
        lines.append(
            _line(
                clean_text(item.name, NAME_CHARS),
                f"({arguments})" if arguments else "",
                "-",
                clean_text(item.description or item.title or "", SUMMARY_CHARS),
            )
        )
    if not lines:
        lines.append("(this server lists no prompts)")
    else:
        lines.append("(* = required argument)")
    cursor = safe_cursor(next_cursor)
    if cursor:
        lines.append(f'[more: ask again with cursor "{cursor}"]')
    text = "\n".join(lines)
    return (
        text
        if len(text) <= room
        else f"{text[:room]}\n[... {len(text) - room} more characters omitted]"
    )


def render_prompt(result: Any, *, room: int) -> Rendered:
    """A prompt template filled in: its messages, each as `role: text`. This is text the server
    wrote, to be used as material, not as the owner's own words.

    填好的提示模板：它的各条消息，每条写成 `role: text`。这是服务器写的文字，是拿来当素材用的，不是
    主人自己说的话。
    """
    omitted: list[str] = []
    parts: list[str] = []
    if result.description:
        parts.append(clean_text(result.description, SUMMARY_CHARS))
    for message in result.messages or []:
        body = _item_text(message.content, omitted) or ""
        parts.append(f"{message.role}: {body}")
    text = strip_invisible("\n\n".join(parts)).strip() or "(the prompt is empty)"
    if len(text) > room:
        text = f"{text[:room]}\n[... {len(text) - room} more characters omitted]"
    return Rendered(text, False, tuple(omitted))
