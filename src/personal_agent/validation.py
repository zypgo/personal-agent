"""Telling a person what is wrong with something they wrote (a config file, a scenario, an edit).

Pydantic says where and why, and a validator's message may repeat what was typed ("got 'sk-...'").
Somebody who pastes a key into the wrong setting must not see it again on the terminal, in a log
or in a chat message, so whatever looks like a credential is hidden from every line, including
the name of the setting when the credential was used as a key.

告诉一个人，他写的东西（一个配置文件、一个场景、一次编辑）哪里不对。

Pydantic 说明在哪里、为什么，而校验器的消息可能把输入的内容重复一遍（"got 'sk-...'"）。把密钥粘贴到
错误设置里的人，不该在终端、日志或聊天消息里再次看到它，所以任何看起来像凭据的东西，每一行里都会被隐
藏，包括凭据被当成键用时，设置的名字本身。
"""

from __future__ import annotations

from collections.abc import Collection, Iterator
from typing import Any

from pydantic import BaseModel, ValidationError

from personal_agent.security.redact import find_secrets, redact

HIDDEN = "[REDACTED]"  # what `redact` writes in place of a secret / `redact` 用来代替秘密的内容
BLOB_CHARS = (
    # 这么多个字符连成一串、中间没有空格，更像是 token，而不是普通文字
    24  # a run of this many characters with no space in it is more likely a token than prose
)


def problems(exc: ValidationError, *, skip: Collection[str] = ()) -> list[tuple[str, str]]:
    """`(where, what)` for each thing wrong. `where` is the dotted path of the setting ("" at the
    top level) without the parts named in `skip`.

    每一处错误的 `(位置, 内容)`。`where` 是设置的点分路径（顶层是 ""），不含 `skip` 里列出的部分。
    """
    found = []
    for error in exc.errors(include_url=False, include_context=False):
        where = ".".join(
            HIDDEN if _looks_like_credential(str(part)) else str(part)
            for part in error["loc"]
            if part not in skip
        )
        what = str(error["msg"]).removeprefix("Value error, ")
        found.append((where, hide_credentials(what, error.get("input"))))
    return found


def hide_credentials(message: str, typed: Any = None) -> str:
    """`message` without anything that looks like a credential: by its shape, or because it is
    a long unbroken piece of what was `typed` (a key whose maker we do not know).

    去掉了任何看起来像凭据的东西之后的 `message`：按它的形状，或者因为它是 `typed` 里一段很长的、不
    间断的内容（一个我们不知道是谁家的密钥）。
    """
    blobs = sorted({text for text in _texts(typed) if _looks_like_credential(text)}, key=len)
    # 最长的先来，这样一个部分绝不会把整体切开
    return redact(message, reversed(blobs))  # longest first, so a part never splits a whole


def _looks_like_credential(text: str) -> bool:
    return bool(find_secrets(text)) or (
        len(text) >= BLOB_CHARS and not any(ch.isspace() for ch in text)
    )


def _texts(value: Any) -> Iterator[str]:
    """Every piece of text somebody typed into `value`, however deeply it is nested.

    A loop over a stack, not a recursion: a file that is nothing but brackets must end in a
    message about the file, not in a `RecursionError`.

    有人输入到 `value` 里的每一段文字，不管嵌套得多深。

    用栈做循环，不用递归：一个只有括号的文件，必须以一条关于这个文件的消息结束，而不是以
    `RecursionError` 结束。
    """
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            yield item
        elif isinstance(item, BaseModel):
            pending.append(item.model_dump())
        elif isinstance(item, dict):
            for key, inner in item.items():
                pending.append(inner)
                pending.append(key)
        elif isinstance(item, (list, tuple, set, frozenset)):
            pending.extend(item)
