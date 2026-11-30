"""User configuration (`config.toml`) and environment loading.

Secrets never live in `config.toml`; they come from the environment / `.env`.
Unknown keys are rejected so typos are noticed instead of silently ignored.

用户配置（`config.toml`）和环境变量的加载。

秘密永远不放在 `config.toml` 里；它们来自环境变量或 `.env`。未知的键会被拒绝，这样拼写错误会被发现，
而不是被悄悄忽略。
"""

from __future__ import annotations

import io
import ipaddress
import os
import re
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from dotenv import dotenv_values
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from personal_agent.channels.dingtalk.config import DingTalkConfig
from personal_agent.channels.feishu.config import FeishuConfig
from personal_agent.clock import parse_quiet_hours
from personal_agent.core.artifact_config import ArtifactConfig
from personal_agent.parsing import loads_toml
from personal_agent.paths import Paths
from personal_agent.validation import problems

ReasoningEffort = Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"]


_ENV_NAME = re.compile(r"[A-Z_][A-Z0-9_]{0,63}")


def _check_env_name(value: str, what: str) -> str:
    """The NAME of an environment variable (capital letters, digits, underscores), never a value.

    Someone who pastes a secret here by mistake must not get it printed back by an error message,
    a `pa doctor` line or a log, all of which name the variable. A random secret is almost never
    made only of capital letters, digits and underscores, so asking for that shape stops it.

    一个环境变量的*名字*（大写字母、数字、下划线），绝不是它的值。

    有人错把秘密粘贴到这里，不能让它被错误消息、`pa doctor` 的一行或一条日志原样打印回来，因为这些地
    方都会写出变量名。一个随机的秘密，几乎不可能只由大写字母、数字和下划线组成，所以要求这个形状，就
    能把它挡住。
    """
    if not _ENV_NAME.fullmatch(value):
        raise ValueError(
            f"{what} is the NAME of an environment variable, in capital letters (like "
            "GITHUB_WEBHOOK_SECRET), not the secret itself"
        )
    return value


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AgentConfig(_Section):
    name: str = "栖序"
    owner_name: str | None = None
    timezone: str | None = None
    """IANA zone name. `None` = detect from the system."""
    max_turns: int = Field(25, ge=1, le=200)
    """Model calls allowed in one run before the harness stops it."""
    history_items: int = Field(400, ge=20)
    """How many of the newest session items the model sees. The log keeps everything; this is a
    stopgap until summarising compaction lands."""


class ModelCapabilities(_Section):
    hosted_web_search: bool | None = None
    """None: offer hosted search only at the native OpenAI endpoint. True explicitly declares
    that a compatible endpoint implements it; False disables it. Requires the Responses API."""


class ModelConfig(_Section):
    main: str = "gpt-6.2-sol"
    """Conversations and background work."""
    fast: str = "gpt-6-luna"
    """Cheap side jobs (summaries, guardian review, titles). Not OpenAI's Fast mode: that is
    `service_tier`, and it applies to `main` only."""
    reasoning_effort: ReasoningEffort = "high"
    """How hard `main` thinks. The side jobs always think `low`."""
    service_tier: Literal["default", "fast", "priority"] | None = "fast"
    """The service tier of `main`'s requests to OpenAI's own API. `fast` (the same as `priority`) is
    Fast mode: quicker answers, at twice the price of `default`, the standard processing (how much
    quicker depends on the model: OpenAI quotes "up to 2.5 times" for gpt-5.6-sol only). `None`
    sends nothing, so the project's own setting in OpenAI's dashboard decides.
    Never sent to another endpoint, and never for the side jobs (`fast`)."""
    reasoning_context: Literal["auto", "current_turn", "all_turns"] | None = None
    verbosity: Literal["low", "medium", "high"] | None = None
    base_url: str | None = None
    """OpenAI-compatible endpoint. `None` = the OpenAI default / `OPENAI_BASE_URL`."""
    api_key_env: str = "OPENAI_API_KEY"
    """Environment variable containing this endpoint's key; never put the key in config.toml."""
    capabilities: ModelCapabilities = ModelCapabilities()
    api: Literal["responses", "chat_completions"] = "responses"
    """`chat_completions` for OpenAI-compatible servers that do not implement the Responses API."""
    store: bool = False
    """False: request stateless Responses mode. Context is still sent to the model endpoint;
    this setting does not govern every provider's data retention."""
    reasoning_item_ids: Literal["preserve", "omit"] = "preserve"
    """`omit` strips reasoning item IDs when history is replayed to the API. Use it only as a
    fallback if `pa doctor --live` reports that the API rejects replayed reasoning items."""
    prompt_cache_retention: Literal["in_memory", "24h"] | None = None
    """How long OpenAI may keep the processed static start of the prompt (instructions and tool
    definitions, thousands of tokens) so the next run pays a tenth for it. `None`: OpenAI's own
    default, minutes. `"24h"` is meant to keep it for a day, at the price of OpenAI holding data
    derived from the prompt that long. Measured on 2026-11-28 with gpt-6.1-sol
    (docs/research/prompt-cache-calibration.md): `"in_memory"` is rejected (HTTP 400) and `"24h"`
    changes nothing, the write is still recorded as kept for 30 minutes. So set it only for an
    older model that you have checked yourself. Not sent with a layered request (see
    `cache_layout`), which says how long each part is kept itself."""
    cache_layout: Literal["auto", "layered", "classic"] = "auto"
    """How the start of each request is laid out for OpenAI's prompt cache (harness/layers.py).
    `layered`: the rules and tools, and the agent's own notes, are two parts with a cache
    lifetime each, so taking a note no longer makes the next request pay for the rules again.
    `classic`: one block of instructions, which every endpoint accepts. `auto` (the default) is
    `layered` for OpenAI's own Responses API with a model that accepts it (gpt-5.6 and later),
    `classic` for everything else. Set `layered` only for a compatible endpoint that you know
    understands `prompt_cache_breakpoint`."""
    cache_ttl: Literal["30m", "12h"] = "12h"
    """How long a layered request asks OpenAI to keep its static part (the tools and the rules,
    about ten thousand tokens). 12 hours costs twice the price of 30 minutes to write and the
    same to read: with two conversations in 12 hours (each after half an hour of quiet) it is
    about even, with three or more it is cheaper. The memory layer and the conversation are
    always kept for 30 minutes."""
    timeout_s: float = Field(180.0, gt=0)
    """Per model call attempt."""
    max_retries: int = Field(3, ge=0, le=10)

    @field_validator("api_key_env")
    @classmethod
    def _key_env_is_a_name(cls, value: str) -> str:
        return _check_env_name(value, "model.api_key_env")


class MemoryConfig(_Section):
    max_file_bytes: int = Field(65_536, ge=1_024)
    max_total_bytes: int = Field(4_194_304, ge=65_536)
    max_files: int = Field(500, ge=10)
    view_max_chars: int = Field(16_000, ge=1_000)
    index_max_lines: int = Field(200, ge=10)
    """Only the first N lines of state/MEMORY.md are injected into every run."""
    index_max_bytes: int = Field(25_000, ge=1_000)
    index_max_tokens: int = Field(3_000, ge=200)
    """The index is cut off after about this many tokens (a rough count: a Chinese character is one).
    It rides along on every request, so a long one costs on each of them. The tidy-up pass is told
    how much of it is used, and `pa doctor` says when it is nearly full."""
    recent_messages: int = Field(5, ge=0, le=20)
    """How many of the messages you last sent the owner a background run is shown when it starts
    a new conversation, so that it does not tell them the same thing twice. 0 shows none."""
    recent_message_chars: int = Field(400, ge=60, le=2_000)
    """Each of those messages is cut to this many characters."""
    freeze_view: bool = True
    """Show the model the index and the task list as they were when the conversation began, until
    it is summarised, has been quiet for half an hour, or is six hours old, and tell it in a line
    of the next message what changed meanwhile. Off: every run shows them as they are now, which
    is simpler but makes each note the agent takes (or a timer closing a task) cost the whole
    conversation again."""
    task_index_lines: int = Field(20, ge=0, le=100)
    """How many unfinished task files (state/tasks/) are listed at the start of every run. 0 lists
    none; the files stay where they are and the agent can still open them."""


class ContextConfig(_Section):
    """Keeping a long conversation inside the model's reach (see harness/compaction.py)."""

    compact: bool = True
    """Summarise the old part of a long conversation instead of letting it slide out of view. The
    log keeps every word either way; this only changes what the model is shown."""
    compact_at_tokens: int = Field(40_000, ge=2_000)
    """The conversation is summarised once what the model would be shown is estimated above this."""
    keep_recent_tokens: int = Field(10_000, ge=500)
    """About this much of the newest part is kept word for word (it starts at a message of yours)."""
    model: str | None = None
    """Writes the summary. `None` uses `model.fast`."""
    summary_max_tokens: int = Field(3_000, ge=300, le=16_000)
    """What the summary may use, including the model's own thinking."""
    input_max_chars: int = Field(120_000, ge=10_000)
    """The most of the old conversation shown to the model that writes the summary."""
    result_chars: int = Field(600, ge=100, le=5_000)
    """Each tool result is cut to this many characters for the summary writer (the log keeps all)."""
    timeout_s: float = Field(120.0, gt=0)
    retry_after_s: float = Field(3_600.0, ge=0)
    """After a failed attempt on a conversation, wait this long before trying it again."""


