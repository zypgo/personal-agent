"""The public V3 JSON contract, shared by validation and OpenAPI generation.

The API deliberately authenticates *before* reading a request body and revalidates after that
await. FastAPI's automatic body injection would move that boundary, so endpoints use these
strict Pydantic models explicitly. Legacy requests ignore unknown fields for compatibility.
Private memory, Obsidian and MCP contracts reject them. A client cannot set authorization metadata.

公开的 V3 JSON 契约，校验和 OpenAPI 生成共用它。

这个 API 有意先认证、再读请求体，并在那次 await 之后重新校验。FastAPI 自动注入请求体，会把这条边界挪
走，所以各个端点明确使用这些严格的 Pydantic 模型。旧请求为兼容而忽略未知字段，记忆、Obsidian 及 MCP 拒绝
未知字段。客户端不能提供 actor、approver 或授权的元数据。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any, ClassVar, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, RootModel, model_validator

from personal_agent.execution.models import MAX_COMMAND_CHARS, MAX_FILE_BYTES, MAX_FILES

Identifier = Annotated[str, Field(max_length=80)]
Label = Annotated[str, Field(max_length=100)]
Code = Annotated[str, Field(max_length=200)]
PlanHash = Annotated[str, Field(max_length=64)]
Revision = Annotated[int, Field(ge=1)]
Paths = Annotated[list[str], Field(max_length=32)]
Grants = Annotated[list[str], Field(max_length=32)]
Output = Annotated[str, Field(max_length=100000)]
Role = Literal["owner", "member", "viewer"]


class RequestModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore", hide_input_in_errors=True)
    errors: ClassVar[dict[str, str]] = {}


class CreateSpace(RequestModel):
    name: Label


class ChangeMember(RequestModel):
    principal_id: Identifier
    revoke: bool = False
    role: Role | None = None

    @model_validator(mode="after")
    def role_for_change(self) -> ChangeMember:
        if not self.revoke and self.role is None:
            raise ValueError("A role is required when changing membership.")
        return self


class InviteMember(RequestModel):
    role: Role = "member"
    label: Label = ""


class RedeemCode(RequestModel):
    code: Code = Field(repr=False)


class Enroll(RedeemCode):
    display_name: Label = "Member"
    require_existing_session: bool = False


class PairDevice(RequestModel):
    label: Label = ""


class RevokeChannel(RequestModel):
    channel: Annotated[str, Field(max_length=200)]
    account_id: Annotated[str, Field(max_length=200)]
    sender_id: Annotated[str, Field(max_length=200)]


class ExecutionInput(RequestModel):
    command: Annotated[str, Field(max_length=MAX_COMMAND_CHARS)]
    timeout_s: Annotated[float, Field(ge=1, le=3600, allow_inf_nan=False)] = 900
    input_paths: Paths = Field(default_factory=list)
    output_paths: Paths = Field(default_factory=list)


class CreateTask(ExecutionInput):
    title: Annotated[str, Field(max_length=200)]
    client_request_id: Annotated[str, Field(max_length=128)]


class ReviseTask(RequestModel):
    revision: Revision
    title: Annotated[str, Field(max_length=200)]
    errors: ClassVar[dict[str, str]] = {"revision": "revision must be a positive integer."}


class AddStep(ExecutionInput):
    expected_revision: Revision = Field(
        validation_alias=AliasChoices("expected_revision", "revision")
    )
    step_id: Annotated[str, Field(max_length=2)]
    errors: ClassVar[dict[str, str]] = {
        "expected_revision": "expected_revision must be a positive integer.",
        "revision": "expected_revision must be a positive integer.",
    }


class AskQuestion(RequestModel):
    expected_revision: Revision
    question: Annotated[str, Field(max_length=1000)]
    choices: Annotated[list[Annotated[str, Field(max_length=200)]], Field(max_length=10)] = Field(
        default_factory=list
    )
    request_id: Annotated[str, Field(max_length=128)]
    errors: ClassVar[dict[str, str]] = {
        "expected_revision": "expected_revision must be a positive integer."
    }


class AnswerQuestion(RequestModel):
    expected_revision: Revision
    answer: Annotated[str, Field(max_length=4000)]
    errors: ClassVar[dict[str, str]] = {
        "expected_revision": "expected_revision must be a positive integer."
    }


class ApproveJob(RequestModel):
    plan_hash: PlanHash
    allowed: bool
    errors: ClassVar[dict[str, str]] = {"allowed": "allowed must be a boolean."}


class ReviewJob(ApproveJob):
    space_id: Identifier
    job_id: Annotated[str, Field(max_length=64)]


class WriteKnowledge(RequestModel):
    path: Annotated[str, Field(max_length=100)]
    text: Annotated[str, Field(max_length=30000)]
    revision: Annotated[int, Field(ge=0)] = 0


ObsidianSource = Literal["local", "remote"]
ObsidianReadAction = Literal[
    "check", "list", "search", "read", "backlinks", "tags", "tasks", "daily"
]
ObsidianWriteAction = Literal["create", "append"]
ObsidianPolicy = Literal["off", "ask"]


class ObsidianQuery(RequestModel):
    """Owner only. Search needs query. Read and backlinks need a note path.
    Only list, search, backlinks, tags and tasks take pagination fields.
    """

    model_config = ConfigDict(extra="forbid")
    source: ObsidianSource
    action: ObsidianReadAction
    path: str = Field("", max_length=1024, repr=False)
    query: str = Field("", max_length=200, repr=False)
    limit: int = Field(20, ge=1, le=50)
    offset: int = Field(0, ge=0, le=5000)

    @model_validator(mode="after")
    def for_action(self) -> ObsidianQuery:
        fields = self.model_fields_set
        if self.action == "search":
            if not self.query.strip():
                raise ValueError("A search needs a query.")
        elif "query" in fields:
            raise ValueError("Only search accepts a query.")
        if self.action in ("check", "daily") and "path" in fields:
            raise ValueError("Unexpected path.")
        if self.action in ("read", "backlinks") and not self.path:
            raise ValueError("A note path is required.")
        if self.action in ("check", "daily", "read") and fields & {"limit", "offset"}:
            raise ValueError("This operation has no pages.")
        return self


class ObsidianWrite(RequestModel):
    """Owner only. Confirm one creation or append to the revision just read."""

    model_config = ConfigDict(extra="forbid")
    source: ObsidianSource
    action: ObsidianWriteAction
    path: str = Field(min_length=1, max_length=1024, repr=False)
    text: str = Field(
        min_length=1, max_length=65536, repr=False, description="At most 65536 UTF-8 bytes."
    )
    rev: str = Field("", max_length=256, repr=False)
    confirm: bool = Field(json_schema_extra={"const": True})

    @model_validator(mode="after")
    def confirmed_change(self) -> ObsidianWrite:
        if self.confirm is not True or not self.text.strip():
            raise ValueError("Explicit confirmation and text are required.")
        if self.action == "create":
            if self.rev:
                raise ValueError("A new note has no revision.")
        elif not self.rev.strip() or not self.rev.isprintable():
            raise ValueError("Appending needs the revision just read.")
        return self


class WriteNote(RequestModel):
    path: Annotated[str, Field(min_length=1, max_length=300)]
    text: Annotated[str, Field(max_length=400_000)]
    mode: Literal["create", "replace", "append"] = "replace"
    rev: Annotated[str, Field(max_length=64)] = ""


class RestoreNote(RequestModel):
    version_id: Annotated[int, Field(ge=1)]


class InviteNode(RequestModel):
    space_ids: Grants = Field(default_factory=list)
    label: Label = ""


class PairNode(RedeemCode):
    capabilities: Grants = Field(default_factory=list)


class ClaimNode(RequestModel):
    capabilities: Grants = Field(default_factory=list)


class NodeAttempt(RequestModel):
    space_id: Identifier
    generation: int
    plan_hash: PlanHash


class AdmitAttempt(NodeAttempt):
    resource_id: Annotated[str, Field(max_length=256)]


class ObserveAttempt(NodeAttempt):
    state: Annotated[str, Field(max_length=30)]
    sequence: Annotated[int, Field(ge=0)] | None = None
    stdout: Output = ""
    stderr: Output = ""


class TransferFile(RequestModel):
    path: Annotated[str, Field(max_length=500)]
    size: Annotated[int, Field(ge=0, le=MAX_FILE_BYTES)]
    sha256: Annotated[str, Field(max_length=64)]
    content_base64: Annotated[str, Field(max_length=4 * ((MAX_FILE_BYTES + 2) // 3))] = Field(
        repr=False
    )


class CompleteAttempt(NodeAttempt):
    status: Annotated[str, Field(max_length=30)]
    exit_code: Annotated[int, Field(ge=-256, le=255)] | None = None
    stdout: Output = ""
    stderr: Output = ""
    artifacts: Annotated[list[TransferFile], Field(max_length=MAX_FILES)] | None = None


class CleanupAttempt(NodeAttempt):
    released: bool
    errors: ClassVar[dict[str, str]] = {"released": "released must be a boolean."}


NODE_ACTIONS: dict[str, type[NodeAttempt]] = {
    "status": NodeAttempt,
    "admit": AdmitAttempt,
    "observe": ObserveAttempt,
    "complete": CompleteAttempt,
    "cleanup": CleanupAttempt,
}


class NodeOperationRequest(
    RootModel[NodeAttempt | AdmitAttempt | ObserveAttempt | CompleteAttempt | CleanupAttempt]
):
    """The operation in the URL selects the exact request variant."""


class ResponseModel(BaseModel):
    """Known fields are typed; stores may add compatible fields without truncating a response."""

    model_config = ConfigDict(extra="allow")


class Principal(ResponseModel):
    id: str
    display_name: str
    is_admin: bool
    authz_version: int
    created_at: float


class Space(ResponseModel):
    id: str
    kind: Literal["personal", "project"]
    name: str
    owner_id: str
    created_at: float


class IdentityResponse(ResponseModel):
    principal: Principal
    spaces: list[Space]
    space_id: str
    role: Role
    page_context: str = Field(pattern=r"^[a-f0-9]{32}$")
    chat_generation: str = Field(pattern=r"^[a-f0-9]{32}$")


class SpaceResponse(ResponseModel):
    space: Space


class OkResponse(ResponseModel):
    ok: bool


class EnrollmentResponse(OkResponse):
    """Where accepting the invitation landed the person.

    `created`: a new identity was made. `joined`: the project gained a member; False when they
    were already in it (the invitation is then left unused). `role` is the one they hold now."""

    recovery_code: str | None
    created: bool
    joined: bool
    space: Space
    role: Role


class InvitePreviewResponse(ResponseModel):
    space_name: str
    role: Role
    invited_by: str
    expires_at: float
    already_member: bool


class RevokedResponse(ResponseModel):
    revoked: int


class ErrorResponse(BaseModel):
    error: str


class CodeResponse(ResponseModel):
    code: str


class InvitationResponse(CodeResponse):
    expires_at: float


class TaskRecord(ResponseModel):
    id: str
    actor_id: str
    title: str
    state: str
    revision: int
    created_at: float
    updated_at: float
    jobs: list[dict[str, Any]] = Field(default_factory=list)
    questions: list[dict[str, Any]] = Field(default_factory=list)


class TaskResponse(ResponseModel):
    task: TaskRecord


class TaskDetailResponse(TaskResponse):
    jobs: list[dict[str, Any]]


class TasksResponse(ResponseModel):
    tasks: list[TaskRecord]


class JobResponse(ResponseModel):
    job: dict[str, Any]


class QuestionResponse(ResponseModel):
    question: dict[str, Any]


class MembersResponse(ResponseModel):
    members: list[dict[str, Any]]


class DevicesResponse(ResponseModel):
    devices: list[dict[str, Any]]


class ChannelsResponse(ResponseModel):
    bindings: list[dict[str, Any]]


class ReviewsResponse(ResponseModel):
    pending: list[dict[str, Any]]


class LogsResponse(ResponseModel):
    logs: list[dict[str, Any]]
    snapshots: bool


class KnowledgeDocument(ResponseModel):
    path: str
    text: str
    revision: int


class KnowledgeResponse(ResponseModel):
    documents: list[KnowledgeDocument]


class HistoryResponse(ResponseModel):
    versions: list[dict[str, Any]]


class VaultStatus(ResponseModel):
    enabled: bool
    exists: bool = False
    root: str | None = None
    notes: int = 0
    areas: dict[str, int] = Field(default_factory=dict)
    other: int = 0
    skipped: int = 0
    backlog: int = 0
    issues: dict[str, int] = Field(default_factory=dict)
    max_note_bytes: int = 0


class VaultNotes(ResponseModel):
    folder: str
    query: str
    folders: list[dict[str, Any]]
    notes: list[dict[str, Any]]


class VaultNoteRecord(ResponseModel):
    path: str
    title: str
    text: str
    rev: str
    type: str
    status: str
    origin: str
    outside: bool
    generated: bool
    tags: list[str]
    aliases: list[str]
    outgoing: list[dict[str, str]]
    missing: list[str]
    backlinks: list[dict[str, str]]
    updated: float
    size: int
    obsidian: str | None = None


class VaultNoteResponse(ResponseModel):
    note: VaultNoteRecord
    notice: str = ""


class VaultHistoryResponse(ResponseModel):
    path: str
    versions: list[dict[str, Any]]


class VaultRestoreResponse(ResponseModel):
    path: str


class VaultIssues(ResponseModel):
    issues: list[dict[str, str]]
    counts: dict[str, int]


class _ObsidianResult(ResponseModel):
    """Reject unexpected adapter data, including internal configuration and URLs."""

    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class ObsidianSourceStatus(_ObsidianResult):
    source: ObsidianSource
    state: Literal["configured", "disabled", "unconfigured", "incomplete"]
    write: ObsidianPolicy
    actions: list[ObsidianReadAction]


class ObsidianStatus(_ObsidianResult):
    sources: list[ObsidianSourceStatus] = Field(min_length=2, max_length=2)


class ObsidianCheck(_ObsidianResult):
    source: ObsidianSource
    action: Literal["check"]
    readable: bool
    write: ObsidianPolicy


class ObsidianFolder(_ObsidianResult):
    kind: Literal["folder"]
    path: str
    title: str


class ObsidianNoteItem(_ObsidianResult):
    kind: Literal["note"]
    path: str
    title: str
    snippet: str = ""


class ObsidianTag(_ObsidianResult):
    kind: Literal["tag"]
    title: str
    count: int = Field(ge=0)


class ObsidianTask(_ObsidianResult):
    kind: Literal["task"]
    path: str
    title: str
    line: int = Field(ge=1)
    done: bool


class ObsidianPage(_ObsidianResult):
    source: ObsidianSource
    action: Literal["list", "search", "backlinks", "tags", "tasks"]
    items: list[ObsidianFolder | ObsidianNoteItem | ObsidianTag | ObsidianTask] = Field(
        max_length=50
    )
    truncated: bool
    next_offset: int | None = Field(ge=0, le=5000)


class ObsidianNote(_ObsidianResult):
    source: ObsidianSource
    action: Literal["read", "daily"]
    path: str
    title: str
    text: str = Field(repr=False)
    rev: str = Field(max_length=256, repr=False)
    writable: bool
    truncated: bool
    tags: list[str] = Field(default_factory=list)
    links: list[str] = Field(default_factory=list)
    backlinks: list[str] = Field(default_factory=list)


class ObsidianQueryResult(RootModel[ObsidianCheck | ObsidianPage | ObsidianNote]):
    pass


class ObsidianReceipt(_ObsidianResult):
    source: ObsidianSource
    action: ObsidianWriteAction
    path: str
    created: bool
    rev: str = Field(max_length=256, repr=False)


class NodesResponse(ResponseModel):
    nodes: list[dict[str, Any]]


class PairNodeResponse(ResponseModel):
    node: dict[str, Any]
    token: str


class ClaimResponse(ResponseModel):
    attempt: dict[str, Any] | None


class AttemptResponse(ResponseModel):
    accepted: bool
    attempt: dict[str, Any]


class AttemptStatusResponse(ResponseModel):
    authorized: bool
    desired_state: str
    state: str
    generation: int


class NodeOperationResponse(RootModel[AttemptResponse | AttemptStatusResponse]):
    pass


# Browser-only operations reject any unrecognized field or implicit conversion.
# 私有操作拒绝额外字段和隐式类型转换。修订、代次和消息编号必须能在浏览器中无损比较。
_SAFE_INTEGER = 2**53 - 1
MemoryId = Annotated[str, Field(pattern="^[a-f0-9]{32}$")]
PositiveId = Annotated[int, Field(ge=1, le=_SAFE_INTEGER)]
PreferenceVersion = Annotated[int, Field(ge=0, le=_SAFE_INTEGER)]
LineNumber = Annotated[int, Field(ge=1, le=65536)]
MemoryCursor = Annotated[str, Field(max_length=512)]
MemoryTitle = Annotated[str, Field(min_length=1, max_length=120, pattern=r"^[^\r\n]+$")]
MemoryReason = Literal["phrase", "title", "terms"]
MemoryText = Annotated[
    str, Field(max_length=65536, repr=False, description="At most 65536 UTF-8 bytes.")
]


class _Private(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, hide_input_in_errors=True, allow_inf_nan=False
    )


class MemoryRef(_Private):
    id: MemoryId
    generation: PositiveId
    revision: PositiveId


class MemoryList(_Private):
    action: Literal["list"]
    query: str = Field("", max_length=256, repr=False)
    cursor: MemoryCursor | None = None
    limit: int = Field(20, ge=1, le=64)
    include_paused: bool = False


class MemoryOpen(MemoryRef):
    action: Literal["open"]


class MemoryReceiptRequest(_Private):
    action: Literal["receipt"]
    turn_id: PositiveId


class MemoryQuery(
    RootModel[
        Annotated[MemoryList | MemoryOpen | MemoryReceiptRequest, Field(discriminator="action")]
    ]
):
    pass


class MemoryPreference(_Private):
    enabled: bool
    version: PreferenceVersion


class SetMemoryPreference(MemoryPreference):
    action: Literal["preference"]


class ChatSource(_Private):
    turn_id: PositiveId


class CreateMemory(_Private):
    action: Literal["create"]
    title: MemoryTitle
    text: MemoryText
    request_id: str = Field(pattern=r"^[a-zA-Z0-9_.-]{1,128}$")
    source: ChatSource | None = None

    @model_validator(mode="after")
    def nonempty(self) -> CreateMemory:
        if not self.title.strip() or not self.text.strip():
            raise ValueError("A memory needs a title and text.")
        return self


class CorrectMemory(MemoryRef):
    action: Literal["correct"]
    line_start: LineNumber
    line_end: LineNumber
    expected: MemoryText
    replacement: MemoryText

    @model_validator(mode="after")
    def exact_lines(self) -> CorrectMemory:
        if self.line_end - self.line_start != self.expected.count("\n"):
            raise ValueError("A correction needs the exact original lines and a replacement.")
        return self


class PauseMemory(MemoryRef):
    action: Literal["pause"]
    paused: bool


class DeleteMemory(MemoryRef):
    action: Literal["delete"]
    confirm: bool = Field(json_schema_extra={"const": True})

    @model_validator(mode="after")
    def confirmed(self) -> DeleteMemory:
        if self.confirm is not True:
            raise ValueError("Deletion requires confirmation.")
        return self


class MemoryWrite(
    RootModel[
        Annotated[
            SetMemoryPreference | CreateMemory | CorrectMemory | PauseMemory | DeleteMemory,
            Field(discriminator="action"),
        ]
    ]
):
    pass


class MemorySource(_Private):
    kind: Literal["manual", "chat", "agent", "dream", "external", "unknown"]
    turn_id: PositiveId | None = None


class MemoryHit(_Private):
    reason: MemoryReason
    line_start: LineNumber
    line_end: LineNumber
    excerpt: str = Field(max_length=240, repr=False)


class MemoryItem(MemoryRef):
    title: MemoryTitle
    paused: bool
    expired: bool
    updated_at: float
    source: MemorySource
    hit: MemoryHit | None = None


class MemoryDetail(MemoryItem):
    text: str = Field(repr=False)
    can_edit: bool


class MemoryPage(_Private):
    items: list[MemoryItem] = Field(max_length=64)
    next_cursor: MemoryCursor | None
    partial: bool


class MemoryRemoved(MemoryRef):
    status: Literal["removed"]


class CurrentMemory(MemoryRef):
    status: Literal["current"]
    reason: MemoryReason
    line_start: LineNumber
    line_end: LineNumber


class PastMemory(_Private):
    status: Literal["updated", "paused", "expired", "removed", "unavailable"]
    reason: MemoryReason


class MemoryCount(_Private):
    count: int = Field(ge=1, le=3)


class MemoryReceipt(MemoryCount):
    items: list[CurrentMemory | PastMemory] = Field(min_length=1, max_length=3)

    @model_validator(mode="after")
    def complete(self) -> MemoryReceipt:
        if len(self.items) != self.count or any(
            isinstance(item, CurrentMemory) and item.line_end < item.line_start
            for item in self.items
        ):
            raise ValueError("Invalid receipt.")
        return self


class MemoryQueryResult(RootModel[MemoryPage | MemoryDetail | MemoryReceipt]):
    pass


class MemoryWriteResult(RootModel[MemoryPreference | MemoryDetail | MemoryRemoved]):
    pass


McpCount = Annotated[int, Field(ge=0, le=999)]


class McpCounts(_Private):
    configured: McpCount
    disabled: McpCount
    unchecked: McpCount
    review: McpCount
    login: McpCount
    stale: McpCount
    unavailable: McpCount
    available: McpCount


class McpCapabilities(_Private):
    tools: bool
    resources: bool
    templates: bool
    prompts: bool
    completions: bool
    tasks: bool


class McpDiagnostics(_Private):
    status: Literal[
        "unconfigured",
        "disabled",
        "unchecked",
        "review",
        "login",
        "stale",
        "unavailable",
        "available",
    ]
    counts: McpCounts
    capabilities: McpCapabilities


class DiagnosticsResponse(ResponseModel):
    budget: dict[str, float]
    tasks: dict[str, int]
    outbox: dict[str, int]
    nodes: list[dict[str, Any]]
    cleanup_pending: int


@dataclass(frozen=True)
class RouteContract:
    path: str
    handler: str
    method: str = "GET"
    request: type[BaseModel] | None = None
    response: type[BaseModel] | None = None
    status: int = 200
    authority: Literal["session", "space", "personal", "owner", "node", "public"] = "space"


ROUTES = (
    RouteContract("/me", "me", response=IdentityResponse),
    RouteContract("/spaces", "create_space", "POST", CreateSpace, SpaceResponse, 201, "session"),
    RouteContract("/members", "members", response=MembersResponse),
    RouteContract("/members", "members", "POST", ChangeMember, MembersResponse),
    RouteContract("/invites", "invite", "POST", InviteMember, InvitationResponse, 201),
    RouteContract("/invites/revoke", "invites_revoke", "POST", response=RevokedResponse),
    RouteContract(
        "/invites/preview",
        "invite_preview",
        "POST",
        RedeemCode,
        InvitePreviewResponse,
        authority="public",
    ),
    RouteContract("/enroll", "enroll", "POST", Enroll, EnrollmentResponse, authority="public"),
    RouteContract("/recover", "recover", "POST", RedeemCode, OkResponse, authority="public"),
    RouteContract("/recovery-code", "recovery", "POST", response=CodeResponse, authority="session"),
    RouteContract("/devices", "devices", response=DevicesResponse, authority="session"),
    RouteContract(
        "/devices/pair", "device_pair", "POST", PairDevice, InvitationResponse, authority="session"
    ),
    RouteContract(
        "/devices/{device_id:int}/revoke",
        "device_revoke",
        "POST",
        response=OkResponse,
        authority="session",
    ),
    RouteContract("/channel-binding", "channel_pair", "POST", response=InvitationResponse),
    RouteContract("/channel-bindings", "channel_bindings", response=ChannelsResponse),
    RouteContract("/channel-bindings/revoke", "channel_revoke", "POST", RevokeChannel, OkResponse),
    RouteContract("/tasks", "tasks", response=TasksResponse),
    RouteContract("/tasks", "tasks", "POST", CreateTask, TaskResponse, 201),
    RouteContract("/tasks/{task_id}", "task", response=TaskDetailResponse),
    RouteContract("/tasks/{task_id}/cancel", "cancel", "POST", response=TaskResponse),
    RouteContract("/tasks/{task_id}/revise", "revise", "POST", ReviseTask, TaskResponse),
    RouteContract("/tasks/{task_id}/steps", "step", "POST", AddStep, JobResponse, 201),
    RouteContract(
        "/tasks/{task_id}/questions", "question", "POST", AskQuestion, QuestionResponse, 201
    ),
    RouteContract(
        "/tasks/{task_id}/questions/{question_id}/answer",
        "answer_question",
        "POST",
        AnswerQuestion,
        QuestionResponse,
    ),
    RouteContract("/jobs/{job_id}/approve", "approve", "POST", ApproveJob, JobResponse),
    RouteContract("/review-jobs", "review", response=ReviewsResponse, authority="session"),
    RouteContract("/review-jobs", "review", "POST", ReviewJob, JobResponse, authority="session"),
    RouteContract("/attempts/{attempt_id}/logs", "logs", response=LogsResponse),
    RouteContract("/knowledge", "knowledge", response=KnowledgeResponse),
    RouteContract("/knowledge", "knowledge", "POST", WriteKnowledge, KnowledgeResponse),
    RouteContract("/knowledge/history", "knowledge_history", response=HistoryResponse),
    RouteContract("/vault", "vault_status", response=VaultStatus),
    RouteContract("/vault/notes", "vault_notes", response=VaultNotes),
    RouteContract("/vault/note", "vault_note", response=VaultNoteResponse),
    RouteContract("/vault/note", "vault_note", "POST", WriteNote, VaultNoteResponse),
    RouteContract("/vault/history", "vault_history", response=VaultHistoryResponse),
    RouteContract("/vault/restore", "vault_restore", "POST", RestoreNote, VaultRestoreResponse),
    RouteContract("/vault/lint", "vault_lint", response=VaultIssues),
    RouteContract("/memory", "memory_status", response=MemoryPreference, authority="personal"),
    RouteContract(
        "/memory/query",
        "memory_query",
        "POST",
        MemoryQuery,
        MemoryQueryResult,
        authority="personal",
    ),
    RouteContract(
        "/memory/write",
        "memory_write",
        "POST",
        MemoryWrite,
        MemoryWriteResult,
        authority="personal",
    ),
    RouteContract("/mcp", "mcp_status", response=McpDiagnostics, authority="owner"),
    RouteContract("/obsidian", "obsidian_status", response=ObsidianStatus, authority="owner"),
    RouteContract(
        "/obsidian/query",
        "obsidian_query",
        "POST",
        ObsidianQuery,
        ObsidianQueryResult,
        authority="owner",
    ),
    RouteContract(
        "/obsidian/write",
        "obsidian_write",
        "POST",
        ObsidianWrite,
        ObsidianReceipt,
        authority="owner",
    ),
    RouteContract("/diagnostics", "diagnostics", response=DiagnosticsResponse),
    RouteContract("/nodes", "node_list", response=NodesResponse),
    RouteContract(
        "/node-invites", "node_invite", "POST", InviteNode, InvitationResponse, 201, "session"
    ),
    RouteContract(
        "/nodes/{node_id}/revoke", "node_revoke", "POST", response=OkResponse, authority="session"
    ),
    RouteContract(
        "/nodes/pair", "node_pair", "POST", PairNode, PairNodeResponse, authority="public"
    ),
    RouteContract("/nodes/claim", "node_claim", "POST", ClaimNode, ClaimResponse, authority="node"),
    RouteContract(
        "/nodes/attempts/{attempt_id}/{action}",
        "node_attempt",
        "POST",
        NodeOperationRequest,
        NodeOperationResponse,
        authority="node",
    ),
)
