from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

A2ATaskState = Literal[
    "submitted",
    "working",
    "input-required",
    "completed",
    "canceled",
    "failed",
]


class A2APart(BaseModel):
    kind: Literal["text", "data"] = "text"
    text: Optional[str] = None
    data: Optional[dict[str, Any]] = None
    mimeType: Optional[str] = None


class A2AMessage(BaseModel):
    role: Literal["user", "agent"] = "user"
    parts: list[A2APart] = Field(default_factory=list)
    messageId: str = ""
    taskId: Optional[str] = None
    contextId: Optional[str] = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class A2ATaskStatus(BaseModel):
    state: A2ATaskState = "submitted"
    message: Optional[A2AMessage] = None
    timestamp: str = ""


class A2AArtifact(BaseModel):
    artifactId: str
    name: str = "weekend-radar-result"
    parts: list[A2APart] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class A2ATask(BaseModel):
    id: str
    contextId: str
    kind: Literal["task"] = "task"
    status: A2ATaskStatus
    history: list[A2AMessage] = Field(default_factory=list)
    artifacts: list[A2AArtifact] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class AgentSkillCard(BaseModel):
    id: str
    name: str
    description: str
    tags: list[str] = Field(default_factory=list)
    examples: list[str] = Field(default_factory=list)


class AgentCapabilities(BaseModel):
    streaming: bool = True
    pushNotifications: bool = False
    stateTransitionHistory: bool = True


class AgentCard(BaseModel):
    name: str
    description: str
    url: str
    version: str = "1.0.0"
    protocolVersion: str = "0.2.5"
    capabilities: AgentCapabilities = Field(default_factory=AgentCapabilities)
    defaultInputModes: list[str] = Field(default_factory=lambda: ["text/plain", "application/json"])
    defaultOutputModes: list[str] = Field(default_factory=lambda: ["text/plain", "application/json"])
    skills: list[AgentSkillCard] = Field(default_factory=list)
