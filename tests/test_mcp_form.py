"""A server's question as one line of chat: what the form says, and what the owner's line means.

服务器的问题变成一行聊天：表单在说什么，主人写的那一行又是什么意思。
"""

from __future__ import annotations

import pytest

from personal_agent.plugins.mcp_form import (
    MAX_ANSWER_CHARS,
    MAX_FIELDS,
    MAX_OPTIONS,
    FormProblem,
    parse_form,
)


def form(**properties):
    """A form from fields written as `name=spec`; `required` lists the names that must be answered.

    用 `name=spec` 写字段的表单；`required` 列出必须回答的名字。
    """
    required = properties.pop("required", None)
    schema: dict = {"type": "object", "properties": properties}
    if required is not None:
        schema["required"] = required
    return parse_form(schema)


ENV = {"type": "string", "enum": ["staging", "production"], "title": "Environment"}


# ---- reading the form ---------------------------------------------------------------------------
# ---- 读表单 ----
def test_every_kind_of_field_the_specification_allows_is_understood():
    f = form(
        who={"type": "string", "title": "Your name", "minLength": 2, "maxLength": 20},
        count={"type": "integer", "minimum": 1, "maximum": 5},
        ratio={"type": "number"},
        sure={"type": "boolean", "default": True},
        env=ENV,
        pick={"type": "string", "oneOf": [{"const": "a", "title": "Alpha"}, {"const": "b"}]},
        some={"type": "array", "items": {"enum": ["x", "y", "z"]}},
        required=["who", "count"],
    )
    kinds = {x.name: x.kind for x in f.fields}
    assert kinds == {
        "who": "text",
        "count": "integer",
        "ratio": "number",
        "sure": "yes_no",
        "env": "one_of",
        "pick": "one_of",
        "some": "some_of",
    }
    assert f.names == ("who", "count", "ratio", "sure", "env", "pick", "some")
    assert [x.required for x in f.fields[:3]] == [True, True, False]


def test_the_form_is_described_in_a_line_the_owner_can_read():
    f = form(
        env=ENV,
        count={"type": "integer", "minimum": 1, "maximum": 5, "description": "How many"},
        note={"type": "string"},
        required=["env", "count"],
    )
    text = f.describe()
    assert "env (Environment): staging | production" in text
    assert "count: a whole number, 1 to 5, How many" in text
    assert "note: text, optional" in text


def test_a_default_and_a_bound_are_part_of_the_description():
    f = form(
        a={"type": "number", "minimum": 0.5},
        b={"type": "string", "maxLength": 9, "default": "hi"},
        c={"type": "boolean", "default": False},
        d={"type": "string", "format": "email"},
        e={"type": "array", "items": {"enum": ["p", "q"]}, "default": ["p"]},
    )
    text = f.describe()
    assert "a: a number, at least 0.5, optional" in text
    assert "b: text, at most 9 characters, default hi" in text
    assert "c: yes or no, default no" in text
    assert "d: text (email), optional" in text
    assert "e: any of p | q, comma separated, default p" in text


def test_choices_with_names_show_the_names_and_send_the_values():
    f = form(
        pick={
            "type": "string",
            "enum": ["p1", "p2"],
            "enumNames": ["Plan one", "Plan two"],
        }
    )
    assert "Plan one | Plan two" in f.describe()
    assert f.read("Plan two") == {"pick": "p2"}
    assert f.read("p1") == {"pick": "p1"}


def test_an_example_answer_is_one_the_form_would_accept():
    for spec in (
        {"type": "string"},
        {"type": "integer"},
        {"type": "number"},
        {"type": "boolean"},
        ENV,
    ):
        one = form(x=spec, required=["x"])
        assert one.read(one.example())
    two = form(a=ENV, b={"type": "integer"}, c={"type": "boolean"}, required=["a", "b", "c"])
    assert two.read(two.example()) == {"a": "staging", "b": 3, "c": True}
    assert form().example() == ""


