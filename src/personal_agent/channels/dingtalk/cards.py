"""Render model replies with DingTalk AI Card V0.8's public A2UI catalog."""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import ValidationError

from personal_agent.channels.card_layout import Block, Chart, Layout, Metrics, Section
from personal_agent.security.redact import known_secret_values, redact

CATALOG = "https://dingtalk.com/card/a2ui/catalogs/public/catalog.json"
MAX_CONTENT_BYTES = 48 * 1024
_FENCE = re.compile(r"(?ms)^ *```dingtalk-card[ \t]*\n(.*?)^ *```[ \t]*$")
_START = re.compile(r"(?m)^ *```dingtalk-card(?:[ \t\n]|$)")
_IMAGE = re.compile(r"!\[((?:\\.|[^\]\\])*)\]")

LAYOUT_INSTRUCTIONS = """## DingTalk private chat
Write the answer in Markdown. When a report or comparison benefits from layout, finish with one fenced `dingtalk-card` JSON block. Give a readable Markdown summary first. Use up to 8 blocks and only these fields:
- {"type":"metrics","items":[{"label":"label","value":"value"}]} (1 to 3 metrics)
- {"type":"table","columns":["A","B"],"rows":[["a","b"]]} (up to 6 columns and 25 rows; all cells are strings)
- {"type":"chart","kind":"bar" or "line","title":"title with units","points":[{"label":"category","value":12.3}]} (2 to 40 points; bars compare categories and lines show change over time)
- {"type":"section","title":"heading","text":"Markdown content"}
Use a single object with `title` and `blocks`. Use existing facts only. Omit the block for simple replies. Do not generate component code, actions, or callbacks."""


def visible_text(text: str) -> str:
    match = _START.search(text)
    return text[: match.start()].rstrip() if match else text.strip()


def wire(messages: list[dict[str, Any]]) -> bytes:
    return json.dumps(
        [json.dumps(message, ensure_ascii=False, separators=(",", ":")) for message in messages],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode()


def _markdown(text: str) -> str:
    text = text.replace("<", "&lt;").replace(">", "&gt;")
    text = _IMAGE.sub(r"[\1]", text)
    return re.sub(r"\]\(\s*(?!https?://|#)[^\n)]*\)", "]", text, flags=re.I)


def _table(key: str, columns: list[str], rows: list[list[str]]) -> dict[str, Any]:
    keys = [f"c{i}" for i in range(len(columns))]
    return {
        "id": key,
        "component": "Table",
        "data": {
            "meta": [
                {"colKey": k, "colName": title, "type": "text"}
                for k, title in zip(keys, columns, strict=True)
            ],
            "data": [dict(zip(keys, row, strict=True)) for row in rows],
        },
        "pagination": len(rows) > 8,
        "pageSize": 8,
    }


def _block(block: Block, key: str) -> list[dict[str, Any]]:
    if isinstance(block, Section):
        return [
            {"id": key, "component": "Column", "children": [f"{key}-title", f"{key}-content"]},
            {"id": f"{key}-title", "component": "Text", "text": block.title, "bold": True},
            {"id": f"{key}-content", "component": "Markdown", "content": _markdown(block.text)},
        ]
    if isinstance(block, Metrics):
        children = [f"{key}-metric-{i}" for i in range(len(block.items))]
        nodes: list[dict[str, Any]] = [
            {"id": key, "component": "Row", "children": children, "gap": 12},
        ]
        for metric, child in zip(block.items, children, strict=True):
            label, value = f"{child}-label", f"{child}-value"
            nodes.extend(
                [
                    {"id": child, "component": "Column", "children": [label, value], "weight": 1},
                    {"id": label, "component": "Text", "text": metric.label, "variant": "caption"},
                    {"id": value, "component": "Text", "text": metric.value, "bold": True},
                ]
            )
        return nodes
    if isinstance(block, Chart):
        title, tabs, chart, table = (
            f"{key}-{suffix}" for suffix in ("title", "tabs", "chart", "data")
        )
        return [
            {"id": key, "component": "Column", "children": [title, tabs]},
            {"id": title, "component": "Text", "text": block.title, "bold": True, "maxLine": 4},
            {
                "id": tabs,
                "component": "Tabs",
                "tabs": [{"title": "图表", "child": chart}, {"title": "数据", "child": table}],
                "fallbackMarkdown": _markdown(block.title),
            },
            {
                "id": chart,
                "component": "Chart",
                "data": {
                    "type": "histogram" if block.kind == "bar" else "lineChart",
                    "data": [{"x": point.label, "y": point.value} for point in block.points],
                },
            },
            _table(table, ["类别", "数值"], [[p.label, str(p.value)] for p in block.points]),
        ]
    return [_table(key, block.columns, block.rows)]


def _message(operation: str, surface: str, **fields: Any) -> dict[str, Any]:
    return {"version": "v1.0", operation: {"surfaceId": surface, **fields}}


def reply_card(text: str, surface: str) -> tuple[bytes, bytes] | None:
    """Return the creation and FINISH payloads, or use the channel's Markdown path."""
    text = redact(text, known_secret_values())
    body = _markdown(visible_text(text))
    match = _FENCE.search(text)
    layout = None
    nodes: list[dict[str, Any]] = []
    children: list[str] = []
    if match and len(match[1]) < MAX_CONTENT_BYTES:
        try:
            layout = Layout.model_validate_json(match[1])
            for index, block in enumerate(layout.blocks):
                key = f"block-{index}"
                nodes.extend(_block(block, key))
                children.append(key)
        except (ValidationError, ValueError):
            layout = None
            nodes.clear()
            children.clear()
    if not body and layout is None:
        return None
    if body:
        nodes.insert(0, {"id": "answer", "component": "Markdown", "content": {"path": "/answer"}})
        children.insert(0, "answer")
    if layout is not None:
        nodes.insert(0, {"id": "title", "component": "Text", "text": layout.title, "bold": True})
        children.insert(0, "title")
    nodes.insert(0, {"id": "root", "component": "Column", "children": children, "gap": 10})
    initial = wire(
        [
            _message("createSurface", surface, catalogId=CATALOG, dataModel={"answer": body}),
            _message("updateComponents", surface, components=nodes),
        ]
    )
    final = wire([_message("updateDataModel", surface, path="/answer", value=body)])
    if max(len(initial), len(final)) > MAX_CONTENT_BYTES:
        return None
    return initial, final
