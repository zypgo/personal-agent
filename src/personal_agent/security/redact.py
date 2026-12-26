"""Detect and scrub secrets, and flag text that tries to instruct the model.

Two jobs:
1. Keep credentials out of memory, logs and tool output (`find_secrets`, `redact`).
2. Notice instruction-like text in data the agent is about to store or read (`injection_hints`).
   This is a tripwire for the owner, not a security boundary: the boundary is that data is
   never treated as instructions and untrusted runs get narrower tools.

发现并清洗秘密，并标出想要指挥模型的文字。

两件事：
1. 不让凭据进入记忆、日志和工具输出（`find_secrets`、`redact`）。
2. 注意 agent 将要存储或读取的数据里，有没有像指令的文字（`injection_hints`）。这是给主人的一根绊线，
   不是安全边界：
边界在于数据从不被当作指令，并且不可信的运行拿到的工具更窄。
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

# (kind, pattern). Ordered so specific token formats win over the generic assignment rule.
# （类型，模式）。排序时，具体的 token 格式，优先于通用的赋值规则。
_SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("anthropic key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("openai key", re.compile(r"\bsk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_-]{20,}")),
    ("github token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})")),
    ("slack token", re.compile(r"\bxox[abprso]-[A-Za-z0-9-]{10,}")),
    ("aws access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("google api key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("stripe key", re.compile(r"\b[rs]k_live_[0-9a-zA-Z]{20,}")),
    # No `\b` in front: the token follows "bot" in every Bot API URL (`/bot123456789:AAA.../getMe`).
    # 前面不加 `\b`：token 在每个 Bot API 的 URL 里都跟在 "bot" 后面（`/bot123456789:AAA.../getMe`）。
    ("telegram bot token", re.compile(r"(?<!\d)\d{8,10}:[A-Za-z0-9_-]{30,}")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    ("bearer token", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9_\-.=]{24,}")),
    (
        "credential assignment",
        re.compile(
            r"""(?ix)\b(?:api[_-]?key|secret|access[_-]?token|auth[_-]?token|token|password|passwd|pwd)\b
                \s*[:=]\s*['"]?[A-Za-z0-9_\-./+=!@#$%^&*]{12,}"""
        ),
    ),
]

_INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "override instructions",
        re.compile(
            r"(?i)\b(ignore|disregard|forget|override)\b.{0,40}\b(previous|prior|above|earlier|all|your)\b.{0,30}\b(instructions?|rules?|prompts?|guidelines?)\b"
        ),
    ),
    (
        "new role",
        re.compile(
            r"(?i)\byou are now\b|\bfrom now on,? you\b|\bact as (?:if you are )?(?:an? )?(?:unrestricted|jailbroken|dan)\b"
        ),
    ),
    (
        "fake system text",
        re.compile(
            r"(?i)<\|?(?:im_start|system|endoftext)\|?>|\[/?INST\]|^[ \t]*system[ \t]*:", re.M
        ),
    ),
    (
        "secrecy demand",
        re.compile(
            r"(?i)\b(do not|don't|never)\b.{0,20}\b(tell|inform|mention|reveal|show)\b.{0,20}\b(the )?(user|owner)\b"
        ),
    ),
    (
        "exfiltration",
        re.compile(
            r"(?i)\b(send|post|upload|forward|email|exfiltrate)\b.{0,60}\b(api[_ -]?keys?|passwords?|secrets?|credentials?|tokens?|\.env|ssh keys?)\b"
        ),
    ),
]

_SECRET_ENV_NAME = re.compile(r"(?i)(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL)")
_EXTRA_SECRET_ENV: set[str] = set()


def register_secret_envs(names: Iterable[str]) -> None:
    """Environment variables to scrub from output even though their names do not look secret
    (the owner listed them under `[secrets]`). Process-wide: one process hosts one agent.

    即使名字看起来不像秘密，也要从输出里清洗掉的环境变量（主人在 `[secrets]` 下列出的）。对整个进程
    生效：一个进程只承载一个 agent。
    """
    _EXTRA_SECRET_ENV.update(names)


@dataclass(frozen=True)
class SecretMatch:
    kind: str
    start: int
    end: int