def test_a_form_nobody_has_to_fill_in_can_be_answered_as_it_is():
    assert form(a={"type": "string"}).answerable_as_is
    assert form(a={"type": "string", "default": "x"}, required=["a"]).answerable_as_is
    assert not form(a={"type": "string"}, required=["a"]).answerable_as_is
    assert form().answerable_as_is


# ---- forms that cannot be asked ---------------------------------------------------------------
# ---- 没法问的表单 ----
@pytest.mark.parametrize(
    "schema, why",
    [
        ({"properties": {"a": {"type": "object"}}}, "kind this client cannot ask"),
        (
            {"properties": {"a": {"type": "array", "items": {"type": "string"}}}},
            "cannot choose from",
        ),
        ({"properties": {"a": "text"}}, "is not described"),
        ({"properties": {"a b!": {"type": "string"}}}, "cannot be shown safely"),
        ({"properties": {"a": {"type": "string", "enum": [1, 2]}}}, "not short text"),
        ({"properties": {"a": {"type": "string", "enum": ["x" * 90]}}}, "not short text"),
        ({"properties": "nope"}, "not described"),
    ],
)
def test_a_form_that_a_chat_line_cannot_carry_is_refused_with_a_reason(schema, why):
    with pytest.raises(FormProblem, match=why):
        parse_form(schema)


def test_too_many_fields_do_not_fit_one_line():
    many = {f"f{i}": {"type": "string"} for i in range(MAX_FIELDS + 1)}
    with pytest.raises(FormProblem, match="at most"):
        parse_form({"properties": many})
    assert (
        len(parse_form({"properties": dict(list(many.items())[:MAX_FIELDS])}).fields) == MAX_FIELDS
    )


def test_a_long_list_of_choices_is_cut_to_what_can_be_shown():
    values = [f"v{i}" for i in range(MAX_OPTIONS + 10)]
    f = form(x={"type": "string", "enum": values})
    assert len(f.fields[0].options) == MAX_OPTIONS


def test_what_a_server_writes_is_shortened_and_cleaned_before_it_is_shown():
    f = form(
        x={
            "type": "string",
            "title": "T" * 200,
            "description": "line one\n\nline two " + "d" * 400,
            "enum": ["a`b", "ok"],
        }
    )
    text = f.describe()
    assert "\n" not in text and len(text) < 400 and "…" in text
    assert "a'b" in text and "`" not in text


# ---- reading the owner's line -------------------------------------------------------------------
# ---- 读主人写的那一行 ----
def test_one_field_takes_the_bare_answer():
    assert form(n={"type": "string"}, required=["n"]).read("  alpha ") == {"n": "alpha"}
    assert form(n={"type": "integer"}, required=["n"]).read("42") == {"n": 42}
    assert form(n={"type": "number"}, required=["n"]).read("2.5") == {"n": 2.5}


def test_several_fields_take_name_equals_value_split_by_semicolons_or_lines():
    f = form(a={"type": "string"}, b={"type": "integer"}, c=ENV, required=["a", "b", "c"])
    assert f.read("a=x; b=2; c=staging") == {"a": "x", "b": 2, "c": "staging"}
    assert f.read("a: x\nb: 2\nc: 2") == {"a": "x", "b": 2, "c": "production"}


def test_a_field_may_be_called_by_its_title():
    f = form(a={"type": "string", "title": "Your name"}, b={"type": "boolean"}, required=["a", "b"])
    assert f.read("your name = Ann; b=yes") == {"a": "Ann", "b": True}


def test_what_is_not_answered_is_left_to_its_default_or_left_out():
    f = form(a={"type": "string", "default": "d"}, b={"type": "string"}, c={"type": "string"})
    assert f.read("") == {"a": "d"}
    assert f.read("b=x") == {"a": "d", "b": "x"}


def test_a_required_field_that_was_not_answered_is_asked_again_by_name():
    f = form(a={"type": "string"}, b={"type": "string"}, required=["a", "b"])
    with pytest.raises(FormProblem, match="b is missing"):
        f.read("a=x")


def test_a_bare_yes_to_a_single_yes_no_question_is_enough():
    ask = form(ok={"type": "boolean"}, required=["ok"])
    assert ask.read("") == {"ok": True}
    assert ask.read("no") == {"ok": False}
    assert ask.read("YES") == {"ok": True}
    with pytest.raises(FormProblem, match="yes or no"):
        ask.read("maybe")