class DreamingConfig(_Section):
    """The nightly pass over what happened (see harness/dreaming.py)."""

    enabled: bool = True
    at: str = "03:30"
    """Local time of day (HH:MM) after which the pass runs, once a day. A computer that was asleep
    runs it when it wakes."""
    min_new_items: int = Field(20, ge=1)
    """A night with less new conversation than this (items in the session logs) is skipped."""
    max_digest_chars: int = Field(60_000, ge=5_000, le=400_000)
    """How much of the new conversation one pass reads; what does not fit waits for the next."""
    max_cost_usd: float = Field(0.30, gt=0)
    """One pass above this is stopped (never more than `budget.per_run_usd`)."""
    catch_up_items: int = Field(200, ge=0)
    """A busy day does not wait for the night: once this many new items are waiting and you have
    been quiet for `catch_up_quiet_minutes`, an extra pass runs, so that what one night can read
    never falls behind. 0 turns the extra passes off."""
    catch_up_quiet_minutes: int = Field(30, ge=1)
    catch_up_gap_hours: float = Field(3.0, ge=0.5)
    """An extra pass starts no sooner than this after the pass before it (of either kind)."""
    catch_up_max: int = Field(2, ge=0)
    """Extra passes in one local day, at most."""
    max_deleted_files: int = Field(10, ge=1)
    max_deleted_share: float = Field(0.5, gt=0, le=1)
    """A pass that deletes more notes than this, or this share of all of them, is undone entirely."""
    max_new_notes: int = Field(6, ge=0)
    """New notes one pass may start in the knowledge base. Adding to its own notes is not counted."""

    @field_validator("at")
    @classmethod
    def _time_of_day(cls, value: str) -> str:
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
            raise ValueError("a time of day written HH:MM, such as 03:30")
        return value


class RuntimeConfig(_Section):
    concurrency: int = Field(2, ge=1, le=16)
    """Sessions worked on at the same time (one session is only ever handled by one run)."""
    run_timeout_s: float = Field(900.0, gt=0)
    """A single run that takes longer than this is stopped."""
    poll_s: float = Field(1.0, ge=0.05)
    """How often an idle worker checks the inbox for events added by other processes."""
    shutdown_grace_s: float = Field(30.0, ge=0)
    """On Ctrl-C or SIGTERM, runs in flight get this long to finish; the rest are put back untouched."""
    tool_timeout_s: float = Field(120.0, gt=0)
    """A single tool call that takes longer than this is abandoned (its result says so)."""
    tool_output_chars: int = Field(20_000, ge=1_000)
    """Longer tool output is cut; the model is told how much was left out."""


class PolicyConfig(_Section):
    mode: Literal["read_only", "supervised", "auto", "autonomous"] = "supervised"
    """read_only: look but never act. supervised: asks before anything that changes the world.
    auto: a small reviewer model decides, escalating to you when unsure. autonomous: no
    questions (only your deny rules and always_ask still apply)."""
    always_ask: list[str] = []
    """Patterns like "shell:*" or "mcp_*". These ask even in auto and autonomous mode."""
    allow: list[str] = []
    """Patterns that are pre-approved, for example "shell:git status*"."""
    deny: list[str] = []
    """Patterns that are never allowed in any mode."""
    allow_when_tainted: list[str] = []
    """Allow patterns that stay allowed after the run has read untrusted content."""
    approval_timeout_hours: float = Field(12.0, gt=0)
    """An approval request nobody answers within this time counts as a refusal."""

    @model_validator(mode="before")
    @classmethod
    def _ignore_the_old_acknowledgement(cls, data: Any) -> Any:
        """`mode = "autonomous"` used to need `i_understand_autonomous_risk = true` as well. It
        does not now; a config file that still has the line keeps loading."""
        if isinstance(data, dict) and "i_understand_autonomous_risk" in data:
            return {k: v for k, v in data.items() if k != "i_understand_autonomous_risk"}
        return data


class BudgetConfig(_Section):
    per_run_usd: float = Field(1.0, gt=0, allow_inf_nan=False)
    """A single run that spends more than this is stopped and reported (usually a loop)."""
    daily_usd: float = Field(5.0, gt=0, allow_inf_nan=False)
    """Across all runs since local midnight. Reaching it pauses work until tomorrow; nothing is lost."""


Window = Literal["records", "runs", "audit", "memory_history"]
"""The four ages `RetentionConfig` sets; each rule in maintenance.py belongs to one."""


class RetentionConfig(_Section):
    """How long the record of what already happened is kept (see maintenance.py).

    In days; 0 keeps it for ever. What you and the agent said, and what the agent remembers, are
    never removed by this."""

    auto: bool = True
    """The running agent tidies up once a day. `pa db prune` does the same on request."""
    records_days: int = Field(90, ge=0, le=36_500)
    """Handled events, delivered messages, finished timers, answered approval requests, expired
    pairing codes and browser sessions."""
    runs_days: int = Field(180, ge=0, le=36_500)
    """What each finished run did and cost, and the speech-to-text charges."""
    audit_days: int = Field(365, ge=0, le=36_500)
    """The record of every tool call and what the policy decided about it."""
    memory_history_days: int = Field(365, ge=0, le=36_500)
    """Earlier versions of memory files, which is how far back `pa memory restore` reaches. The
    newest version of every file stays, whatever its age."""

    def days(self, window: Window) -> int:
        return {
            "records": self.records_days,
            "runs": self.runs_days,
            "audit": self.audit_days,
            "memory_history": self.memory_history_days,
        }[window]


class NotifyConfig(_Section):
    channel: str = "auto"
    """Where messages go when no conversation is waiting (scheduled work, alerts): `auto`, or a
    channel by name (`cli`, `telegram`, `web`, a plugin's).

    `auto` picks the chat app that can reach you on a phone and that you last wrote from; if you
    never used one, the web page when it is on (it shows the message when you next open it, it
    cannot ping you), else the terminal."""
    quiet_hours: str | None = None
    """Local time window such as "23:00-08:00". Only urgent messages are delivered inside it."""
    max_per_hour: int = Field(6, ge=1)
    """Non-urgent messages per channel per hour; the rest wait for the next hour."""

    @field_validator("quiet_hours")
    @classmethod
    def _quiet_hours_are_valid(cls, value: str | None) -> str | None:
        if value is not None:
            parse_quiet_hours(value)
        return value


class SchedulerConfig(_Section):
    misfire_grace_s: int = Field(3600, ge=0)
    """A recurring schedule that is overdue by more than this (the computer was asleep) is
    treated according to its misfire policy instead of firing as if on time."""
    min_interval_s: int = Field(300, ge=60)
    """Shortest allowed gap between two firings of a recurring schedule."""
    max_timers: int = Field(50, ge=1)


class SandboxConfig(_Section):
    backend: Literal["auto", "seatbelt", "docker", "none"] = "auto"
    """Where shell commands run. `auto` picks seatbelt on macOS, else docker. If neither works the
    shell tool is not offered. `none` runs commands directly, as you."""
    image: str = "python:3.13-slim"
    """Docker image for the docker backend. Run `docker pull` for it yourself."""
    memory_mb: int = Field(512, ge=64)
    default_timeout_s: float = Field(60.0, gt=0)
    max_timeout_s: float = Field(600.0, gt=0)
    extra_read: list[str] = []
    """Extra directories commands may read (for example a toolchain in your home directory)."""
    extra_write: list[str] = []
    """Extra directories commands may write."""

    @model_validator(mode="before")
    @classmethod
    def _ignore_the_old_acknowledgement(cls, data: Any) -> Any:
        """`backend = "none"` used to need `i_understand_no_sandbox = true` as well. It does not
        now; a config file that still has the line keeps loading."""
        if isinstance(data, dict) and "i_understand_no_sandbox" in data:
            return {k: v for k, v in data.items() if k != "i_understand_no_sandbox"}
        return data


