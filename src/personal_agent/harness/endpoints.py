"""Resolve configured provider boundaries without constructing clients or making requests.

The CLI's preflight checks and the actual clients use the same rules. Speech may override its
endpoint and credential independently; omitting both retains the original shared-endpoint setup.

解析配置里的服务商边界，不构造客户端，也不发请求。

CLI 的预检和真正的客户端，用同样的规则。语音可以独立地覆盖它的端点和凭据；两者都省略，就保持最初的共
用端点设置。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from urllib.parse import urlsplit

from personal_agent.config import MediaConfig, ModelConfig

DEFAULT_KEY_ENV = "OPENAI_API_KEY"


def is_native_openai(base_url: str | None) -> bool:
    """Only the native HTTPS API has known hosted-tool support by default.

    A gateway, alternate path or lookalike hostname must opt in explicitly. The parser also
    rejects URLs carrying credentials, a query or a fragment rather than silently trusting them.

    默认只有原生的 HTTPS API，才被认为有托管工具的支持。

    网关、替代路径或长得像的主机名，必须明确选择加入。解析器还会拒绝带凭据、查询串或片段的 URL，而不
    是悄悄信任它们。
    """
    if base_url is None:
        return True
    try:
        url = urlsplit(base_url)
        return (
            url.scheme == "https"
            and url.hostname == "api.openai.com"
            and url.port in (None, 443)
            and url.path.rstrip("/") == "/v1"
            and url.username is None
            and url.password is None
            and not url.query
            and not url.fragment
        )
    except ValueError:
        return False


@dataclass(frozen=True)
class Endpoint:
    base_url: str | None
    api_key_env: str

    @property
    def key(self) -> str | None:
        return os.environ.get(self.api_key_env) or None

    @property
    def allows_anonymous(self) -> bool:
        """Legacy custom endpoints may ignore a key; an explicitly named custom credential must
        exist. Never borrow a different provider's key when that variable is missing.

        旧式的自定义端点可以忽略密钥；明确指定了名字的自定义凭据，则必须存在。那个变量缺失时，绝不借
        用别的服务商的密钥。
        """
        return (
            self.base_url is not None
            and not is_native_openai(self.base_url)
            and self.api_key_env == DEFAULT_KEY_ENV
        )

    @property
    def missing_key(self) -> bool:
        return self.key is None and not self.allows_anonymous


def model_endpoint(cfg: ModelConfig) -> Endpoint:
    return Endpoint(cfg.base_url or os.environ.get("OPENAI_BASE_URL") or None, cfg.api_key_env)


def transcription_endpoint(model: ModelConfig, media: MediaConfig) -> Endpoint:
    inherited = model_endpoint(model)
    return Endpoint(
        media.transcribe_base_url or inherited.base_url,
        media.transcribe_api_key_env or inherited.api_key_env,
    )


def supports_hosted_search(cfg: ModelConfig) -> bool:
    if cfg.api != "responses":
        return False
    declared = cfg.capabilities.hosted_web_search
    return declared if declared is not None else is_native_openai(model_endpoint(cfg).base_url)