@pytest.mark.parametrize(
    "word, value",
    [("y", True), ("on", True), ("1", True), ("n", False), ("off", False), ("0", False)],
)
def test_the_usual_ways_of_saying_yes_or_no(word, value):
    assert form(ok={"type": "boolean"}, required=["ok"]).read(word) == {"ok": value}


def test_numbers_are_checked_against_their_bounds():
    f = form(n={"type": "integer", "minimum": 1, "maximum": 5}, required=["n"])
    assert f.read("5") == {"n": 5}
    for bad, why in (
        ("0", "at least 1"),
        ("6", "at most 5"),
        ("two", "whole number"),
        ("2.5", "whole number"),
    ):
        with pytest.raises(FormProblem, match=why):
            f.read(bad)
    for bad in ("nan", "inf", "-inf"):
        with pytest.raises(FormProblem):
            form(n={"type": "number"}, required=["n"]).read(bad)


def test_a_choice_is_a_value_a_name_a_number_or_the_value_in_any_case():
    f = form(env=ENV, required=["env"])
    assert f.read("production") == {"env": "production"}
    assert f.read("Production") == {"env": "production"}
    assert f.read("1") == {"env": "staging"}
    assert f.read("2") == {"env": "production"}
    with pytest.raises(FormProblem, match="is not one of staging, production"):
        f.read("3")
    with pytest.raises(FormProblem, match="is not one of"):
        f.read("0")  # the first is 1: a zero must not wrap round to the last
    with pytest.raises(FormProblem, match="is not one of"):
        f.read("dev")
    with pytest.raises(FormProblem, match="is not one of"):
        f.read("Environment")  # the field's own title is not one of its choices


def test_several_choices_are_comma_separated_and_never_repeated():
    f = form(some={"type": "array", "items": {"enum": ["x", "y", "z"]}}, required=["some"])
    assert f.read("x, z") == {"some": ["x", "z"]}
    assert f.read("1,1,2") == {"some": ["x", "y"]}
    with pytest.raises(FormProblem, match="at least one"):
        f.read(" , ")


def test_text_is_checked_for_length_and_format():
    f = form(
        a={"type": "string", "minLength": 3, "maxLength": 5},
        e={"type": "string", "format": "email"},
        u={"type": "string", "format": "uri"},
        d={"type": "string", "format": "date"},
        t={"type": "string", "format": "date-time"},
    )
    assert f.read("a=abcd") == {"a": "abcd"}
    for answer, why in (
        ("a=ab", "at least 3"),
        ("a=abcdef", "at most 5"),
        ("e=nobody", "not an email"),
        ("u=example.com", "not a web address"),
        ("d=29/11/2026", "date"),
        ("t=tomorrow", "date-time"),
    ):
        with pytest.raises(FormProblem, match=why):
            f.read(answer)
    assert f.read("e=a@b.co; u=https://x.y; d=2026-11-29; t=2026-11-29T10:00:00")


def test_a_line_that_does_not_fit_the_form_says_what_would():
    f = form(a={"type": "string"}, b={"type": "string"}, required=["a", "b"])
    with pytest.raises(FormProblem, match="name=value"):
        f.read("just words")
    with pytest.raises(FormProblem, match="there is no field 'zzz'"):
        f.read("zzz=1")


def test_an_answer_that_is_too_long_is_not_read_at_all():
    with pytest.raises(FormProblem, match="too long"):
        form(a={"type": "string"}).read("x" * (MAX_ANSWER_CHARS + 1))


def test_a_value_with_an_equals_sign_in_it_stays_whole_for_a_single_text_field():
    f = form(q={"type": "string"}, required=["q"])
    assert f.read("some words") == {"q": "some words"}
    assert f.read("a=b") == {"q": "a=b"}  # "a" is not a field here: the whole line is the answer
    assert f.read("q=a=b") == {"q": "a=b"}  # "q" is: what follows the first sign is the answer
