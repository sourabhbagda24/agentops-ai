from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, model_validator

Role = Literal["owner", "admin", "developer", "member", "viewer"]


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"
    refresh_token: str | None = None


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    organization_name: str = Field(min_length=2, max_length=160)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class RefreshRequest(BaseModel):
    refresh_token: str


class OrganizationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    plan: str = "free"


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    email: EmailStr
    role: str
    organization: OrganizationOut


class ToolRef(BaseModel):
    name: str
    args: dict = Field(default_factory=dict)


class AgentCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    role: str = Field(min_length=2, max_length=60)
    description: str = Field(default="", max_length=5000)
    config: dict = Field(default_factory=dict)
    system_prompt: str = Field(default="", max_length=20000)
    tools: list[ToolRef | str] = Field(default_factory=list)
    model_tier: str | None = None
    model_id: str | None = None
    regression_dataset_id: str | None = None


class AgentUpdate(BaseModel):
    description: str | None = Field(default=None, max_length=5000)
    config: dict | None = None
    is_active: bool | None = None
    system_prompt: str | None = Field(default=None, max_length=20000)
    tools: list[ToolRef | str] | None = None
    model_tier: str | None = None
    model_id: str | None = None
    status: Literal["draft", "active", "retired"] | None = None
    regression_dataset_id: str | None = None
    change_note: str = ""


class AgentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    role: str
    description: str
    config: dict
    system_prompt: str = ""
    tools: list = Field(default_factory=list)
    model_tier: str | None = None
    model_id: str | None = None
    status: str = "active"
    version: int = 1
    production_version: int | None = None
    is_active: bool
    created_at: datetime
    updated_at: datetime


class WorkflowStepCreate(BaseModel):
    key: str | None = Field(default=None, max_length=60, pattern=r"^[A-Za-z0-9_\-]+$")
    agent_role: str = Field(min_length=2, max_length=60)
    instructions: str = Field(default="", max_length=5000)
    depends_on: list[str] | None = None
    condition: str | None = Field(default=None, max_length=500)
    requires_approval: bool = False
    tools: list[str] = Field(default_factory=list)
    model_override: str | None = None
    max_retries: int = Field(default=2, ge=0, le=5)
    timeout_seconds: int = Field(default=120, ge=1, le=900)
    step_key: str | None = Field(default=None, max_length=60, pattern=r"^[A-Za-z0-9_\-]+$")


class WorkflowCreate(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    description: str = Field(default="", max_length=5000)
    max_revisions: int = Field(default=2, ge=0, le=3)
    budget_usd: float | None = Field(default=None, ge=0)
    sla_seconds: int | None = Field(default=None, ge=1)
    steps: list[WorkflowStepCreate] = Field(min_length=1, max_length=20)
    settings: dict = Field(default_factory=dict)
    notify_email: EmailStr | None = None  # e-mail the result here when a run finishes (needs SMTP_* configured)


class WorkflowStepOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    order_index: int
    step_key: str = ""
    agent_role: str
    instructions: str
    depends_on: list[str] | None = None
    condition: str | None = None
    requires_approval: bool = False
    tools: list = Field(default_factory=list)
    model_override: str | None = None
    max_retries: int = 2


class WorkflowOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    description: str
    status: str
    version: int = 1
    max_revisions: int = 2
    budget_usd: float | None = None
    sla_seconds: int | None = None
    notify_email: str | None = None
    created_at: datetime
    updated_at: datetime
    steps: list[WorkflowStepOut]

    @model_validator(mode="before")
    @classmethod
    def _notify_from_settings(cls, data):  # ORM object: expose settings_json["notify_email"] as a plain field
        if not isinstance(data, dict) and hasattr(data, "settings_json"):
            return {**{k: getattr(data, k, None) for k in cls.model_fields if k != "notify_email"}, "notify_email": (data.settings_json or {}).get("notify_email")}
        return data


class ExecuteRequest(BaseModel):
    input_text: str = Field(min_length=5, max_length=20000)
    idempotency_key: str | None = Field(default=None, max_length=120)
    extra_context: list[str] = Field(default_factory=list, max_length=20)


class ExecutionEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    sequence: int
    event_type: str
    step_key: str | None = None
    agent_role: str
    message: str
    tokens: int
    duration_ms: int
    created_at: datetime


class EvaluationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    evaluator_type: str
    completion_score: float
    grounding_score: float | None = None
    structure_score: float | None = None
    overall_score: float
    confidence: float | None = None
    details_json: dict = Field(default_factory=dict)
    human_score: float | None = None
    notes: str
    created_at: datetime


class ExecutionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    workflow_id: str
    trace_id: str
    status: str
    mode: str = "live"
    input_text: str
    output_text: str
    total_tokens: int
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost: float
    actual_cost: float = 0.0
    revision_count: int = 0
    attempt: int = 1
    failure_class: str | None = None
    error_message: str | None
    parent_execution_id: str | None = None
    queued_at: datetime | None = None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    events: list[ExecutionEventOut]
    evaluation: EvaluationOut | None = None


class MetricsOut(BaseModel):
    executions_total: int
    executions_succeeded: int
    executions_failed: int
    success_rate: float
    agents_total: int
    agents_active: int = 0
    workflows_total: int
    total_tokens: int
    estimated_cost: float
    actual_cost: float = 0.0
    avg_latency_ms: float | None = None
    p95_latency_ms: float | None = None
    avg_evaluation_score: float | None = None
    open_alerts: int = 0
    pending_approvals: int = 0
    latest_trace_id: str | None
    quality_trend: list[dict] = Field(default_factory=list)
    model_usage: list[dict] = Field(default_factory=list)
    agent_performance: list[dict] = Field(default_factory=list)
    recent_incidents: list[dict] = Field(default_factory=list)


class Message(BaseModel):
    detail: str
    data: dict[str, Any] = Field(default_factory=dict)