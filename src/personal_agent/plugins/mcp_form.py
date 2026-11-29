"""An MCP elicitation form, as a question one chat line can answer.

A server that needs a value from the owner describes it as a small form: a few fields, each a
string, a number, a yes/no, or a pick from a list (the specification allows nothing nested). The
owner is on a phone, in a terminal, or in a web page, with one line to answer in. This module
turns the form into a short description of what is wanted, and the line the owner writes back into
the values the server asked for, or into a plain reason why the line cannot be used.

The form is the server's text. What it says (titles, descriptions, choices) is shortened and shown;
it is never treated as an instruction here, and its values are never guessed: a field the owner did
not answer is left to its default, or the owner is asked again.

MCP 的 elicitation 表单，变成一行聊天就能回答的问题。

服务器需要主人给一个值时，会把它描述成一张小表单：几个字段，每个是字符串、数字、是非，或者从列表里
选一个（规范不允许嵌套）。主人在手机上、终端里或网页里，只有一行可以用来回答。这个模块把表单变成一段
简短的、说明要什么的描述，再把主人写回来的那一行，变成服务器要的值，或者变成一句明白的、说明这一行为
什么用不了的话。

表单是服务器的文字。它写的东西（标题、描述、选项）会被缩短后展示出来；在这里绝不会被当作指令，它的值
也绝不会靠猜：主人没回答的字段，留给它的默认值，或者再问主人一次。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal

MAX_FIELDS = 12
MAX_OPTIONS = 40
NAME_CHARS = 40
TITLE_CHARS = 80
HELP_CHARS = 120
MAX_ANSWER_CHARS = 2000

Kind = Literal["text", "integer", "number", "yes_no", "one_of", "some_of"]
Value = str | int | float | bool | list[str]

YES = frozenset({"y", "yes", "true", "1", "on"})
NO = frozenset({"n", "no", "false", "0", "off"})
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_LABELLED = re.compile(r"^\s*([^=:\n;]{1,60}?)\s*[=:]\s*(.*)$", re.S)
_NAME = re.compile(r"^\w[\w .\-/]{0,39}$")
MAX_VALUE_CHARS = 80
_FORMATS = frozenset({"email", "uri", "date", "date-time"})


class FormProblem(ValueError):
    """Why a form, or an answer to it, cannot be used. The text is written for the owner.

    一个表单、或对它的回答为什么用不了。文字是写给主人看的。
    """


def _short(text: Any, limit: int) -> str:
    one = " ".join(str(text or "").split())
    return one if len(one) <= limit else one[: limit - 1] + "…"


@dataclass(frozen=True)
class Option:
    value: str
    """What is sent back to the server, exactly as it wrote it."""
    label: str

    @property
    def shown(self) -> str:
        """The value as the owner reads it: short, on one line, nothing that breaks a code span.

        主人读到的值的样子：很短，只占一行，没有任何会破坏行内代码的东西。
        """
        return _short(self.value, 40).replace("`", "'")


@dataclass(frozen=True)
class Field:
    name: str
    kind: Kind
    title: str = ""
    help: str = ""
    required: bool = False
    options: tuple[Option, ...] = ()
    default: Value | None = None
    low: float | None = None
    high: float | None = None
    min_len: int | None = None
    max_len: int | None = None
    format: str = ""

    # ---- what the owner is told ----------------------------------------------------------
    # ---- 告诉主人的话 ----
    def describe(self) -> str:
        """One field in a few words, e.g. `env: staging | production`.

        用几个词描述一个字段，例如 `env: staging | production`。
        """
        label = _short(self.title, TITLE_CHARS)
        head = self.name if not label or label == self.name else f"{self.name} ({label})"
        if self.kind in ("one_of", "some_of"):
            choices = " | ".join(o.shown if o.value == o.label else o.label for o in self.options)
            what = choices if self.kind == "one_of" else f"any of {choices}, comma separated"
        else:
            what = {
                "text": "text",
                "integer": "a whole number",
                "number": "a number",
                "yes_no": "yes or no",
            }[self.kind]
            if self.format:
                what += f" ({self.format})"
            bounds = self._bounds()
            if bounds:
                what += f", {bounds}"
        parts = [f"{head}: {what}"]
        if not self.required or self.default is not None:
            parts.append(
                f"default {self._shown(self.default)}" if self.default is not None else "optional"
            )
        if self.help:
            parts.append(_short(self.help, HELP_CHARS))
        return ", ".join(parts)

    def _bounds(self) -> str:
        if self.kind in ("integer", "number") and (self.low is not None or self.high is not None):
            if self.low is not None and self.high is not None:
                return f"{self.low:g} to {self.high:g}"
            return f"at least {self.low:g}" if self.low is not None else f"at most {self.high:g}"
        if self.kind == "text" and (self.min_len is not None or self.max_len is not None):
            if self.min_len is not None and self.max_len is not None:
                return f"{self.min_len} to {self.max_len} characters"
            if self.min_len is not None:
                return f"at least {self.min_len} characters"
            return f"at most {self.max_len} characters"
        return ""

    def _shown(self, value: Value | None) -> str:
        if isinstance(value, bool):
            return "yes" if value else "no"
        if isinstance(value, list):
            return ", ".join(value)
        return _short(value, 60)

    def example(self) -> str:
        if self.kind in ("one_of", "some_of") and self.options:
            return self.options[0].shown
        return {"yes_no": "yes", "integer": "3", "number": "3.5"}.get(self.kind, "your answer")

    # ---- reading an answer ---------------------------------------------------------------
    # ---- 读一个回答 ----
    def parse(self, raw: str) -> Value:
        text = raw.strip()
        if self.kind == "yes_no":
            word = text.lower()
            if word in YES:
                return True
            if word in NO:
                return False
            raise FormProblem(f"{self.name}: answer yes or no")
        if self.kind in ("integer", "number"):
            return self._number(text)
        if self.kind == "one_of":
            return self._pick(text)
        if self.kind == "some_of":
            wanted = [part.strip() for part in text.split(",") if part.strip()]
            if not wanted:
                raise FormProblem(f"{self.name}: name at least one choice")
            picked: list[str] = []
            for part in wanted:
                value = self._pick(part)
                if value not in picked:
                    picked.append(value)
            return picked
        return self._string(text)

    def _number(self, text: str) -> int | float:
        try:
            number: int | float = int(text) if self.kind == "integer" else float(text)
        except ValueError:
            kind = "a whole number" if self.kind == "integer" else "a number"
            raise FormProblem(f"{self.name}: {text[:40]!r} is not {kind}") from None
        if number != number or number in (float("inf"), float("-inf")):
            raise FormProblem(f"{self.name}: that is not a usable number")
        if self.low is not None and number < self.low:
            raise FormProblem(f"{self.name}: at least {self.low:g}")
        if self.high is not None and number > self.high:
            raise FormProblem(f"{self.name}: at most {self.high:g}")
        return number

    def _pick(self, text: str) -> str:
        lowered = text.lower()
        for option in self.options:
            if text == option.value:
                return option.value
        for option in self.options:
            if lowered in (option.value.lower(), option.label.lower()):
                return option.value
        if text.isdigit() and 1 <= int(text) <= len(self.options):
            # "2" picks the second one: a short answer on a phone.
            # “2”选第二个：在手机上，一个很短的回答。
            return self.options[int(text) - 1].value
        raise FormProblem(
            f"{self.name}: {text[:40]!r} is not one of "
            + ", ".join(o.shown for o in self.options[:10])
        )

    def _string(self, text: str) -> str:
        if self.min_len is not None and len(text) < self.min_len:
            raise FormProblem(f"{self.name}: at least {self.min_len} characters")
        if self.max_len is not None and len(text) > self.max_len:
            raise FormProblem(f"{self.name}: at most {self.max_len} characters")
        if self.format == "email" and not _EMAIL.match(text):
            raise FormProblem(f"{self.name}: that is not an email address")
        if self.format == "uri" and "://" not in text:
            raise FormProblem(f"{self.name}: that is not a web address")
        try:
            if self.format == "date":
                date.fromisoformat(text)
            elif self.format == "date-time":
                datetime.fromisoformat(text)
        except ValueError:
            raise FormProblem(f"{self.name}: write it as {self.format} (e.g. 2026-11-29)") from None
        return text


@dataclass(frozen=True)
class Form:
    fields: tuple[Field, ...]

    def describe(self) -> str:
        return "; ".join(f.describe() for f in self.fields)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(f.name for f in self.fields)

    @property
    def answerable_as_is(self) -> bool:
        """Nothing is needed from the owner: every field has a default or may stay empty.

        不需要主人给任何东西：每个字段要么有默认值，要么可以留空。
        """
        return all(f.default is not None or not f.required for f in self.fields)

    def example(self) -> str:
        """What an answer looks like, for the line that tells the owner how to write one.

        一个回答是什么样子，用在告诉主人怎么写的那一行里。
        """
        if not self.fields:
            return ""
        if len(self.fields) == 1:
            return self.fields[0].example()
        return "; ".join(f"{f.name}={f.example()}" for f in self.fields[:3])

    def read(self, answer: str) -> dict[str, Value]:
        """The values the owner's line stands for. Raises `FormProblem` when it cannot be used.

        主人写的那一行所代表的值。用不了的时候抛出 `FormProblem`。
        """
        text = answer.strip()
        if len(text) > MAX_ANSWER_CHARS:
            raise FormProblem("that answer is too long")
        given: dict[str, str] = {}
        if text:
            if len(self.fields) == 1 and self._label_of(text) is None:
                given[self.fields[0].name] = text
            else:
                given = self._pairs(text)
        values: dict[str, Value] = {}
        for field in self.fields:
            if field.name in given:
                values[field.name] = field.parse(given[field.name])
            elif field.default is not None:
                values[field.name] = field.default
            elif field.kind == "yes_no" and not text and len(self.fields) == 1:
                values[field.name] = True  # a bare "approve" says yes / 一个单独的“批准”，就是同意
            elif field.required:
                raise FormProblem(f"{field.name} is missing")
        return values

    def _label_of(self, text: str) -> Field | None:
        match = _LABELLED.match(text)
        return self._field_named(match.group(1)) if match else None

    def _field_named(self, label: str) -> Field | None:
        wanted = label.strip().lower()
        for field in self.fields:
            if wanted in (field.name.lower(), field.title.strip().lower()):
                return field
        return None

    def _pairs(self, text: str) -> dict[str, str]:
        chunks = [c for c in re.split(r"[\n;]+", text) if c.strip()]
        given: dict[str, str] = {}
        for chunk in chunks:
            match = _LABELLED.match(chunk)
            if match is None:
                raise FormProblem(
                    f"write each answer as name=value ({', '.join(self.names[:6])}); "
                    f"{chunk.strip()[:30]!r} was not"
                )
            field = self._field_named(match.group(1))
            if field is None:
                raise FormProblem(
                    f"there is no field {match.group(1).strip()[:30]!r} "
                    f"(the fields are {', '.join(self.names[:6])})"
                )
            given[field.name] = match.group(2)
        return given


# ---- reading the form the server sends -----------------------------------------------------------
# ---- 读服务器发来的表单 ----
def _options(spec: dict[str, Any]) -> tuple[Option, ...] | None:
    """The choices a field offers (`enum` with optional `enumNames`, or `oneOf`/`anyOf` of
    `const` with a `title`), or None if it offers none.

    一个字段提供的选项（带可选 `enumNames` 的 `enum`，或者由带 `title` 的 `const` 组成的
    `oneOf`/`anyOf`），没有提供就返回 None。
    """
    names = spec.get("enumNames")
    if isinstance(spec.get("enum"), list):
        values = spec["enum"]
        if not all(isinstance(v, str) and 0 < len(v) <= MAX_VALUE_CHARS for v in values):
            raise FormProblem("a choice is not short text")
        labels = [str(n) for n in names] if isinstance(names, list) else values
        if len(labels) != len(values):
            labels = values
        return tuple(
            Option(v, _short(label, TITLE_CHARS)) for v, label in zip(values, labels, strict=True)
        )
    for key in ("oneOf", "anyOf"):
        entries = spec.get(key)
        if not (
            isinstance(entries, list) and entries and all(isinstance(e, dict) for e in entries)
        ):
            continue
        if all("const" in e for e in entries):
            if not all(
                isinstance(e["const"], str) and 0 < len(e["const"]) <= MAX_VALUE_CHARS
                for e in entries
            ):
                raise FormProblem("a choice is not short text")
            return tuple(
                Option(e["const"], _short(e.get("title", e["const"]), TITLE_CHARS)) for e in entries
            )
    return None


def _number_of(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _default(spec: dict[str, Any], kind: Kind) -> Value | None:
    value = spec.get("default")
    if kind == "yes_no" and isinstance(value, bool):
        return value
    if kind in ("integer", "number") and isinstance(value, int | float):
        return value if not isinstance(value, bool) else None
    if kind in ("text", "one_of") and isinstance(value, str):
        return value
    if kind == "some_of" and isinstance(value, list):
        return [v for v in value if isinstance(v, str)]
    return None


def _field(name: str, spec: dict[str, Any], required: bool) -> Field:
    if not _NAME.match(name):
        # The name is the key the server reads the answer under, so it cannot be shortened or
        # cleaned for display; one that cannot be shown as it is, is not asked.
        # 名字是服务器读取回答时用的键，所以不能为了显示而缩短或清理；一个没法原样显示的名字，就不问。
        raise FormProblem(f"field {name[:20]!r} has a name that cannot be shown safely")
    kind_name = spec.get("type")
    options = _options(spec)
    kind: Kind
    if kind_name == "array":
        items = spec.get("items")
        options = _options(items) if isinstance(items, dict) else None
        if not options:
            raise FormProblem(f"field {name!r} is a list the owner cannot choose from")
        kind = "some_of"
    elif options is not None and kind_name in ("string", None):
        kind = "one_of"
    elif kind_name == "string":
        kind = "text"
    elif kind_name == "integer":
        kind = "integer"
    elif kind_name == "number":
        kind = "number"
    elif kind_name == "boolean":
        kind = "yes_no"
    else:
        raise FormProblem(
            f"field {name!r} has a kind this client cannot ask for ({_short(kind_name, 20)!r})"
        )
    if options is not None and len(options) > MAX_OPTIONS:
        options = options[:MAX_OPTIONS]
    return Field(
        name=name,
        kind=kind,
        title=_short(spec.get("title"), TITLE_CHARS),
        help=_short(spec.get("description"), HELP_CHARS),
        required=required,
        options=options or (),
        default=_default(spec, kind),
        low=_number_of(spec.get("minimum")),
        high=_number_of(spec.get("maximum")),
        min_len=spec.get("minLength") if isinstance(spec.get("minLength"), int) else None,
        max_len=spec.get("maxLength") if isinstance(spec.get("maxLength"), int) else None,
        format=str(spec.get("format")) if kind == "text" and spec.get("format") in _FORMATS else "",
    )


def parse_form(schema: dict[str, Any]) -> Form:
    """The form a server described, or `FormProblem` if it asks for more than a chat line can carry
    (nested objects, a list of free text, too many fields).

    服务器描述的表单；如果它要的东西，超过了一行聊天能承载的（嵌套对象、自由文本的列表、字段太多），
    就抛出 `FormProblem`。
    """
    properties = schema.get("properties") or {}
    if not isinstance(properties, dict):
        raise FormProblem("the form's fields are not described")
    if len(properties) > MAX_FIELDS:
        raise FormProblem(f"the form has {len(properties)} fields; at most {MAX_FIELDS} fit")
    required = {str(n) for n in schema.get("required") or [] if isinstance(n, str)}
    fields = []
    for name, spec in properties.items():
        if not isinstance(spec, dict):
            raise FormProblem(f"field {str(name)[:40]!r} is not described")
        fields.append(_field(str(name), spec, str(name) in required))
    return Form(tuple(fields))