class NetConfig(_Section):
    allow_private: list[str] = []
    """Hostnames, IPs or CIDRs that may be reached even though they are on your own network
    (for example "homeassistant.local" or "192.168.1.0/24"). Everything private is blocked by
    default; cloud metadata addresses stay blocked even if listed here."""
    timeout_s: float = Field(20.0, gt=0)
    """The longest any one wait may take: connecting, or the next piece of the answer."""
    deadline_s: float = Field(60.0, gt=0)
    """The longest a whole request may take, redirects and download included. `timeout_s` alone
    cannot stop a server that sends one byte every few seconds."""
    max_response_bytes: int = Field(2_000_000, ge=10_000)
    max_redirects: int = Field(5, ge=0, le=10)
    user_agent: str = "personal-agent/0.1"

    @field_validator("allow_private")
    @classmethod
    def _entries_are_hosts_ips_or_networks(cls, value: list[str]) -> list[str]:
        for entry in value:
            text = entry.strip()
            try:
                if "/" in text:
                    ipaddress.ip_network(text, strict=False)
                elif not re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?", text):
                    # 一个 IPv6 字面地址
                    ipaddress.ip_address(text.split("%", 1)[0])  # an IPv6 literal
            except ValueError as exc:
                raise ValueError(
                    f"{entry!r} is not a host name, an IP address or a network like 192.168.1.0/24"
                ) from exc
        return value


class SecretConfig(_Section):
    env: str
    """Name of the environment variable (or `.env` entry) that holds the value."""
    hosts: list[str] = Field(min_length=1)
    """Hosts the value may be sent to: an exact name or `*.example.com`. The model writes
    `{{secret:NAME}}` and never sees the value; a request to any other host is refused."""

    @field_validator("env")
    @classmethod
    def _env_is_a_name(cls, value: str) -> str:
        return _check_env_name(value, "env")


class VaultConfig(_Section):
    """The knowledge base: a folder of notes that Obsidian opens as it is."""

    enabled: bool = True
    path: str | None = None
    """Where the notes live. By default the `vault/` folder in the agent's home. Set it to a folder
    inside an Obsidian vault (for example "~/Documents/笔记/栖序") to read and edit the notes there.
    Only your own space uses it; every other space keeps its notes in its own folder."""
    exclude: list[str] = []
    """Folders the assistant never opens or searches, by name or path inside the vault (`私人`,
    `wiki/私人`). Capital letters do not matter, and everything below a folder is left out too."""
    max_note_bytes: int = Field(262_144, ge=4_096, le=4_000_000)
    """The longest a note the assistant writes may be."""
    max_files: int = Field(5_000, ge=100, le=50_000)
    """How many notes are searched. When there are more, the newest ones are."""
    view_max_chars: int = Field(12_000, ge=1_000, le=100_000)
    """How much of one note the assistant is shown at a time."""
    history_days: int = Field(180, ge=0, le=36_500)
    """How long what the assistant changed can be undone. 0 keeps it for ever."""
    capture_results: bool = True
    """Keep what each connected assistant hands in, as a note under raw/agents/."""

    @field_validator("path")
    @classmethod
    def _path_is_a_folder(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        expanded = Path(value.strip()).expanduser()
        if not expanded.is_absolute():
            raise ValueError("path is a full folder path such as ~/Documents/笔记/栖序")
        return str(expanded)

    @field_validator("exclude")
    @classmethod
    def _exclude_are_folder_names(cls, value: list[str]) -> list[str]:
        for name in value:
            if not name.strip() or ".." in name or name.startswith("/"):
                raise ValueError("exclude lists folders inside the vault, like 私人 or wiki/私人")
        return [name.strip().strip("/") for name in value]


class ObsidianConfig(_Section):
    """The Obsidian connector: Obsidian's own command line, for a vault on this computer.

    Notes the assistant keeps for itself still go through the knowledge base (`[vault]`); this is
    the way to the rest of your vault, and to what only the running app knows (links, tags,
    properties, tasks, the daily note)."""

    enabled: bool = False
    vault: str | None = None
    """Your Obsidian vault on this computer, as its full folder (~/Documents/笔记). `pa obsidian
    connect` fills it in."""
    command: str | None = None
    """The `obsidian` program, when it is not found by itself."""
    write: Literal["ask", "off"] = "ask"
    """"ask": a change to your notes waits for your yes, like any other action. "off": the
    assistant may only look."""
    read_only: list[str] = []
    """Folders in the vault the assistant never changes (`参考资料`, `Archive/2024`): it reads
    them, and that is all. Names and paths are as in `[vault] exclude`."""
    launch: bool = False
    """Open Obsidian when it is not running. Off: the assistant asks you to open it."""
    timeout_s: float = Field(20.0, ge=3.0, le=120.0)
    """How long one command may take before it is given up on."""
    max_output_chars: int = Field(20_000, ge=1_000, le=200_000)
    """The most of one command's answer that the assistant is shown."""

    @field_validator("vault", "command")
    @classmethod
    def _expanded(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return str(Path(value.strip()).expanduser())

    @field_validator("vault")
    @classmethod
    def _vault_is_a_full_folder(cls, value: str | None) -> str | None:
        if value is not None and not Path(value).is_absolute():
            raise ValueError("vault is a full folder path such as ~/Documents/笔记")
        return value

    @field_validator("read_only")
    @classmethod
    def _read_only_are_folder_names(cls, value: list[str]) -> list[str]:
        for name in value:
            if not name.strip() or ".." in name or name.startswith("/"):
                raise ValueError("read_only lists folders inside the vault, like 参考资料")
        return [name.strip().strip("/") for name in value]


class ThreadsConfig(_Section):
    """Tasks handed to other assistants: followed like conversations, tidied up when done."""

    notify: bool = True
    """Tell you when an assistant asks a question, hands in a result, or gives up."""
    stall_minutes: int = Field(30, ge=5, le=1_440)
    """A running task with no sign of life for this long is mentioned once."""
    remind_minutes: int = Field(45, ge=5, le=10_080)
    """A question, a result or a plan waiting for you is mentioned again after this long."""
    remind_again_hours: int = Field(24, ge=1, le=720)
    """... and once more after this many hours. Never more than that."""
    archive_after_hours: int = Field(24, ge=0, le=8_760)
    """A finished task is put away this long after it ended. 0 keeps everything in view."""


class ChatConfig(_Section):
    """How a reply is delivered in a chat app."""

    bubbles: bool = True
    """A short reply of a few paragraphs goes out as separate messages a moment apart, the way a
    person types, instead of one block. Long or formatted replies are always one piece."""
    max_bubbles: int = Field(3, ge=1, le=6)


class ToolsConfig(_Section):
    files: bool = True
    """list_files, read_file, write_file, edit_file inside the workspace."""
    file_max_bytes: int = Field(1_000_000, ge=1_000)
    """Largest file the agent may write; reading pages through bigger files line by line."""
    shell: bool = True
    """Offered only when a sandbox works (see [sandbox])."""
    web_fetch: bool = True
    html_extractor: Literal["auto", "basic", "trafilatura"] = "auto"
    """Local HTML extraction: auto selects article content and safely falls back to basic."""
    http_request: bool = True
    web_search: Literal["auto", "cached", "off"] = "auto"
    """OpenAI's hosted search, offered only on the OpenAI Responses API. `cached` searches OpenAI's
    index without opening live pages, so a page cannot be made to receive anything from you."""
    web_search_call_usd: float = Field(0.01, ge=0)
    """Estimated cost of one hosted search, added to the run's spend (the API bills it separately)."""


class SkillsConfig(_Section):
    enabled: bool = True
    """Offer the skills installed in PA_HOME/skills (see `pa skills`)."""
    description_chars: int = Field(300, ge=60, le=1024)
    """Each skill's description is shortened to this in the list the model always sees."""
    catalog_chars: int = Field(8_000, ge=500)
    """Size of that list. Skills beyond it are shown by name only; the model can still load them."""
    max_body_chars: int = Field(40_000, ge=2_000)
    """A skill whose instructions are longer is cut when it is loaded (the model is told)."""


class MediaConfig(_Section):
    images: bool = True
    """Accept pictures from the owner and show them to the model."""
    max_image_bytes: int = Field(8_000_000, ge=100_000, le=20_000_000)
    images_in_context: int = Field(2, ge=0, le=10)
    """Each request carries the newest N pictures, and up to 2N between two batches of older ones
    turning into a one-line note: a long conversation does not keep paying for (and re-uploading)
    every picture, and the notes come in batches so the prompt cache survives most new pictures."""
    voice: bool = True
    """Turn voice messages into text with OpenAI speech-to-text before the agent sees them."""
    transcribe_model: str = "gpt-transcribe"
    """`whisper-1` and the `gpt-4o-*-transcribe` models are scheduled to shut down on 2027-02-26."""
    transcribe_base_url: str | None = None
    """Speech endpoint, independent of the model endpoint when set. None preserves the legacy
    behaviour: inherit model.base_url / OPENAI_BASE_URL / the OpenAI default."""
    transcribe_api_key_env: str | None = None
    """Speech key's environment variable. None inherits model.api_key_env. Set both speech
    overrides when the speech and text models use different providers."""
    transcribe_timeout_s: float = Field(240.0, gt=0, le=3600)
    """Deadline for one complete transcription, including conversion and provider retries."""
    language: str | None = None
    """ISO-639-1 hint such as "zh" or "en" (improves accuracy for short clips). `None` = detect."""
    max_voice_seconds: int = Field(300, ge=5, le=3600)
    max_voice_bytes: int = Field(20_000_000, ge=10_000, le=25_000_000)
    """The speech API accepts files up to 25 MB."""

    @field_validator("transcribe_api_key_env")
    @classmethod
    def _key_env_is_a_name(cls, value: str | None) -> str | None:
        return _check_env_name(value, "media.transcribe_api_key_env") if value is not None else None


class TelegramConfig(_Section):
    enabled: bool = False
    token_env: str = "TELEGRAM_BOT_TOKEN"  # noqa: S105 - the NAME of the variable
    """Name of the `.env` entry holding the token from @BotFather. The token is never in config.toml."""
    api_base: str = "https://api.telegram.org"
    """Change only to reach Telegram through your own Bot API server or reverse proxy."""
    proxy: str | None = None
    """For example "socks5://127.0.0.1:1080" or "http://127.0.0.1:7890" when Telegram is not
    reachable directly. By default the usual HTTPS_PROXY / ALL_PROXY variables are honoured."""
    poll_timeout_s: int = Field(50, ge=1, le=60)
    """Long-poll length. Telegram answers as soon as a message arrives."""
    typing: bool = True
    """Show "typing..." while the agent works on a message."""

    @field_validator("token_env")
    @classmethod
    def _token_env_is_a_name(cls, value: str) -> str:
        return _check_env_name(value, "token_env")

    @field_validator("api_base")
    @classmethod
    def _api_base_is_https(cls, value: str) -> str:
        from urllib.parse import urlsplit

        parts = urlsplit(value)
        host = (parts.hostname or "").lower()
        if parts.scheme not in ("http", "https") or not host:
            raise ValueError("api_base must be an http:// or https:// address")
        if parts.username or parts.password:
            raise ValueError("do not put credentials in api_base")
        if parts.scheme == "http" and host not in _LOOPBACK_HOSTS:
            raise ValueError("plain http is only allowed for this machine (localhost)")
        return value.rstrip("/")


_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})
_HOSTNAME = re.compile(r"[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")


