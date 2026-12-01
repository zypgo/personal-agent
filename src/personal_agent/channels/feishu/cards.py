"""Render native Card JSON 2.0 from a small declarative model-generated layout."""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from personal_agent.security.redact import known_secret_values, redact

CARD_FENCE = re.compile(r"(?ms)^ *```feishu-card[ \t]*\n(.*?)^ *```[ \t]*$")
FENCE_START = re.compile(r"(?m)^ *```feishu-card(?:[ \t\n]|$)")
BODY_ID = "answer"
CARD_BYTES = 24_000
PREVIEW_CHARS = 4_000

LAYOUT_INSTRUCTIONS = """## Feishu private chat
Write the answer in Markdown. For a report, comparison, or dashboard where layout helps, finish with one fenced `feishu-card` JSON block. Keep a plain Markdown summary before it for older clients. Use existing facts only. The object may contain `title` and `blocks` (up to 8), built from:
- {"type":"metrics","items":[{"label":"label","value":"value"}]} (up to 3)
- {"type":"table","columns":["A","B"],"rows":[["a","b"]]} (up to 6 columns, 25 rows, all cells strings)
- {"type":"chart","kind":"bar" or "line","title":"title","points":[{"label":"category","value":12.3}]} (at least 2 points, up to 40)
- {"type":"section","title":"heading","text":"Markdown content"}
Use bars for comparisons and lines for time series. Name the units in the title and include the values in a table or in the answer. Use ordinary Markdown links for citations. Omit the layout for a simple answer. Never generate executable UI or callback commands."""

ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class _Spec(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Metric(_Spec):
    label: ShortText
    value: ShortText


class Metrics(_Spec):
    type: Literal["metrics"]
    items: list[Metric] = Field(min_length=1, max_length=3)


class Table(_Spec):
    type: Literal["table"]
    columns: list[ShortText] = Field(min_length=1, max_length=6)
    rows: list[list[ShortText]] = Field(min_length=1, max_length=25)


class Point(_Spec):
    label: ShortText
    value: float


class Chart(_Spec):
    type: Literal["chart"]
    kind: Literal["bar", "line"]
    title: ShortText
    points: list[Point] = Field(min_length=2, max_length=40)


class Section(_Spec):
    type: Literal["section"]
    title: ShortText
    text: str = Field(min_length=1, max_length=3000)


Block = Annotated[Metrics | Table | Chart | Section, Field(discriminator="type")]


class Layout(_Spec):
    title: ShortText
    blocks: list[Block] = Field(min_length=1, max_length=8)


def safe_markdown(text: str, secrets: list[str] | None = None) -> str:
    # Feishu also understands inline HTML tags, mentions and image links. Text from a model or
    # tool is never a reason to ping a user or fetch an external image in the reader's client.
    if secrets is None:
        secrets = known_secret_values()
    text = redact(text, secrets).replace("<", "&lt;").replace(">", "&gt;")
    text = re.sub(r"!\[((?:\\.|[^\]\\])*)\]", r"[\1]", text)
    return re.sub(r"\]\(\s*(?!https?://|#)[^\n)]*\)", "]", text, flags=re.I)


def visible_text(text: str) -> str:
    match = FENCE_START.search(text)
    return text[: match.start()].rstrip() if match else text.strip()


def preview_text(text: str) -> str:
    visible = visible_text(text)
    last = visible.rsplit("\n", 1)[-1].strip()
    if last.startswith("`") and "```feishu-card".startswith(last):
        visible = visible[: -len(visible.rsplit("\n", 1)[-1])].rstrip()
    return safe_markdown(visible[:PREVIEW_CHARS])


def plain(content: str, secrets: list[str] | None = None) -> dict[str, str]:
    return {
        "tag": "plain_text",
        "content": redact(content, known_secret_values() if secrets is None else secrets),
    }


def markdown(content: str, **fields: str) -> dict[str, str]:
    return {"tag": "markdown", "content": content or "\u00a0", **fields}


def card(
    elements: list[dict[str, Any]],
    *,
    title: str = "",
    streaming: bool = False,
    secrets: list[str] | None = None,
) -> dict[str, Any]:
    config: dict[str, Any] = {
        "wide_screen_mode": True,
        "update_multi": True,
        "enable_forward": False,
    }
    if streaming:
        config["streaming_mode"] = True
    result: dict[str, Any] = {
        "schema": "2.0",
        "config": config,
        "body": {"direction": "vertical", "elements": elements},
    }
    if title:
        result["header"] = {"title": plain(title, secrets), "template": "blue"}
    return result


def _render(block: Block, secrets: list[str]) -> dict[str, Any]:
    if isinstance(block, Section):
        return markdown(
            f"**{safe_markdown(block.title, secrets)}**\n\n{safe_markdown(block.text, secrets)}"
        )
    if isinstance(block, Metrics):
        return {
            "tag": "column_set",
            "flex_mode": "flow",
            "horizontal_spacing": "12px",
            "columns": [
                {
                    "tag": "column",
                    "width": "weighted",
                    "weight": 1,
                    "elements": [
                        markdown(
                            f"{safe_markdown(item.label, secrets)}\n**{safe_markdown(item.value, secrets)}**"
                        )
                    ],
                }
                for item in block.items
            ],
        }
    if isinstance(block, Chart):
        return {
            "tag": "chart",
            "chart_spec": {
                "type": block.kind,
                "title": {"text": redact(block.title, secrets)},
                "data": {
                    "values": [
                        {"label": redact(p.label, secrets), "value": p.value} for p in block.points
                    ]
                },
                "xField": "label",
                "yField": "value",
            },
        }
    columns = [f"c{index}" for index in range(len(block.columns))]
    return {
        "tag": "table",
        "page_size": min(len(block.rows), 8),
        "columns": [
            {"name": column, "display_name": redact(label, secrets), "data_type": "text"}
            for column, label in zip(columns, block.columns, strict=True)
        ],
        "rows": [
            {column: redact(value, secrets) for column, value in zip(columns, row, strict=True)}
            for row in block.rows
        ],
    }


def response_card(
    text: str, actions: list[dict[str, Any]] | None = None, *, secrets: list[str] | None = None
) -> dict[str, Any]:
    if secrets is None:
        secrets = known_secret_values()
    visible = visible_text(text)
    body: list[dict[str, Any]] = [markdown(safe_markdown(visible, secrets))]
    title = ""
    match = CARD_FENCE.search(text)
    if match and len(match[1]) <= CARD_BYTES:
        try:
            layout = Layout.model_validate_json(match[1])
            blocks = [_render(block, secrets) for block in layout.blocks]
        except (ValidationError, ValueError):
            pass  # The accompanying Markdown summary is still usable.
        else:
            title = layout.title
            if not visible:
                body.clear()
            body.extend(blocks)
    return card(body + (actions or []), title=title, secrets=secrets)


def approval_buttons(approval_id: int, can_approve: bool) -> list[dict[str, Any]]:
    choices = [("拒绝", "danger", "deny")]
    if can_approve:
        choices.insert(0, ("批准", "primary", "approve"))
    return [
        {
            "tag": "button",
            "text": plain(label),
            "type": style,
            "behaviors": [
                {"type": "callback", "value": {"decision": decision, "approval_id": approval_id}}
            ],
        }
        for label, style, decision in choices
    ]
