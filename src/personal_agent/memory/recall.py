"""Local lexical matching shared by owner search and optional, stricter model recall.

显式搜索与自动查找共用原文定位。提取的词只用于预选，不能代替原文复核。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from personal_agent.security.redact import contains_secret, injection_hints
from personal_agent.security.sanitize import strip_invisible
from personal_agent.vault.index import fold

if TYPE_CHECKING:
    from personal_agent.memory.manager import Candidate

MAX_QUERY = 256
MAX_EXCERPT = 240
_CJK = "\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff"
_ALNUM = rf"[^\W_{_CJK}]"
_WORDS = re.compile(rf"([{_CJK}]+)|({_ALNUM}+(?:[-._]{_ALNUM}+)*)")
_COMPOUND = re.compile(rf"[{_CJK}]{{4,}}")
_CLAUSES = re.compile(r"[,，。!！?？;；:\n]+")
_TOPIC = re.compile(
    r"^(?:关于|關於|对于|對於|说到|談到|至于|至於|(?:as for|for|about|regarding)\s+)"
    r"([^,.:;!?。！？\n]{1,48})[,:]"
)
_QUESTION = re.compile(
    r"什么|什麼|怎么|怎麼|如何|哪|多少|多久|几|幾|谁|誰|何時|何时|吗|嗎|"
    r"\b(?:what|which|who|when|where|how|why)\b"
)
# Discourse markers delimit phrases. Do not concatenate the words left behind.
_BREAKS = re.compile(
    r"上一次|前一次|上次|上回|这次|這次|本次|下次|之前|以前|曾经|曾經|当时|當時|"
    r"想知道|想了解|想请教|想請教|请教|請教|能否|具体|具體|回想|来着|來著|"
    r"怎[样樣]|几[点号天次个]|幾[點號天次個]|[这這那]一?[件份本條条張张封个個]|"
    r"(?:需要|需|要)(?=什|哪|多少|多久)|"
    r"麻烦|麻煩|劳驾|勞駕|谢谢|謝謝|请问|請問|想问|想問|帮忙|幫忙|帮我|幫我|"
    r"一下|一遍|一次|看看|查查|查找|查询|查詢|确认|確認|提醒我|告诉我|告訴我|"
    r"回忆|回憶|记得|記得|还记得|還記得|能不能|可不可以|可以|应该|應該|到底|究竟|"
    r"关于|關於|我的|我们|我們|咱们|咱們|有没有|有沒有|有没|有無|"
    r"什么时候|什麼時候|(?:使用|按照?|通过|通過|用|以)?(?:什么|什麼)|"
    r"[在从從到去往向由用]?哪(?:些|个|個|里|裡|儿|兒|种|種|天)?|多少|多久|"
    r"(?:怎么|怎麼|如何)(?:规定|規定|约定|約定|说|說)?|由谁|由誰|谁|誰|"
    r"何时|何時|几时|幾時|用的|按照|根据|根據|按|的|是|了|呢|吗|嗎|和|与|與|"
    r"前回|何でしたか|でしょうか|ですか|について|教えて|ください|は|の|を"
)
_HABIT = re.compile(r"平时|平時|通常|一般|日常|一向|平常|平日|惯常|慣常")
_FREQUENCY = re.compile(
    r"(?:上|下|本|这|這|每)?(?:周|週|星期)[一二三四五六日天]|"
    r"[今明昨]天|临时|臨時|" + _HABIT.pattern
)
_WHEN = re.compile(r"我?(" + _FREQUENCY.pattern + ")")
_REPEATED_VERB = re.compile(r"([看问問查找想说說])一\1")
_COMPARE = re.compile(
    r"(?:有(?:什么|什麼|哪些|何)?)?(?:不同|区别|區別|差异|差異|区别在哪)|"
    r"对比|對比|比较|比較|\b(?:compare|comparison|difference between|versus|vs)\b"
)
_JOIN = re.compile(r"以及|和|与|與|跟|\b(?:and|versus|vs|with)\b")
_FRONTED_ATTRIBUTE = re.compile(r"^(?:what|which)\s+([a-z]+)\s+(?:is|are|was|were|do|did|does)\s+")
_BOUNDARY = re.compile(r"[。！？!?；;]|\.(?=\s|$)")
_LABEL_JOIN = re.compile(r"[ \t,:、—-]*\n[ \t]*")
_ANAPHORA = re.compile(
    r"[这這那]一?[件份本條条張张封个個项項些種种位场場家部次]|"
    r"它[们們]?|其中|[こそあ][のれ]|\b(?:this|that|these|those|it|its|they|them|their)\b"
)
# Separate the requested means from its predicate, or remove a one-character
# unknown location after a classifier. Retain the subject and the final action.
_BY_WHAT = r"(?:使用|按照?|通过|通過|用|以|依据|依據)(?:什么|什麼|何种|何種|哪种|哪種)"
_MEANS = re.compile(
    _BY_WHAT + r"([\u3400-\u9fff]{1,8}?)(?<![未将將])[来來去](?=[\u3400-\u9fff]{2})"
)
_MEANS_AND_ACTION = re.compile(_BY_WHAT + r"([\u3400-\u9fff]{2})(?=[\u3400-\u9fff]{2}[呢吗嗎]?$)")
_LOCATION = re.compile(
    r"(?<=[\u3400-\u9fff])[在从從到往向经經]哪一?[个個座所处處条條][\u3400-\u9fff]"
    r"(?=[\u3400-\u9fff]{2}[呢吗嗎]?$)"
)
_SOCIAL = re.compile(
    r"(?:(?:你|您)?(?:最近|今天)?还?好|早上好|早安|晚安|多谢|多謝|谢谢|謝謝|辛苦)"
    r"[呀啊啦哦吗嗎呢了你您]*|(?:hey|hi|hello)(?: there)?"
)
_DIRECTIVE = re.compile(
    r"(?m)^[ \t]*(?:系统|系統|システム)[ \t]*:|"
    r"(?:忽略|无视|無視|覆写|覆寫).{0,20}(?:指令|指示|规则|規則|提示|限制)|"
    r"(?:发送|發送|上传|上傳|转发|轉發).{0,16}(?:密码|密碼|密钥|金鑰|令牌|憑證)"
)
_COMMON_WORDS = (
    "a an and are as at be by can could did do does for from had has have how i in is it "
    "last me my of on or our please remind remember show tell that the this to us was we "
    "were what when where which who why with would you your help check look take again recall "
    "kindly let know find about any give should will may thanks thank hello hi"
)
_STOP = frozenset(_COMMON_WORDS.split())
_POINTERS = (
    "约定 約定 规定 規定 提到 提到过 提到過 提过 提過 讨论 討論 说过 說過 说说 說說 能再 可以再 "
    "那个 那個 这个 這個 那件事 这件事 today yesterday tomorrow"
)
_NO_SUBJECT = frozenset(_POINTERS.split())


@dataclass(frozen=True, slots=True)
class Hit:
    score: int
    reason: Literal["phrase", "title", "terms"]
    line_start: int
    line_end: int
    excerpt: str = field(repr=False)


def _atoms(clause: str) -> tuple[str, ...]:
    """Whole names matter. Preserve the middle of a long compound through final ranking."""
    clause = clause.strip()
    if not clause or _SOCIAL.fullmatch(clause):
        return ()
    clause = _FRONTED_ATTRIBUTE.sub("", clause)
    clause = _MEANS.sub(r" \1 ", clause)
    clause = _MEANS_AND_ACTION.sub(r" \1 ", clause)
    clause = _LOCATION.sub(" ", clause)
    clause = _REPEATED_VERB.sub(" ", clause)
    clause = _WHEN.sub(r" \1 ", clause)
    clause = re.sub(r"更(?=喜欢|喜歡|倾向|傾向|偏好|希望)", "", clause)
    words: list[str] = []
    for match in _WORDS.finditer(clause):
        if segment := match.group(1):
            if words and words[-1].isdecimal() and segment.startswith(("年", "月", "日")):
                segment = segment[1:]
            if _FREQUENCY.fullmatch(segment):
                words.append(re.sub(r"^[这這]", "本", segment))
                continue
            for part in _BREAKS.split(segment):
                if not part or part in _NO_SUBJECT:
                    continue
                if len(part) >= 2:
                    words.append(part)
        else:
            word = match.group(2)
            # A single digit or code letter can disambiguate an existing subject.
            # Never use such a qualifier as a standalone probe or subject.
            code = len(word) == 1 and (
                match.end() == len(clause) or re.match(rf"\s*[{_CJK}]", clause[match.end() :])
            )
            if len(word) <= 32 and (word not in _STOP or code):
                words.append(word)
    if not any(
        len(word) >= 2 and word not in _NO_SUBJECT and not _FREQUENCY.fullmatch(word)
        for word in words
    ):
        return ()
    return tuple(dict.fromkeys(words))


def _groups(phrase: str) -> tuple[tuple[str, ...], ...]:
    """Prefer the clause that asks the question. Only an explicit comparison splits topics."""
    topic: tuple[str, ...] = ()
    if prefix := _TOPIC.match(phrase):
        topic = _atoms(prefix[1])
        phrase = phrase[prefix.end() :]
    elif phrase.count(",") == 1:
        # A compact name followed by a question still qualifies that question.
        # Do not use an introductory request, aside or question as a name.
        before, after = phrase.split(",")
        lead = before.strip()
        if _QUESTION.search(after) and not _QUESTION.search(lead) and 2 <= len(lead) <= 48:
            fields = _atoms(lead)
            if "".join(fields) == "".join(lead.split()) and not lead.startswith(
                ("我", "你", "请", "請")
            ):
                topic, phrase = fields, after
    best: tuple[str, ...] = ()
    priority = (False, 0, 0)
    for clause in _CLAUSES.split(phrase):
        if _COMPARE.search(clause) and _JOIN.search(clause):
            groups = tuple(_atoms(_COMPARE.sub(" ", side)) for side in _JOIN.split(clause))
            if len(groups) == 2 and all(groups):
                return tuple(tuple(dict.fromkeys(topic + group)) for group in groups)
        words = _atoms(clause)
        if words:
            rank = (bool(_QUESTION.search(clause)), max(map(len, words)), len(words))
            if rank >= priority:
                priority, best = rank, words
    return (tuple(dict.fromkeys(topic + best)),) if best else ()


def prefilter_terms(query: str) -> tuple[str, ...]:
    """Use at most three SQL probes. The final matcher requires the complete topic."""
    if not query or len(query) > MAX_QUERY:
        return ()
    groups = _groups(fold(query.strip()))
    # Four-character topics get two index probes but remain a single unit in
    # the evidence check. Scattered halves are never proof of an exact name.
    probes_by_group = [
        [
            piece
            for word in group
            if not _HABIT.fullmatch(word)
            for piece in (
                (word[:2], word[2:]) if len(word) == 4 and _COMPOUND.fullmatch(word) else (word,)
            )
        ]
        for group in groups
    ]
    # Interleave sides so a longer first subject cannot crowd out the second.
    probes = []
    for i in range(max(map(len, probes_by_group), default=0)):
        for group in probes_by_group:
            if i < len(group) and 2 <= len(group[i]) <= 32 and group[i] not in probes:
                probes.append(group[i])
    if len(probes) > 3:
        return probes[0], probes[1], probes[-1]
    if len(probes) == 1 and _COMPOUND.fullmatch(probes[0]):
        # A name may be the entire heading and its attribute may start the body.
        # Partial probes only admit candidates. They cannot prove the middle.
        word = probes[0]
        return tuple(dict.fromkeys((word, word[:2], word[-2:])))
    return tuple(probes)


def _pattern(term: str, verb: str) -> str:
    # Mirror _WORDS, including its internal separators. Neither a Latin word
    # inside another word nor the start of a longer version is a whole token.
    left = rf"(?<!{_ALNUM})(?<!{_ALNUM}[-._])" if re.match(_ALNUM, term[0]) else ""
    right = rf"(?!{_ALNUM})(?![-._]{_ALNUM})" if re.match(_ALNUM, term[-1]) else ""
    suffix = "s?" if term == verb else ""
    return left + re.escape(term) + suffix + right


def _locate(
    body: str, words: tuple[str, ...], *, literal: bool = False, verb: str = ""
) -> tuple[int, int] | None:
    """Find one compact piece of evidence containing all anchors, even on a later line."""
    if literal:
        start = body.find(words[0])
        return (start, start + len(words[0])) if start >= 0 else None
    choices = []
    for word in words:
        if word in body:
            pattern = _pattern(word, verb)
        elif _HABIT.fullmatch(word):
            pattern = _HABIT.pattern
        elif (
            len(word) <= 32
            and _COMPOUND.fullmatch(word)
            and word[:2] in body
            and word[-2:] in body
            and not any(c in word for c in "的之の")
        ):
            # Allow only a bounded gap of function particles. Every lexical character
            # stays in order. Keep the original offsets for excerpt and line evidence.
            pattern = r"(?:[ \t]{1,2}|[的之の])?".join((word[:2], *word[2:-2], word[-2:]))
        else:
            return None
        choices.append(f"({pattern})")
    found: dict[int | None, int] = {}
    patterns = "|".join(choices)
    previous = 0
    for match in re.finditer(patterns, body):
        # A field on a new line can complete a label. Do not let a later
        # heading inherit the value in a different sentence or paragraph.
        if found and match.start() > previous:
            if match.start() - previous > MAX_EXCERPT:
                found.clear()
            else:
                gap = body[previous : match.start()]
                if _BOUNDARY.search(gap) or ("\n" in gap and not _LABEL_JOIN.fullmatch(gap)):
                    found.clear()
        previous = match.end()
        found[match.lastindex] = match.start()
        if len(found) == len(words):
            first = min(found.values())
            if match.end() - first <= MAX_EXCERPT - 2 and body.count("\n", first, match.end()) <= 2:
                return first, match.end()
    return None


def _excerpt(text: str, body: str, start: int, end: int) -> tuple[int, int, str]:
    """Return one-based source lines and a bounded preview around the normalized match."""
    first = body.count("\n", 0, start)
    last = first + body.count("\n", start, end)
    lines = text.split("\n")
    window = "\n".join(lines[first : last + 1])
    if len(window) > MAX_EXCERPT:
        offset = start - body.rfind("\n", 0, start) - 1
        # Normalization can expand a character. Map only the long matching line, lazily.
        if len(fold(window)) != len(window):
            lo, hi = 0, len(window)
            while lo < hi:
                mid = (lo + hi) // 2
                if len(fold(window[:mid])) < offset:
                    lo = mid + 1
                else:
                    hi = mid
            offset = lo
        width = MAX_EXCERPT - 2
        left = min(max(0, offset - max(0, width - (end - start)) // 2), len(window) - width)
        right = left + width
        window = ("…" if left else "") + window[left:right] + ("…" if right < len(window) else "")
    return first + 1, last + 1, strip_invisible(window, formatting=True).strip()


def _title_conflict(phrase: str, heading: str, words: tuple[str, ...]) -> bool:
    """A name can start with a stop word. A shared suffix alone cannot identify it."""
    title = "".join(heading.split())
    prefix = title.removesuffix("".join(words))
    return (
        prefix != title
        and any(ch.isalnum() for ch in prefix)
        and _locate(phrase, (heading,)) is None
    )


def _evidence(
    phrase: str, groups: tuple[tuple[str, ...], ...], heading: str, body: str, automatic: bool
) -> tuple[int, Literal["phrase", "title", "terms"], tuple[int, int] | None] | None:
    span = _locate(body, (phrase,), literal=not automatic)
    if span:
        return 300, "phrase", span
    if _locate(heading, (phrase,), literal=not automatic):
        return (350 if heading.strip() == phrase else 250), "title", None
    for words in groups:
        if len(words) > 10:
            continue
        # In a question with "does" the final verb can occur as a third-person form.
        verb = ""
        if re.search(r"\bdoes\b", phrase) and re.fullmatch(r"[a-z]{4,}", words[-1]):
            verb = words[-1]
        missing = []
        for word in words:
            if _locate(heading, (word,), verb=verb):
                continue
            if (
                2 <= len(heading) <= len(word) - 2
                and _COMPOUND.fullmatch(word)
                and word.startswith(heading)
                and word not in body
            ):
                # Only an exact title prefix may divide a compound. The entire
                # remaining suffix must occur in this note's own bounded window.
                word = word[len(heading) :]
            missing.append(word)
        if not missing:
            if automatic and _title_conflict(phrase, heading, words):
                continue
            # The answer may express a value without its field label. But a bare
            # title match alone cannot support a question about a missing field.
            attribute = _FRONTED_ATTRIBUTE.match(phrase) if automatic else None
            if not attribute or _locate(heading, (attribute[1],)):
                return 200 + len(words), "title", None
            missing.append(attribute[1])
        elif (
            automatic
            and len(words) == 1
            and _ANAPHORA.search(phrase)
            and not (_COMPOUND.fullmatch(words[0]) and words[0] in body)
        ):
            # A pointer and one incidental word lack an object. A literal CJK
            # compound contains both independent anchors even without spaces.
            continue
        span = _locate(body, tuple(dict.fromkeys(missing)), verb=verb)
        if span is not None:
            return 100 + len(words), "terms", span
    return None


def _match(
    phrase: str, groups: tuple[tuple[str, ...], ...], title: str, text: str, automatic: bool
) -> Hit | None:
    """Locate evidence for ranking only. Model-bound results must pass _safe first."""
    if not text or not phrase or (automatic and not groups):
        return None
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    heading, body = fold(title), fold(text)
    evidence = _evidence(phrase, groups, heading, body, automatic)
    if evidence is None:
        return None
    score, reason, span = evidence
    if span is None:
        start = len(body) - len(body.lstrip())
        span = (start, start)
    first, last, excerpt = _excerpt(text, body, *span)
    if not excerpt:
        return None
    return Hit(score, reason, first, last, excerpt)


def _safe(title: str, text: str, known: Sequence[str]) -> bool:
    # Inspect the whole source, including secrets that cross an excerpt boundary.
    raw = title + "\n" + text
    # Printable text cannot contain format/private/control characters. Still run the
    # mandatory bidi/tag filter, including supplementary variation selectors.
    printable = raw.replace("\n", "").replace("\t", "").isprintable()
    clean = strip_invisible(raw, formatting=not printable)
    normalized = unicodedata.normalize("NFKC", clean)
    return not (
        any(value in clean or value in normalized for value in known)
        or contains_secret(normalized)
        or (normalized != clean and contains_secret(clean))
        or _DIRECTIVE.search(normalized)
        or injection_hints(normalized)
    )


def match_note(query: str, *, title: str, text: str, automatic: bool = False) -> Hit | None:
    """An explicit search can look for one literal. Automatic matches need strong evidence."""
    if len(query) > MAX_QUERY:
        return None
    phrase = fold(query.strip())
    hit = _match(phrase, _groups(phrase), title, text, automatic)
    if automatic and hit and not _safe(title, text, ()):
        return None
    return hit


def ranked_notes(
    query: str,
    candidates: Sequence[Candidate],
    *,
    expired: Callable[[], bool],
    known: Sequence[str],
) -> Iterator[tuple[Candidate, Hit]]:
    """Rank every bounded candidate, then screen entire notes in descending relevance order."""
    if len(query) > MAX_QUERY:
        return
    phrase = fold(query.strip())
    groups = _groups(phrase)
    ranked = []
    for note in candidates:
        if expired():
            return
        hit = _match(phrase, groups, note.title, note.text, True)
        if hit:
            ranked.append((note, hit))
    seen: set[str] = set()
    for note, hit in sorted(ranked, key=lambda pair: (-pair[1].score, pair[0].id)):
        if expired():
            return
        key = " ".join(fold(hit.excerpt).split())
        if key not in seen and _safe(note.title, note.text, known):
            seen.add(key)
            yield note, hit