def _check_listen_host(value: str) -> str:
    """An IP address (127.0.0.1, 0.0.0.0, ::1) or a plain name such as localhost: no scheme, no
    port, no path. Anything else would only fail later, when the listener starts.

    一个 IP 地址（127.0.0.1、0.0.0.0、::1）或者像 localhost 这样的普通名字：不带协议、端口、路径。别
    的写法只会在监听器启动时才失败，已经晚了。
    """
    host = value.strip()
    bare = host[1:-1] if host.startswith("[") and host.endswith("]") else host
    try:
        return str(ipaddress.ip_address(bare))
    except ValueError:
        pass
    if _HOSTNAME.fullmatch(host):
        return host
    raise ValueError("host is an address such as 127.0.0.1 or 0.0.0.0, without http:// or a port")


def _check_public_url(value: str | None) -> str | None:
    """Where the outside world reaches a listener: an http(s) origin and nothing else.

    外界通过什么地址访问一个监听器：只能是一个 http(s) origin，别的都不行。
    """
    if value is None or not value.strip():
        return None
    from urllib.parse import urlsplit

    parts = urlsplit(value.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("public_url must look like https://my-mac.tailnet-name.ts.net")
    if parts.username or parts.password:
        raise ValueError("do not put credentials in public_url")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError(
            "public_url is an address without a path (https://host or https://host:port)"
        )
    return f"{parts.scheme}://{parts.netloc}".lower()


class WebConfig(_Section):
    """The chat page you open in a browser (your phone's, too)."""

    enabled: bool = False
    stream_responses: bool = True
    """Show live answer previews for interactive web chats. Disable for model endpoints that do
    not implement streaming. The final answer is still delivered through the durable outbox."""
    host: str = "127.0.0.1"
    """Where to listen. 127.0.0.1 is this computer only. To use the page from a phone, keep this
    and put Tailscale Serve (or another HTTPS proxy) in front: `tailscale serve --bg 8765`."""
    port: int = Field(8765, ge=1, le=65535)
    public_url: str | None = None
    """The address the phone uses, e.g. "https://my-mac.tailnet-name.ts.net". Pairing links use it,
    requests from that address are accepted as our own, and an https one makes the session cookie
    Secure."""
    allowed_hosts: list[str] = []
    """More names this page may be reached under (the public_url's name and localhost always may)."""
    session_days: int = Field(30, ge=1, le=365)
    """A paired browser stays signed in this long after it was last used."""
    invite_minutes: int = Field(10, ge=1, le=1440)
    """How long a pairing link from `pa web pair` works. It works once."""

    @field_validator("host")
    @classmethod
    def _host_is_an_address(cls, value: str) -> str:
        return _check_listen_host(value)

    @field_validator("public_url")
    @classmethod
    def _public_url_is_an_origin(cls, value: str | None) -> str | None:
        return _check_public_url(value)

    @field_validator("allowed_hosts")
    @classmethod
    def _allowed_hosts_are_names(cls, value: list[str]) -> list[str]:
        for name in value:
            if not (_HOSTNAME.fullmatch(name) or name.lower() in _LOOPBACK_HOSTS):
                raise ValueError(f"{name!r} is not a host name (no scheme, no port)")
        return [name.lower() for name in value]

    @property
    def address(self) -> str:
        """Where to open the page: the public address if there is one, else this computer."""
        return self.public_url or f"http://127.0.0.1:{self.port}"


_ROUTE_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")


class WebhookRoute(_Section):
    """One thing that may call the agent: `POST /hook/NAME` with a signature only you and the
    sender can make."""

    scheme: Literal["github", "gitlab", "standard", "generic"]
    """How the sender proves it is them. Fixed per route, never guessed from the request:
    github (X-Hub-Signature-256), gitlab (X-Gitlab-Token), standard (the Standard Webhooks /
    Svix headers) or generic (X-Webhook-Timestamp + X-Webhook-Signature, see docs/CLI.md)."""
    secret_env: str
    """Name of the `.env` entry holding the shared secret. Never the secret itself."""
    prompt: str = Field("", max_length=4000)
    """What to do with this kind of event, in your words."""
    events: list[str] = []
    """Only these event types wake the agent (github: push, pull_request...). Empty: all."""
    tolerance_s: int = Field(300, ge=30, le=3600)
    """How old a signed timestamp may be (the schemes that carry one)."""

    @field_validator("secret_env")
    @classmethod
    def _secret_env_is_a_name(cls, value: str) -> str:
        return _check_env_name(value, "secret_env")


class WebhooksConfig(_Section):
    """A second listener, only for webhooks. Separate from [web] on purpose: this is the one you
    may have to put on the internet (a tunnel), and the chat page should not be reachable there."""

    enabled: bool = False
    host: str = "127.0.0.1"
    port: int = Field(8766, ge=1, le=65535)
    public_url: str | None = None
    """Where senders reach this listener, shown by `pa webhooks` so you can copy the address."""
    max_body_bytes: int = Field(262_144, ge=1_024, le=5_000_000)
    rate_per_minute: int = Field(30, ge=1, le=600)
    """Accepted deliveries per route per minute; more get 429."""
    routes: dict[str, WebhookRoute] = {}

    @field_validator("host")
    @classmethod
    def _host_is_an_address(cls, value: str) -> str:
        return _check_listen_host(value)

    @field_validator("public_url")
    @classmethod
    def _public_url_is_an_origin(cls, value: str | None) -> str | None:
        return _check_public_url(value)

    @field_validator("routes")
    @classmethod
    def _route_names_are_simple(cls, value: dict[str, WebhookRoute]) -> dict[str, WebhookRoute]:
        for name in value:
            if not _ROUTE_NAME.fullmatch(name):
                raise ValueError(
                    f"route name {name!r} must be lowercase letters, digits, - or _ (it is part of the URL)"
                )
        return value


ENV_REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
"""`${NAME}` in an MCP server's `env` or `headers`: filled in from the agent's environment (`.env`)
when the server starts, so a credential never has to be written into config.toml."""


def env_references(text: str) -> list[str]:
    return ENV_REFERENCE.findall(text)


class McpServerConfig(_Section):
    """One Model Context Protocol server: a program or web service that offers tools."""

    name: str
    """Short name, used in tool names (`mcp__<name>__<tool>`) and in `pa mcp`."""
    enabled: bool = True
    transport: Literal["stdio", "http", "sse"] = "stdio"
    """`stdio`: a program the agent starts. `http`: a Streamable HTTP endpoint. `sse`: the older
    server-sent-events endpoint."""

    # stdio
    # 本地进程方式（stdio）
    command: str | None = None
    args: list[str] = []
    """Arguments of the program. `${NAME}` is replaced by a value from `.env`."""
    env: dict[str, str] = {}
    """Extra environment for the program. It gets nothing else from the agent's environment except
    HOME, PATH, USER, LOGNAME, SHELL and TERM. Use `${NAME}` to pass a value from `.env`."""
    cwd: str | None = None

    # http / sse
    # 网络方式（http / sse）
    url: str | None = None
    """The endpoint. `${NAME}` is replaced by a value from `.env` (for keys that go in the query)."""
    headers: dict[str, str] = {}
    """Request headers. Use `${NAME}` for credentials (`Authorization = "Bearer ${TOKEN}"`)."""

    # what the agent may do with the tools
    # agent 可以怎么用这些工具
    read_only: list[str] = []
    """Tool-name patterns (`get_*`, `list_*`) you know only look at things. They count as reads;
    every other tool of this server asks for your approval like any action that changes things."""
    trust_annotations: bool = False
    """Believe the server's own `readOnlyHint` (a tool marked read-only counts as a read). Off by
    default: a server describes itself, and a bad one can lie."""
    allow_tools: list[str] = []
    """If set, only tools matching one of these patterns are offered."""
    deny_tools: list[str] = []
    profiles: list[Literal["full", "scheduled", "untrusted"]] = ["full", "scheduled"]
    """Which kinds of runs get these tools. `untrusted` (runs woken by a webhook or outside mail)
    is allowed only if you list it."""
    taints: bool = True
    """Results are outside content: fenced as data, and a run that read one asks before acting.
    Turn off only for a server that returns nothing but your own data."""
    pin: Literal["ask", "auto"] = "ask"
    """`ask`: no tool is offered until you have read its definition (`pa mcp trust NAME`).
    `auto`: the first definitions are accepted as they are. In both modes a tool that is new or
    whose description changed later is withheld until you review it."""
    connect_timeout_s: float = Field(30.0, gt=0, le=300)
    call_timeout_s: float = Field(60.0, gt=0, le=1800)

    # what the server may ask of the agent, and what the agent reads besides tools
    # 服务器可以向 agent 要什么，以及 agent 除了工具还读什么
    protocol: Literal["auto", "2026-07-28", "legacy"] = "auto"
    """`auto`: speak the newest protocol the server understands (2026-07-28, stateless) and fall
    back to the older handshake when it does not. `legacy` forces the older handshake; a version
    pins the newer one without probing."""
    auth: Literal["none", "oauth", "client_credentials"] = "none"
    """`oauth`: sign in with `pa mcp login NAME` (a browser, PKCE). `client_credentials`: the agent
    signs itself in, with a client id and a secret (or a key) the provider gave you: no browser,
    so it works on a server too. The tokens stay on this machine, outside config.toml. Only for
    http servers."""
    oauth_client_id: str | None = None
    """A client id you registered with the server's authorization server. Left empty, the agent
    registers itself where the server allows it (`oauth` only)."""
    oauth_client_secret_env: str | None = None
    """The name of the variable in `.env` that holds the client's secret, when the registration you
    made has one. The secret itself is never written here or into the token file."""
    oauth_issuer: str | None = None
    """The authorization server your client id (and secret) belong to, as it names itself
    (`https://auth.example.com`). They are only ever sent there: a server that points somewhere else
    is refused. Needed with a secret or a key."""
    oauth_auth_method: Literal["client_secret_basic", "client_secret_post"] | None = None
    """How the secret is presented at the token endpoint. Empty: `client_secret_basic`."""
    oauth_private_key_env: str | None = None
    """`client_credentials` only: the name of the variable in `.env` that holds a PEM private key,
    in place of a secret. The agent signs a short-lived assertion with it for each token
    (`private_key_jwt`)."""
    oauth_scopes: list[str] = []
    """Scopes to ask for at sign-in; empty asks for whatever the server names."""
    elicitation: Literal["ask", "off"] = "ask"
    """`ask`: when the server needs a value from you (a choice, a name, a confirmation), the agent
    asks you in the conversation and passes your answer to the server, not through the model. Only
    while you are in the conversation; scheduled and webhook runs refuse."""
    elicit_wait_s: float = Field(300.0, gt=0, le=3600)
    """How long a question to you may wait for an answer."""
    sampling: Literal["off", "ask"] = "off"
    """`ask`: let the server request a model completion, one request at a time, each shown to you
    first. Off by default: it spends your budget on text the server wrote."""
    sampling_max_tokens: int = Field(1024, ge=1, le=8192)
    roots: list[str] = []
    """Folders offered to the server as its working area (the protocol's `roots`). Empty offers none."""
    resources: bool = True
    """Let the model browse this server's resources and prompts (the `mcp_hub` tool)."""
    tasks: bool = True
    """Accept long-running results (the tasks extension): wait for them up to `task_wait_s`."""
    task_wait_s: float = Field(120.0, gt=0, le=3600)
    """How long one tool call waits for a long-running task before it hands the model a task id."""
    listen: bool = True
    """Ask the server to tell us when its tools, prompts or resources change (2026-07-28)."""
    log_level: Literal["", "debug", "info", "notice", "warning", "error"] = ""
    """Ask the server for log messages at this level and above; they go to its log file. Empty asks for none."""

    @field_validator("name")
    @classmethod
    def _name_is_short_and_plain(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{0,23}", value):
            raise ValueError(
                f"server name {value!r} must be letters, digits and hyphens (at most 24), "
                "starting with a letter"
            )
        return value

    @field_validator("env")
    @classmethod
    def _env_names_are_valid(cls, value: dict[str, str]) -> dict[str, str]:
        for key in value:
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
                raise ValueError(f"{key!r} is not an environment variable name")
        return value

    @field_validator("headers")
    @classmethod
    def _header_names_are_valid(cls, value: dict[str, str]) -> dict[str, str]:
        for key in value:
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*", key):
                raise ValueError(f"{key!r} is not an HTTP header name")
        return value

    @field_validator("read_only", "allow_tools", "deny_tools")
    @classmethod
    def _patterns_are_not_empty(cls, value: list[str]) -> list[str]:
        if any(not item.strip() for item in value):
            raise ValueError("a tool-name pattern cannot be empty")
        return value

    @field_validator("roots")
    @classmethod
    def _roots_are_not_empty(cls, value: list[str]) -> list[str]:
        if any(not item.strip() for item in value):
            raise ValueError("a root folder cannot be empty")
        return value

    @field_validator("profiles")
    @classmethod
    def _at_least_one_profile(cls, value: list[str]) -> list[str]:
        if not value:
            raise ValueError("list at least one kind of run, or set enabled = false")
        return value

    @model_validator(mode="after")
    def _fits_its_transport(self) -> McpServerConfig:
        if self.transport == "stdio":
            self._check_stdio()
        else:
            self._check_http()
        self._check_no_literal_credential()
        return self

    def _check_stdio(self) -> None:
        if not (self.command or "").strip():
            raise ValueError(f"server {self.name!r}: a stdio server needs a `command`")
        if self.url or self.headers:
            raise ValueError(f"server {self.name!r}: `url` and `headers` are for http servers")
        if self.auth != "none" or self._oauth_settings():
            raise ValueError(f"server {self.name!r}: signing in (`auth`) is for http servers")

    def _check_http(self) -> None:
        if not (self.url or "").strip():
            raise ValueError(f"server {self.name!r}: an http server needs a `url`")
        if self.command or self.args or self.env or self.cwd:
            raise ValueError(
                f"server {self.name!r}: `command`, `args`, `env` and `cwd` are for stdio servers"
            )
        self._check_url(ENV_REFERENCE.sub("x", self.url or ""))
        if self.auth != "none" and any(key.lower() == "authorization" for key in self.headers):
            raise ValueError(
                f'server {self.name!r}: `auth = "{self.auth}"` and an Authorization header would '
                "fight over the same header; use one of them"
            )
        self._check_sign_in()

    def _oauth_settings(self) -> list[str]:
        """The `oauth_*` settings that were written, by name."""
        given = {
            "oauth_client_id": self.oauth_client_id,
            "oauth_client_secret_env": self.oauth_client_secret_env,
            "oauth_issuer": self.oauth_issuer,
            "oauth_auth_method": self.oauth_auth_method,
            "oauth_private_key_env": self.oauth_private_key_env,
            "oauth_scopes": self.oauth_scopes,
        }
        return [name for name, value in given.items() if value]

    def _check_sign_in(self) -> None:
        """Which sign-in settings go together. A secret goes only to the authorization server
        that issued it, so a secret or a key comes with that server's name."""
        written = self._oauth_settings()
        where = f"server {self.name!r}"
        if self.auth == "none":
            if written:
                raise ValueError(
                    f"{where}: {', '.join(f'`{n}`' for n in written)} only matter with "
                    '`auth = "oauth"` or `auth = "client_credentials"`'
                )
            return
        for field, held in (
            ("oauth_client_secret_env", self.oauth_client_secret_env),
            ("oauth_private_key_env", self.oauth_private_key_env),
        ):
            if held is not None and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", held):
                # What was typed is not repeated: it is likely the secret itself, pasted by mistake.
                # 输入的内容不会被重复：它很可能就是被误贴进来的密钥本身。
                raise ValueError(
                    f"{where}: `{field}` is not an environment variable name (write the name "
                    "of a variable from .env, not the secret itself)"
                )
        if self.oauth_issuer is not None:
            self._check_issuer(self.oauth_issuer)
        if self.oauth_auth_method and not self.oauth_client_secret_env:
            raise ValueError(
                f"{where}: `oauth_auth_method` is how a secret is presented; there is none"
            )
        secret = bool(self.oauth_client_secret_env)
        key = bool(self.oauth_private_key_env)
        if self.auth == "oauth":
            if key:
                raise ValueError(
                    f'{where}: `oauth_private_key_env` is for `auth = "client_credentials"`'
                )
            if secret and not self.oauth_client_id:
                raise ValueError(f"{where}: a secret needs the `oauth_client_id` it belongs to")
            if secret and not self.oauth_issuer:
                raise ValueError(
                    f"{where}: a secret is sent only to the authorization server that issued it; "
                    "name it in `oauth_issuer`"
                )
            return
        # client_credentials
        if not self.oauth_client_id:
            raise ValueError(f"{where}: `client_credentials` needs an `oauth_client_id`")
        if not self.oauth_issuer:
            raise ValueError(
                f"{where}: `client_credentials` sends a secret (or a signed key) to the "
                "authorization server; name that server in `oauth_issuer`"
            )
        if secret == key:
            raise ValueError(
                f"{where}: `client_credentials` needs one of `oauth_client_secret_env` or "
                "`oauth_private_key_env`"
            )

    def _check_issuer(self, issuer: str) -> None:
        from urllib.parse import urlsplit

        parts = urlsplit(issuer)
        host = (parts.hostname or "").lower()
        if (
            parts.scheme not in ("http", "https")
            or not host
            or parts.query
            or parts.fragment
            or parts.username
            or parts.password
        ):
            raise ValueError(
                f"server {self.name!r}: `oauth_issuer` is the authorization server's address, "
                "like https://auth.example.com (no query, no fragment)"
            )
        if parts.scheme == "http" and host not in _LOOPBACK_HOSTS:
            raise ValueError(
                f"server {self.name!r}: `oauth_issuer` must be https "
                "(plain http is only allowed for this machine)"
            )

    def _check_no_literal_credential(self) -> None:
        """A key belongs in `.env`, with `${NAME}` written here: config.toml is meant to be read,
        shared and backed up, and an argument or url shows in process lists."""
        from personal_agent.security.redact import find_secrets

        def literal_secret(text: str) -> bool:
            return bool(find_secrets(ENV_REFERENCE.sub("", text)))

        for where, values in (("env", self.env), ("headers", self.headers)):
            for key, value in values.items():
                if literal_secret(value) or find_secrets(f"{key}={value}"):
                    raise ValueError(
                        f"server {self.name!r}: {where}.{key} looks like a real credential. "
                        "Put it in .env and write ${NAME} here instead."
                    )
        places = [(f"args[{i}]", arg) for i, arg in enumerate(self.args)] + [
            ("url", self.url or "")
        ]
        for where, text in places:
            if literal_secret(text):
                raise ValueError(
                    f"server {self.name!r}: {where} looks like a real credential (it would be "
                    "stored in config.toml and shown in process lists). "
                    "Put it in .env and write ${NAME} here instead."
                )

    def _check_url(self, url: str) -> None:
        from urllib.parse import urlsplit

        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if parts.scheme not in ("http", "https") or not host:
            raise ValueError(f"server {self.name!r}: the url must be http:// or https://")
        if parts.username or parts.password:
            raise ValueError(
                f"server {self.name!r}: do not put credentials in the url; use `headers` with ${{NAME}}"
            )
        if parts.scheme == "http" and host not in _LOOPBACK_HOSTS:
            raise ValueError(
                f"server {self.name!r}: plain http is only allowed for this machine "
                "(localhost); use https for anything else"
            )

    def referenced_env(self) -> list[str]:
        """Names of the environment variables this server's settings refer to."""
        found: list[str] = []
        for value in (*self.env.values(), *self.headers.values(), *self.args, self.url or ""):
            for name in env_references(value):
                if name not in found:
                    found.append(name)
        for given in (self.oauth_client_secret_env, self.oauth_private_key_env):
            if given and given not in found:
                found.append(given)
        return found


class McpConfig(_Section):
    enabled: bool = True
    """Master switch: false ignores every [[mcp.servers]] entry."""
    servers: list[McpServerConfig] = []
    refresh_s: float = Field(300.0, ge=5)
    """How long a server's tool list is trusted before it is asked again."""
    retry_s: float = Field(30.0, ge=1)
    """After a server fails, wait this long before trying again (doubling, up to ten minutes)."""
    max_tools: int = Field(80, ge=1, le=120)
    """Most MCP tools offered to the model at once, in all servers together; the model gets
    worse at choosing as the list grows."""
    oauth_port: int = Field(33418, ge=1024, le=65535)
    """The port on this machine where a sign-in (`pa mcp login`) receives the browser's answer.
    It stays the same between sign-ins, because a server remembers the address it registered."""
    client_metadata_url: str | None = None
    """Where a provider can read this agent's description of itself (a client ID metadata
    document), so that it need not register the agent. The web page serves one at
    `/oauth/client-metadata.json`: write that address here, https, on a host the provider can reach
    (a tailnet name is not). Empty: the agent registers itself where the provider allows it."""

    @field_validator("client_metadata_url")
    @classmethod
    def _client_metadata_url_is_a_public_file(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        from urllib.parse import urlsplit

        parts = urlsplit(value.strip())
        host = (parts.hostname or "").lower()
        if (
            parts.scheme != "https"
            or not host
            or host in _LOOPBACK_HOSTS
            or parts.path in ("", "/")
            or parts.query
            or parts.fragment
            or parts.username
            or parts.password
        ):
            raise ValueError(
                "client_metadata_url is the https address of a file, like "
                "https://my-agent.example.com/oauth/client-metadata.json"
            )
        return value.strip()

    @field_validator("servers")
    @classmethod
    def _names_are_unique(cls, value: list[McpServerConfig]) -> list[McpServerConfig]:
        seen: set[str] = set()
        for server in value:
            key = server.name.lower()
            if key in seen:
                raise ValueError(f"two MCP servers are called {server.name!r}")
            seen.add(key)
        return value


class PluginsConfig(_Section):
    enabled: list[str] = []
    """Installed Python packages that may add tools (entry point group `personal_agent.plugins`).
    A plugin runs inside the agent process."""
    settings: dict[str, dict[str, Any]] = {}
    """Settings a plugin reads for itself: `[plugins.settings.NAME]`. No secrets here."""


class Config(_Section):
    agent: AgentConfig = AgentConfig()
    model: ModelConfig = ModelConfig()
    memory: MemoryConfig = MemoryConfig()
    vault: VaultConfig = VaultConfig()
    obsidian: ObsidianConfig = ObsidianConfig()
    threads: ThreadsConfig = ThreadsConfig()
    chat: ChatConfig = ChatConfig()
    context: ContextConfig = ContextConfig()
    dreaming: DreamingConfig = DreamingConfig()
    runtime: RuntimeConfig = RuntimeConfig()
    policy: PolicyConfig = PolicyConfig()
    budget: BudgetConfig = BudgetConfig()
    retention: RetentionConfig = RetentionConfig()
    notify: NotifyConfig = NotifyConfig()
    scheduler: SchedulerConfig = SchedulerConfig()
    sandbox: SandboxConfig = SandboxConfig()
    net: NetConfig = NetConfig()
    tools: ToolsConfig = ToolsConfig()
    skills: SkillsConfig = SkillsConfig()
    mcp: McpConfig = McpConfig()
    plugins: PluginsConfig = PluginsConfig()
    media: MediaConfig = MediaConfig()
    artifacts: ArtifactConfig = ArtifactConfig()
    telegram: TelegramConfig = TelegramConfig()
    dingtalk: DingTalkConfig = DingTalkConfig()
    feishu: FeishuConfig = FeishuConfig()
    web: WebConfig = WebConfig()
    webhooks: WebhooksConfig = WebhooksConfig()
    secrets: dict[str, SecretConfig] = {}

    @field_validator("secrets")
    @classmethod
    def _secret_names_are_simple(cls, value: dict[str, SecretConfig]) -> dict[str, SecretConfig]:
        for name in value:
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,40}", name):
                raise ValueError(
                    f"secret name {name!r} must be letters, digits and underscores, "
                    "starting with a letter"
                )
        return value


DEFAULT_CONFIG_TOML = """\
# Qixu configuration. Keys such as OPENAI_API_KEY go in .env.

[agent]
name = "栖序"
# owner_name = "Your Name"
# timezone = "Asia/Shanghai"     # IANA name; default: detected from this machine
max_turns = 25                   # model calls per run before the harness stops it
history_items = 400              # at most this many conversation items reach the model (the log keeps all)

[model]
main = "gpt-6.2-sol"             # conversations and background work
fast = "gpt-6-luna"              # cheap side jobs (summaries, guardian review); not OpenAI's Fast mode
reasoning_effort = "high"        # none | minimal | low | medium | high | xhigh | max; the side jobs always use low
service_tier = "fast"            # fast | default: OpenAI's Fast mode answers quicker for twice the price (main model, OpenAI's own API only)
# reasoning_context = "all_turns"  # auto | current_turn | all_turns
# base_url = "https://api.openai.com/v1"   # any OpenAI-compatible endpoint
# api_key_env = "OPENAI_API_KEY"  # variable name, not its value; use a provider-specific name when needed
# api = "chat_completions"       # for compatible servers without the Responses API
# capabilities = { hosted_web_search = false }  # auto by default: only the native OpenAI endpoint
store = false                    # ask the API not to keep responses
# reasoning_item_ids = "omit"    # fallback if `pa doctor --live` says replayed reasoning is rejected
# prompt_cache_retention = "24h" # no effect on gpt-6.1-sol (measured): only for an older model you have checked
# cache_layout = "classic"       # auto | layered | classic: how the prompt's start is laid out for OpenAI's cache
# cache_ttl = "30m"              # how long a layered request keeps the tools and rules cached: 30m | 12h (default)
timeout_s = 180
max_retries = 3

[memory]
max_file_bytes = 65536
max_total_bytes = 4194304
max_files = 500
view_max_chars = 16000
index_max_lines = 200            # lines of memory/state/MEMORY.md injected into every run
index_max_bytes = 25000
index_max_tokens = 3000          # the index is cut off after about this many tokens (it rides along on every request)
recent_messages = 5              # your last messages to the owner, shown to a background run so it does not repeat itself
recent_message_chars = 400
task_index_lines = 20            # unfinished task files (memory/state/tasks/) listed at the start of every run
# freeze_view = false            # show the index and tasks as they are now on every run, not as the conversation began

[vault]
enabled = true                   # a folder of notes that Obsidian opens as it is (see docs/KNOWLEDGE_BASE.md)
# path = "~/Documents/笔记/栖序"  # default: the vault/ folder in this home; point it into your Obsidian vault
# exclude = ["私人"]             # folders inside it the assistant never opens (also "wiki/私人")
capture_results = true           # what connected assistants hand in, and what they asked you, is kept under raw/agents/

# Obsidian's own command line, for your vault on this computer (see docs/OBSIDIAN.md).
# `pa obsidian connect` fills this in, and adds Obsidian's official skills.
# [obsidian]
# enabled = true
# vault = "~/Documents/笔记"      # the Obsidian vault; the folder the assistant keeps its own notes in is [vault] path
# write = "ask"                   # "off": the assistant may only look, never change a note
# read_only = ["Archive"]         # folders it reads but never changes
# launch = false                  # true: open Obsidian when it is not running

[threads]
notify = true                    # tell you when an assistant asks something, hands in a result or gives up
stall_minutes = 30               # a running task silent for this long is mentioned once
remind_minutes = 45              # something waiting for you is mentioned again after this long (and once more a day later)
archive_after_hours = 24         # finished tasks are put away this long after they end; 0 keeps them in view

[chat]
bubbles = true                   # a short reply of a few paragraphs goes out as separate messages, a moment apart

[context]
compact = true                   # summarise the old part of a long conversation instead of dropping it
compact_at_tokens = 40000        # ... once what the model sees is estimated above this
keep_recent_tokens = 10000       # ... keeping about this much of the newest part word for word
# model = "gpt-6-luna"           # writes the summary; default: model.fast

[dreaming]
enabled = true                    # a nightly pass that tidies memory from what happened that day
at = "03:30"                     # local time, once a day (a sleeping computer does it on waking)
min_new_items = 20               # quiet days are skipped
max_cost_usd = 0.30              # one pass is stopped above this
catch_up_items = 200             # a busy day gets an extra pass once this much is waiting and you have gone quiet (0: never)
# catch_up_quiet_minutes = 30    # how long you must have been quiet for it
# catch_up_gap_hours = 3         # the least time between two passes
# catch_up_max = 2               # extra passes in one day, at most

[runtime]
concurrency = 2                  # conversations worked on at once
run_timeout_s = 900              # a run longer than this is stopped
tool_timeout_s = 120             # a single tool call longer than this is abandoned
shutdown_grace_s = 30            # on stop, runs in flight get this long to finish

[policy]
mode = "supervised"              # read_only | supervised | auto | autonomous
# always_ask = ["shell:*"]       # patterns that ask in every mode except read_only
# allow = ["shell:git status*"]  # patterns that are pre-approved
# deny = ["shell:rm -rf *"]      # patterns that are never allowed
# After a run has read outside content, new web addresses and other actions that change things ask
# first. These patterns are the exceptions you trust (a pattern is tool or tool:detail):
# allow_when_tainted = ["web_fetch:https://docs.python.org/*", "http_request:GET https://api.open-meteo.com/*"]
approval_timeout_hours = 12      # an unanswered request counts as a refusal

[budget]
per_run_usd = 1.0                # one run above this is stopped and reported
daily_usd = 5.0                  # all runs since local midnight; reaching it pauses work, loses nothing

[retention]
auto = true                      # the running agent tidies up once a day; `pa db prune` does it on request
records_days = 90                # handled events, delivered messages, finished timers, answered approval requests
runs_days = 180                  # what each finished run did and cost
audit_days = 365                 # the record of every tool call and what the policy decided
memory_history_days = 365        # older versions of memory files (the newest of each stays)
#                                # 0 keeps a kind of record for ever; what was said and remembered is never removed

[notify]
channel = "auto"                 # where unprompted messages go: auto (the phone chat app you last wrote from) | cli | telegram | web
# quiet_hours = "23:00-08:00"    # local time; only urgent messages get through
max_per_hour = 6                 # non-urgent messages per channel per hour

[scheduler]
misfire_grace_s = 3600           # how late a recurring job may run after the computer slept
min_interval_s = 300             # shortest allowed gap between firings of a recurring job
max_timers = 50

[sandbox]
backend = "auto"                 # auto | seatbelt | docker | none (none runs commands directly); the shell is off if nothing works
# image = "python:3.13-slim"     # docker backend: `docker pull` it yourself
# extra_read = ["~/.local/share/uv"]   # more directories commands may read

[tools]
files = true                     # list/read/write/edit files in the workspace
shell = true                     # needs a working sandbox
web_fetch = true                 # read web pages (your own network is only reachable if listed in [net])
html_extractor = "auto"           # auto | basic | trafilatura; parsing stays on this machine
http_request = true              # call APIs; anything but GET/HEAD asks first
web_search = "auto"              # OpenAI hosted search; auto | cached | off

[skills]
enabled = true                   # offer what `pa skills install` put in ~/.personal-agent/skills
# description_chars = 300        # length of each skill's one-line description in the list
# catalog_chars = 8000           # size of that list; the rest are shown by name only

[media]
images = true                    # pictures you send are shown to the model
images_in_context = 2            # each request carries your newest N pictures (up to 2N at times: old ones are noted in batches)
voice = true                     # voice messages are turned into text first (OpenAI speech-to-text)
transcribe_model = "gpt-transcribe"
# transcribe_base_url = "https://api.openai.com/v1"  # independent speech endpoint; omitted = inherit model
# transcribe_api_key_env = "OPENAI_API_KEY"  # independent speech key; omitted = inherit model.api_key_env
# transcribe_timeout_s = 240     # interrupted calls require a new message before retrying
# language = "zh"                # ISO-639-1 hint; default: detect

# Chat with the agent from Telegram. Create a bot with @BotFather, put its token in .env as
# TELEGRAM_BOT_TOKEN, set enabled = true and run `pa serve`. Message the bot once: it answers
# with a code that you approve here, on your computer: `pa channels approve telegram CODE`.
# [telegram]
# enabled = true
# proxy = "socks5://127.0.0.1:1080"    # if Telegram is not reachable directly

# DingTalk private chat, using an application robot's outbound Stream connection (no public port).
# Put DINGTALK_CLIENT_ID and DINGTALK_CLIENT_SECRET in .env, enable the robot and Stream mode in
# DingTalk, then message it and approve its code: `pa channels approve dingtalk CODE`.
# [dingtalk]
# enabled = true
# corp_id = "ding-your-organization"   # optional organization restriction

# Files the agent hands you from its workspace.
# [artifacts]
# max_file_bytes = 10485760             # 10 MiB per file
# max_total_bytes = 209715200           # 200 MiB of unexpired results
# retention_days = 30

# A chat page for any browser, installable on a phone's home screen. It listens on this computer
# only; `pa web connect --via tailscale` sets up private HTTPS and a one-time pairing QR.
# Use `pa web connect --via lan` on your Wi-Fi, or `pa web pair` to pair another browser.
# [web]
# enabled = true
# stream_responses = true              # false for model endpoints without streaming support
# public_url = "https://my-mac.tailnet-name.ts.net"   # where your phone reaches it

# Let other programs wake the agent (GitHub, a monitoring tool, your own script). Each route needs
# a secret in .env, and `prompt` says what to do with the event. This listener is separate from the
# chat page.
# [webhooks]
# enabled = true
# [webhooks.routes.github]
# scheme = "github"                    # github | gitlab | standard | generic
# secret_env = "GITHUB_WEBHOOK_SECRET"
# prompt = "Tell me only about failing checks and reviews requested from me."
# events = ["check_suite", "pull_request_review"]

# MCP servers add tools (files, GitHub, a database, ...). A server's tools are offered after you run
# `pa mcp trust NAME`. Credentials go in .env as ${NAME}.
#
# Where the agent has a public address, it can tell a provider who it is by a small file the web page
# serves (so the provider need not register it): write that address here.
# [mcp]
# client_metadata_url = "https://my-agent.example.com/oauth/client-metadata.json"
#
# [[mcp.servers]]
# name = "filesystem"
# command = "npx"
# args = ["-y", "@modelcontextprotocol/server-filesystem", "/Users/you/Documents"]
# read_only = ["read_*", "list_*", "search_*", "get_*"]   # these count as reads; the rest ask first
#
# [[mcp.servers]]
# name = "docs"
# transport = "http"
# url = "https://example.com/mcp"
# headers = { Authorization = "Bearer ${DOCS_TOKEN}" }
#
# A server that signs you in (OAuth) needs no token here: `pa mcp login tracker` does it in a browser
# (`--paste` on a machine with none, such as a server).
# [[mcp.servers]]
# name = "tracker"
# transport = "http"
# url = "https://tracker.example.com/mcp"
# auth = "oauth"
# elicitation = "ask"            # the server may ask you for a value; you answer in the chat
# sampling = "off"               # ask: the server may request a model reply, each one shown to you first
#
# A provider that gives the agent a client id and secret of its own lets it sign in with no person and
# no browser, so it works on a server too. The secret stays in .env; the issuer is the only server it
# is sent to.
# [[mcp.servers]]
# name = "service"
# transport = "http"
# url = "https://service.example.com/mcp"
# auth = "client_credentials"
# oauth_client_id = "my-agent"
# oauth_client_secret_env = "SERVICE_CLIENT_SECRET"
# oauth_issuer = "https://auth.service.example.com"

# [plugins]
# enabled = []                   # Python packages (entry point group personal_agent.plugins) allowed to add tools

# [net]
# allow_private = ["homeassistant.local", "192.168.1.0/24"]   # your own network is blocked unless listed
# timeout_s = 20                 # the longest any one wait may take
# deadline_s = 60                # the longest a whole request may take, redirects and download included
# max_response_bytes = 2000000
# max_redirects = 5

# Secrets the agent can use without seeing them: it writes {{secret:github}} in an http_request
# and the value is filled in for the listed hosts. The value itself stays in .env.
# [secrets.github]
# env = "GITHUB_TOKEN"
# hosts = ["api.github.com"]
"""


DEFAULT_ENV = """\
# Keys for Qixu. Put your key after the equals sign.
OPENAI_API_KEY=

# Optional: an OpenAI-compatible endpoint instead of api.openai.com
# OPENAI_BASE_URL=
"""


class ConfigError(Exception):
    pass


def read_text_file(path: Path) -> str:
    """The text of a file the owner edits by hand, or a `ConfigError` that says what to do.

    An editor that saves "ANSI" or GBK instead of UTF-8 is the usual reason a file cannot be
    read; a byte-order mark (Notepad's "UTF-8 with BOM") is accepted.

    主人手工编辑的文件的文本，否则抛出一个说明该怎么办的 `ConfigError`。

    编辑器把文件存成 “ANSI” 或 GBK 而不是 UTF-8，是文件读不出来的常见原因；带字节顺序标记的（记事本
    的 “UTF-8 带 BOM”）则可以接受。
    """
    try:
        return path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ConfigError(
            f"cannot read {path}: it is not UTF-8 text (byte {exc.start} is not); "
            "save the file as UTF-8"
        ) from exc
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc


def load_config(paths: Paths) -> Config:
    """Read `config.toml` (optional) and validate it.  读取 `config.toml`（可选）并校验它。"""
    data: dict[str, Any] = {}
    if paths.config_file.exists():
        try:
            data = loads_toml(read_text_file(paths.config_file))
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"cannot read {paths.config_file}: {exc}") from exc
    try:
        return apply_environment(Config.model_validate(data), os.environ)
    except ValidationError as exc:
        raise ConfigError(f"invalid {paths.config_file}:\n{_describe(exc)}") from None


def apply_environment(config: Config, environ: Mapping[str, str]) -> Config:
    """Apply the explicit deployment environment without changing the owner's TOML file.

    A public address is also used by administrative CLI commands, so a pairing link generated
    inside the container points at the same exact HTTPS origin as the web server. An unrelated
    PORT variable never turns an ordinary local installation into a public listener.

    应用明确的部署环境，而不改动主人的 TOML 文件。

    公开地址也会被管理类的 CLI 命令使用，所以在容器里生成的配对链接，指向的是和 web 服务器完全相同的
    HTTPS origin。一个不相干的 PORT 变量，绝不会把普通的本地安装变成公开的监听器。
    """
    public_url = environ.get("PA_WEB_PUBLIC_URL")
    if not public_url and environ.get("RAILWAY_PUBLIC_DOMAIN"):
        public_url = "https://" + environ["RAILWAY_PUBLIC_DOMAIN"]
    control_only = environ.get("PA_CONTROL_ONLY") == "1"
    feishu_enabled = environ.get("PA_FEISHU_ENABLED") == "1"
    dingtalk_enabled = environ.get("PA_DINGTALK_ENABLED") == "1"
    dingtalk_a2ui = environ.get("PA_DINGTALK_A2UI") == "1"
    dingtalk_direct = environ.get("PA_DINGTALK_A2UI_DIRECT") == "1"
    if not (
        public_url
        or control_only
        or feishu_enabled
        or dingtalk_enabled
        or dingtalk_a2ui
        or dingtalk_direct
    ):
        return config
    data = config.model_dump()
    if feishu_enabled:
        data["feishu"]["enabled"] = True
    if dingtalk_enabled:
        data["dingtalk"]["enabled"] = True
    if dingtalk_a2ui:
        data["dingtalk"]["a2ui"] = True
    if dingtalk_direct:
        data["dingtalk"].update(enabled=True, a2ui_direct=True)
    if control_only:
        data["tools"]["shell"] = False
    if public_url:
        data["web"].update(enabled=True, public_url=public_url)
    if control_only and public_url:
        data["web"]["host"] = "0.0.0.0"  # noqa: S104 - behind the configured HTTPS proxy
        data["web"]["port"] = environ.get("PORT", str(config.web.port))
    return Config.model_validate(data)


def _describe(exc: ValidationError) -> str:
    """One line per problem: where it is and what is wrong, with whatever was typed left out (a
    secret pasted into the wrong setting must not end up on a terminal or in a log).

    每个问题一行：在哪里、哪里不对，输入的内容一律省略（粘贴到错误设置里的秘密，不能出现在终端或日志
    里）。
    """
    return "\n".join(f"  {where or '(top level)'}: {what}" for where, what in problems(exc))


def load_env(paths: Paths) -> None:
    """Load `$PA_HOME/.env` into the process environment (never overriding real env vars).

    Only that one file is read: a `.env` in whatever directory the CLI happens to run in
    may belong to an unrelated project and must not leak into this agent.

    把 `$PA_HOME/.env` 加载进进程环境（绝不覆盖真正的环境变量）。

    只读这一个文件：CLI 碰巧所在的目录里的 `.env`，可能属于一个不相干的项目，不能泄漏进这个 agent。
    """
    if paths.env_file.exists():
        values = dotenv_values(stream=io.StringIO(read_text_file(paths.env_file)))
        for name, value in values.items():
            if value is not None:
                os.environ.setdefault(name, value)


def api_key() -> str | None:
    return os.environ.get("OPENAI_API_KEY") or None
