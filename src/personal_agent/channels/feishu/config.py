"""Configuration for the private Feishu application bot."""

from typing import Literal

from pydantic import BaseModel, ConfigDict

APP_ID_ENV = "FEISHU_APP_ID"
APP_SECRET_ENV = "FEISHU_APP_SECRET"  # noqa: S105 - environment variable name
OWNER_ENV = "FEISHU_OWNER_OPEN_ID"
REQUIRED_ENV = (APP_ID_ENV, APP_SECRET_ENV, OWNER_ENV)


class FeishuConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    region: Literal["feishu", "lark"] = "feishu"
    stream_responses: bool = True

    @property
    def domain(self) -> str:
        return "open.feishu.cn" if self.region == "feishu" else "open.larksuite.com"