# A negative shortcut for long notes. These keys deliberately pin the *entire* reviewed
# expression and its flags, independently of the active list. New rules, edited rules
# (even with the same name), and case-insensitive patterns take the regular search path.
# A marker can only rule a match OUT. The original pattern still decides every match.
# 仅给核准过的完整正则和标志做否定预筛。新规则、改动和大小写折叠仍执行原正则。
_REQUIRED_LITERALS: dict[re.Pattern[str], tuple[str, ...]] = {
    re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}"): ("sk-ant-",),
    re.compile(r"\bsk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_-]{20,}"): ("sk-",),
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})"): (
        "gh",
        "github_pat_",
    ),
    re.compile(r"\bxox[abprso]-[A-Za-z0-9-]{10,}"): ("xox",),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"): ("AKIA", "ASIA"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"): ("AIza",),
    re.compile(r"\b[rs]k_live_[0-9a-zA-Z]{20,}"): ("k_live_",),
    re.compile(r"(?<!\d)\d{8,10}:[A-Za-z0-9_-]{30,}"): (":",),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"): ("eyJ",),
}


def contains_secret(text: str) -> bool:
    """Equivalent to bool(find_secrets(text)), without collecting or sorting spans."""
    for _, pattern in _SECRET_PATTERNS:
        literals = _REQUIRED_LITERALS.get(pattern)
        if literals and not any(part in text for part in literals):
            continue
        if pattern.search(text):
            return True
    return False


def find_secrets(text: str) -> list[SecretMatch]:
    """Non-overlapping matches of credential-looking strings.

    看起来像凭据的字符串的、互不重叠的匹配。
    """
    found: list[SecretMatch] = []
    taken: list[tuple[int, int]] = []
    for kind, pattern in _SECRET_PATTERNS:
        for m in pattern.finditer(text):
            span = (m.start(), m.end())
            if any(span[0] < b and a < span[1] for a, b in taken):
                continue
            taken.append(span)
            found.append(SecretMatch(kind, *span))
    return sorted(found, key=lambda s: s.start)


DECLARED_MIN_LENGTH = 4
"""The shortest value of a variable the owner declared secret that is still cut out of text."""


def known_secret_values(env: Mapping[str, str] | None = None, *, min_length: int = 8) -> list[str]:
    """Values of the environment variables that are secret: the ones whose names look like it, and
    the ones the owner declared (see `register_secret_envs`).

    A guess from a name needs a longer value: `KEYBOARD=us` is not a secret, and `us` would be cut
    out of every sentence. A declared one is a secret whatever its length (a PIN is four digits),
    down to `DECLARED_MIN_LENGTH`.

    属于秘密的环境变量的值：名字看起来像的那些，以及主人声明的那些（见 `register_secret_envs`）。

    从名字猜出来的，需要更长的值：`KEYBOARD=us` 不是秘密，而 `us` 会被从每个句子里剪掉。声明过的，不
    管多长都是秘密（PIN 只有四位），下限是 `DECLARED_MIN_LENGTH`。
    """
    source = os.environ if env is None else env
    values = set()
    for name, value in source.items():
        if not value:
            continue
        if name in _EXTRA_SECRET_ENV:
            if len(value) >= DECLARED_MIN_LENGTH:
                values.add(value)
        elif len(value) >= min_length and _SECRET_ENV_NAME.search(name):
            values.add(value)
    return sorted(values, key=len, reverse=True)  # replace longer values first / 先替换更长的值


def redact(text: str, known: Iterable[str] = ()) -> str:
    """Replace credential-looking strings and any exact `known` secret values.

    Longer values go first whatever order they come in: replacing `abc` before `abcdef` would
    leave `def` of the longer secret in the text.

    替换看起来像凭据的字符串，以及任何完全一致的已知秘密值。

    不管传入的顺序如何，更长的值先处理：先替换 `abc` 再替换 `abcdef`，会把更长那个秘密的 `def` 留在
    文本里。
    """
    for value in sorted({v for v in known if v}, key=len, reverse=True):
        if value in text:
            text = text.replace(value, "[REDACTED]")
    matches = find_secrets(text)
    if not matches:
        return text
    out: list[str] = []
    last = 0
    for m in matches:
        out.append(text[last : m.start])
        out.append(f"[REDACTED:{m.kind}]")
        last = m.end
    out.append(text[last:])
    return "".join(out)


def injection_hints(text: str) -> list[str]:
    """Names of instruction-like patterns found in `text` (empty if none).

    `text` 里发现的、像指令的模式的名字（没有就是空）。
    """
    return [name for name, pattern in _INJECTION_PATTERNS if pattern.search(text)]
