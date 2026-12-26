"""A cheap token estimate, for everything that has to stay inside a budget.

一个便宜的 token 估算，给所有需要守着预算的地方用。
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from typing import Any

IMAGE_TOKENS = 800

_WIDE = re.compile("[\u1100-\u11ff\u2e80-\u9fff\uac00-\ud7af\uf900-\ufaff\uff00-\uffef]")


def estimate_tokens(text: str) -> int:
    """A cheap estimate. A Chinese, Japanese or Korean character is about one token, other text
    about four characters to the token; no tokenizer needed, and a little high is fine.

    一个便宜的估算。一个中文、日文或韩文字符约等于一个 token，其他文本约四个字符一个 token；不需要分
    词器，估高一点也没关系。
    """
    wide = len(_WIDE.findall(text))
    return wide + (len(text) - wide + 3) // 4


def media_projection(
    item: Any, *, fingerprint: Callable[[str], str] | None = None
) -> tuple[Any, int]:
    """Count image parts without serializing inline image bytes as model text."""
    dump = getattr(item, "model_dump", None)
    if callable(dump):
        item = dump(mode="json", exclude_none=True)
    if not isinstance(item, Mapping):
        return item, 0
    images = 0
    for key in ("content", "output"):
        parts = item.get(key)
        if not isinstance(parts, list):
            continue
        projected = parts
        for i, part in enumerate(parts):
            if not isinstance(part, Mapping) or part.get("type") != "input_image":
                continue
            images += 1
            url = part.get("image_url")
            if isinstance(url, str) and url.startswith("data:"):
                if projected is parts:
                    projected = list(parts)
                projected[i] = {**part, "image_url": fingerprint(url) if fingerprint else "image"}
        if projected is not parts:
            item = {**item, key: projected}
    return item, images


def item_tokens(item: Any) -> int:
    projected, images = media_projection(item)
    return (
        estimate_tokens(json.dumps(projected, ensure_ascii=False, default=str))
        + images * IMAGE_TOKENS
    )
