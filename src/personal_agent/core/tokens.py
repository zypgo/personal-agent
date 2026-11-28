"""A cheap token estimate, for everything that has to stay inside a budget.

一个便宜的 token 估算，给所有需要守着预算的地方用。
"""

from __future__ import annotations

import re

_WIDE = re.compile("[\u1100-\u11ff\u2e80-\u9fff\uac00-\ud7af\uf900-\ufaff\uff00-\uffef]")


def estimate_tokens(text: str) -> int:
    """A cheap estimate. A Chinese, Japanese or Korean character is about one token, other text
    about four characters to the token; no tokenizer needed, and a little high is fine.

    一个便宜的估算。一个中文、日文或韩文字符约等于一个 token，其他文本约四个字符一个 token；不需要分
    词器，估高一点也没关系。
    """
    wide = len(_WIDE.findall(text))
    return wide + (len(text) - wide + 3) // 4
