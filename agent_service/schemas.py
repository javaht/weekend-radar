from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

PolicyAction = Literal["allow", "deny", "require_approval"]
RiskLevel = Literal["low", "medium", "high"]
ApprovalStatus = Literal["approved", "edited", "rejected"]


class ChatHistoryItem(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class AgentChatContext(BaseModel):
    city: str = "北京"
    activeTab: Optional[str] = None
    pageSummary: Optional[str] = None
    filters: Optional[dict[str, Any]] = None


class AgentChatRequest(BaseModel):
    message: str = Field(..., min_length=1, description="用户当前输入问题")
    history: list[ChatHistoryItem] = Field(default_factory=list)
    context: AgentChatContext = Field(default_factory=AgentChatContext)


class RecommendedEvent(BaseModel):
    name: str = Field(description="活动名称，必须严格来自工具返回的真实数据")
    date: str = Field(default="", description="活动日期或时间范围")
    district: str = Field(default="", description="所在城区")
    venue: str = Field(default="", description="场馆或地点")
    price: str = Field(default="", description="票价文本")
    reason: str = Field(description="结合用户需求的一句话推荐理由")
    url: str = Field(default="", description="活动详情链接，无则留空")


class AgentStructuredAnswer(BaseModel):
    summary: str = Field(description="直接回答用户问题的简洁中文总结")
    recommendations: list[RecommendedEvent] = Field(
        default_factory=list,
        description="从工具结果中筛选的推荐活动（最多 4 项，无则空列表）",
    )
    weather_tip: Optional[str] = Field(
        default=None,
        description="结合周末天气给出的出行或室内外建议（未查天气时为 null）",
    )
    follow_up_questions: list[str] = Field(
        default_factory=list,
        description="2-3 个用户接下来可能想追问的简短问题",
    )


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


class InterruptPayload(BaseModel):
    run_id: str
    step: int
    tool_name: str
    tool_args: dict[str, Any] = Field(default_factory=dict)
    risk_level: RiskLevel = "medium"
    reason: str
    editable_fields: list[str] = Field(default_factory=list)


class AgentResumeRequest(BaseModel):
    run_id: str = Field(..., min_length=1)
    decision: Literal["approve", "edit", "reject"]
    edited_args: Optional[dict[str, Any]] = None
    comment: Optional[str] = None


class AgentSyncResponse(BaseModel):
    status: Literal["completed", "interrupted", "blocked", "partial"] = "completed"
    answer: Optional[AgentStructuredAnswer] = None
    interrupt: Optional[InterruptPayload] = None
    trace: list[ReActStep] = Field(default_factory=list)
    stop_reason: str = "completed"
    token_usage: dict[str, int] = Field(default_factory=dict)
    elapsed_ms: int = 0
    cache_hits: int = 0
