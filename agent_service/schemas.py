from __future__ import annotations

from typing import Annotated, Any, Literal, Optional

from pydantic import AliasChoices, BaseModel, Field

PolicyAction = Literal["allow", "deny", "require_approval"]
RiskLevel = Literal["low", "medium", "high"]
ApprovalStatus = Literal["approved", "edited", "rejected"]
InterruptKind = Literal[
    "tool_approval", "clarification", "location_request", "plan_approval"
]


class UserLocation(BaseModel):
    city: Optional[str] = None
    district: Optional[str] = None
    area: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    source: Optional[Literal["geolocation", "district_pick", "manual", "ip"]] = None
    label: Optional[str] = None


class LocationResolveRequest(BaseModel):
    city: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    district: Optional[str] = None
    area: Optional[str] = None
    source: Optional[Literal["geolocation", "district_pick", "manual", "ip"]] = None


class RetrievalSearchRequest(BaseModel):
    query: str = Field(..., min_length=1)
    city: str = "北京"
    district: Optional[str] = None
    is_free: Optional[bool] = None
    user_id: Optional[str] = None
    top_k: int = Field(default=6, ge=1, le=20)
    mode: Literal[
        "agentic", "hybrid", "bm25", "vector", "hybrid_hyde", "hybrid_hyde_graph"
    ] = "agentic"


class EmbeddingConfigUpdateRequest(BaseModel):
    base_url: Optional[str] = None
    model: Optional[str] = None
    rerank_model: Optional[str] = None
    key: Optional[str] = None
    clear_key: bool = False
    resync: bool = False


class EmbeddingModelsRequest(BaseModel):
    base_url: Optional[str] = None
    key: Optional[str] = None


class ChatHistoryItem(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class AgentFeedbackContext(BaseModel):
    city: str = "北京"
    userId: Optional[str] = None
    # JSON object keys are canonical Radar IDs; one current mark per event, never a click log.
    eventFeedback: dict[Annotated[str, Field(pattern=r"^[1-9]\d{0,15}$")], Literal["want", "hidden"]] = Field(
        default_factory=dict, max_length=128
    )


class AgentChatContext(AgentFeedbackContext):
    activeTab: Optional[str] = None
    pageSummary: Optional[str] = None
    filters: Optional[dict[str, Any]] = None
    userRole: Optional[Literal["viewer", "operator", "admin"]] = None
    sessionId: Optional[str] = None
    userLocation: Optional[UserLocation] = None
    planMode: bool = False
    activeSkills: Optional[list[str]] = None


class AgentChatRequest(BaseModel):
    message: str = Field(..., min_length=1, description="用户当前输入问题")
    history: list[ChatHistoryItem] = Field(default_factory=list)
    context: AgentChatContext = Field(default_factory=AgentChatContext)
    clientRequestId: Optional[str] = None
    plan_mode: Optional[bool] = None


class EventSelection(BaseModel):
    event_id: Optional[int] = Field(
        default=None, validation_alias=AliasChoices("event_id", "id"),
        description="工具返回的活动 id 或 event_id；没有编号时留空",
    )
    name: str = Field(default="", description="仅在活动没有编号时填写原始全名")
    reason: str = Field(description="结合用户需求的一句话推荐理由")


class RecommendedEvent(EventSelection):
    date: str = Field(default="", description="活动日期或时间范围")
    district: str = Field(default="", description="所在城区")
    venue: str = Field(default="", description="场馆或地点")
    price: str = Field(default="", description="票价文本")
    url: str = Field(default="", description="活动详情链接，无则留空")


class _AnswerFields(BaseModel):
    summary: str = Field(description="直接回答用户问题的简洁中文总结")
    weather_tip: Optional[str] = Field(
        default=None,
        description="结合周末天气给出的出行或室内外建议（未查天气时为 null）",
    )
    follow_up_questions: list[str] = Field(
        default_factory=list,
        description="2-3 个用户接下来可能想追问的简短问题",
    )


class AnswerSelection(_AnswerFields):
    recommendations: list[EventSelection] = Field(
        default_factory=list, description="从工具结果中选择最多 4 项活动，无则空列表",
    )


class AgentStructuredAnswer(_AnswerFields):
    recommendations: list[RecommendedEvent] = Field(default_factory=list)


class ReActStep(BaseModel):
    step: int
    thought: str = ""
    tool_name: str
    tool_args: dict[str, Any] = Field(default_factory=dict)
    observation_summary: str = ""
    ok: bool = True
    policy_action: PolicyAction = "allow"
    policy_reason: str = ""
    approval_status: Optional[ApprovalStatus] = None
    cache_hit: bool = False
    duration_ms: int = 0
    error_code: Optional[str] = None
    replayed: bool = False


class ClarificationOption(BaseModel):
    label: str
    description: Optional[str] = None
    value: Optional[str] = None


class ClarificationPayload(BaseModel):
    question: str
    reason: str = ""
    options: list[ClarificationOption] = Field(default_factory=list)
    allow_multiple: bool = False
    allow_custom_input: bool = True
    input_placeholder: str = "或直接输入你的具体需求..."


class LocationRequestPayload(BaseModel):
    city: str = "北京"
    reason: str = ""
    suggested_districts: list[str] = Field(default_factory=list)


class PlanStepItem(BaseModel):
    id: int
    title: str
    tool: Optional[str] = None
    read_only: bool = True
    status: str = "pending"


class PlanApprovalPayload(BaseModel):
    title: str = "执行计划草案"
    summary: str = ""
    revision: int = 1
    assigned_agent: str = "discovery"
    assigned_agent_label: str = "活动发现专家"
    matched_skills: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    estimated_tools: list[str] = Field(default_factory=list)
    has_side_effects: bool = False
    steps: list[PlanStepItem] = Field(default_factory=list)


class InterruptPayload(BaseModel):
    run_id: str
    step: int
    kind: InterruptKind = "tool_approval"
    tool_name: str
    tool_args: dict[str, Any] = Field(default_factory=dict)
    risk_level: RiskLevel = "medium"
    reason: str
    editable_fields: list[str] = Field(default_factory=list)
    clarification: Optional[ClarificationPayload] = None
    location_prompt: Optional[LocationRequestPayload] = None
    plan_approval: Optional[PlanApprovalPayload] = None


class AgentResumeRequest(BaseModel):
    run_id: str = Field(..., min_length=1)
    context: Optional[AgentFeedbackContext] = None
    decision: Literal[
        "approve",
        "edit",
        "reject",
        "clarify",
        "provide_location",
        "approve_plan",
        "revise_plan",
        "cancel_plan",
    ]
    edited_args: Optional[dict[str, Any]] = None
    comment: Optional[str] = None
    selected_options: Optional[list[str]] = None
    custom_input: Optional[str] = None
    location: Optional[UserLocation] = None
    idempotencyKey: Optional[str] = None


class AgentSyncResponse(BaseModel):
    status: Literal["completed", "interrupted", "blocked", "partial"] = "completed"
    answer: Optional[AgentStructuredAnswer] = None
    interrupt: Optional[InterruptPayload] = None
    trace: list[ReActStep] = Field(default_factory=list)
    stop_reason: str = "completed"
    token_usage: dict[str, int] = Field(default_factory=dict)
    elapsed_ms: int = 0
    cache_hits: int = 0
    run_id: str = ""
    trace_id: str = ""
    recalled_memories: int = 0
    active_agent: str = ""
    active_agent_label: str = ""
    matched_skills: list[str] = Field(default_factory=list)
    handoff_history: list[dict[str, Any]] = Field(default_factory=list)
