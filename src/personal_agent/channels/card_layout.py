"""Validated, channel-neutral layout for model-generated reply cards."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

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
