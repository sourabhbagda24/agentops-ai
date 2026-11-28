"""Platform models: governance, models/routing, telemetry, evaluation, experiments, tenancy, marketplace.

Every tenant-owned table carries organization_id. AgentTemplate allows NULL for built-in global templates.
"""
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base
from .models import new_id, now_utc


class OrgOwned:
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc, nullable=False)


def _dt(nullable: bool = True):
    return mapped_column(DateTime(timezone=True), nullable=nullable)


# ----------------------------------------------------------------------------- tenancy & access
class Workspace(OrgOwned, Base):
    __tablename__ = "workspaces"
    __table_args__ = (UniqueConstraint("organization_id", "name", name="uq_workspace_org_name"),)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)


class Invitation(OrgOwned, Base):
    __tablename__ = "invitations"
    email: Mapped[str] = mapped_column(String(320), nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(40), default="member", nullable=False)
    token_hash: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    invited_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    accepted_at: Mapped[datetime | None] = _dt()


class ApiKey(OrgOwned, Base):
    __tablename__ = "api_keys"
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    prefix: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    key_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    role: Mapped[str] = mapped_column(String(40), default="developer", nullable=False)
    scopes: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    expires_at: Mapped[datetime | None] = _dt()
    last_used_at: Mapped[datetime | None] = _dt()
    revoked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class ProviderCredential(OrgOwned, Base):
    __tablename__ = "provider_credentials"
    __table_args__ = (UniqueConstraint("organization_id", "provider", name="uq_cred_org_provider"),)
    provider: Mapped[str] = mapped_column(String(40), nullable=False)
    encrypted_key: Mapped[str] = mapped_column(Text, nullable=False)
    last4: Mapped[str] = mapped_column(String(8), default="", nullable=False)
    label: Mapped[str] = mapped_column(String(120), default="", nullable=False)


class Subscription(OrgOwned, Base):
    __tablename__ = "subscriptions"
    plan: Mapped[str] = mapped_column(String(40), default="free", nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="active", nullable=False)
    limits: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    period_start: Mapped[datetime | None] = _dt()
    period_end: Mapped[datetime | None] = _dt()
    external_ref: Mapped[str | None] = mapped_column(String(120), nullable=True)


class UsageRecord(OrgOwned, Base):
    __tablename__ = "usage_records"
    __table_args__ = (Index("ix_usage_org_kind_time", "organization_id", "kind", "created_at"),)
    kind: Mapped[str] = mapped_column(String(30), nullable=False)  # execution|tokens|cost
    quantity: Mapped[float] = mapped_column(Float, nullable=False)
    execution_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    meta: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)


# ----------------------------------------------------------------------------- governance
class AuditLog(OrgOwned, Base):
    __tablename__ = "audit_logs"
    __table_args__ = (Index("ix_audit_org_time", "organization_id", "created_at"),)
    actor_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    actor_type: Mapped[str] = mapped_column(String(20), default="user", nullable=False)
    action: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    resource_type: Mapped[str] = mapped_column(String(60), default="", nullable=False)
    resource_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    detail: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)


class SecurityEvent(OrgOwned, Base):
    __tablename__ = "security_events"
    kind: Mapped[str] = mapped_column(String(60), nullable=False, index=True)  # prompt_injection|pii|secret_leak|tool_denied|rate_limit|auth
    severity: Mapped[str] = mapped_column(String(20), default="medium", nullable=False)
    execution_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    step_key: Mapped[str | None] = mapped_column(String(60), nullable=True)
    blocked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    detail: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)


class ToolPolicy(OrgOwned, Base):
    __tablename__ = "tool_policies"
    agent_role: Mapped[str | None] = mapped_column(String(60), nullable=True)
    tool_name: Mapped[str] = mapped_column(String(80), nullable=False)
    effect: Mapped[str] = mapped_column(String(20), default="allow", nullable=False)  # allow|deny|approval
    conditions: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)


class ApprovalPolicy(OrgOwned, Base):
    __tablename__ = "approval_policies"
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    match: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)  # {tool, agent_role, workflow_id, min_risk}
    risk_level: Mapped[str] = mapped_column(String(20), default="medium", nullable=False)
    approver_role: Mapped[str] = mapped_column(String(40), default="admin", nullable=False)
    escalate_after_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    escalate_to_role: Mapped[str | None] = mapped_column(String(40), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class ApprovalRequest(OrgOwned, Base):
    __tablename__ = "approval_requests"
    execution_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    step_key: Mapped[str | None] = mapped_column(String(60), nullable=True)
    kind: Mapped[str] = mapped_column(String(20), default="step", nullable=False)  # step|tool|budget
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    risk_level: Mapped[str] = mapped_column(String(20), default="medium", nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False, index=True)
    approver_role: Mapped[str] = mapped_column(String(40), default="admin", nullable=False)
    requested_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    decided_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    decided_at: Mapped[datetime | None] = _dt()
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    escalated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    escalate_at: Mapped[datetime | None] = _dt()
    escalate_to_role: Mapped[str | None] = mapped_column(String(40), nullable=True)


class Feedback(OrgOwned, Base):
    __tablename__ = "feedback"
    execution_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    rating: Mapped[int] = mapped_column(Integer, nullable=False)  # 1..5
    comment: Mapped[str] = mapped_column(Text, default="", nullable=False)
    corrected_output: Mapped[str | None] = mapped_column(Text, nullable=True)
    tags: Mapped[list] = mapped_column(JSON, default=list, nullable=False)


class RetentionPolicy(OrgOwned, Base):
    __tablename__ = "retention_policies"
    __table_args__ = (UniqueConstraint("organization_id", "data_type", name="uq_retention_org_type"),)
    data_type: Mapped[str] = mapped_column(String(40), nullable=False)  # executions|llm_calls|spans|logs|audit|documents
    days: Mapped[int] = mapped_column(Integer, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class DeletionRequest(OrgOwned, Base):
    __tablename__ = "deletion_requests"
    subject_type: Mapped[str] = mapped_column(String(30), nullable=False)  # user|execution|document|organization_data
    subject_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    requested_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    executed_at: Mapped[datetime | None] = _dt()
    report: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)


class LineageRecord(OrgOwned, Base):
    __tablename__ = "lineage_records"
    execution_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    step_key: Mapped[str | None] = mapped_column(String(60), nullable=True)
    source_type: Mapped[str] = mapped_column(String(30), nullable=False)
    source_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    target_type: Mapped[str] = mapped_column(String(30), nullable=False)
    target_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    detail: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)


# ----------------------------------------------------------------------------- models & routing & cost
class ModelConfig(OrgOwned, Base):
    __tablename__ = "model_configs"
    __table_args__ = (UniqueConstraint("organization_id", "provider", "model_name", name="uq_model_org_provider_name"),)
    provider: Mapped[str] = mapped_column(String(40), nullable=False)  # mock|openai|groq|anthropic|gemini
    model_name: Mapped[str] = mapped_column(String(120), nullable=False)
    display_name: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    tier: Mapped[str] = mapped_column(String(20), default="medium", nullable=False)  # small|medium|large
    is_evaluator: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    price_in_per_1m: Mapped[float | None] = mapped_column(Float, nullable=True)  # NULL = unpriced (never guessed)
    price_out_per_1m: Mapped[float | None] = mapped_column(Float, nullable=True)
    context_window: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rpm_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    avg_latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    quality_prior: Mapped[float | None] = mapped_column(Float, nullable=True)  # user supplied, 0..1
    capabilities: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    health: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)


class RoutingDecision(OrgOwned, Base):
    __tablename__ = "routing_decisions"
    execution_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    step_key: Mapped[str | None] = mapped_column(String(60), nullable=True)
    task_type: Mapped[str] = mapped_column(String(40), nullable=False)
    complexity: Mapped[str] = mapped_column(String(20), nullable=False)
    chosen_model_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    candidates: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    fallback_chain: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    constraints: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    reason: Mapped[str] = mapped_column(Text, default="", nullable=False)


class Budget(OrgOwned, Base):
    __tablename__ = "budgets"
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    scope: Mapped[str] = mapped_column(String(20), nullable=False)  # org|user|workflow|agent|execution
    scope_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    period: Mapped[str] = mapped_column(String(20), default="month", nullable=False)  # execution|day|month
    limit_usd: Mapped[float] = mapped_column(Float, nullable=False)
    action: Mapped[str] = mapped_column(String(20), default="block", nullable=False)  # block|pause|downgrade|alert
    alert_threshold: Mapped[float] = mapped_column(Float, default=0.8, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class CacheEntry(OrgOwned, Base):
    __tablename__ = "cache_entries"
    __table_args__ = (Index("ix_cache_org_model_hash", "organization_id", "model_key", "key_hash"),)
    model_key: Mapped[str] = mapped_column(String(200), nullable=False)
    role: Mapped[str] = mapped_column(String(60), default="", nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_norm: Mapped[str] = mapped_column(Text, nullable=False)
    response_text: Mapped[str] = mapped_column(Text, nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    hits: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    expires_at: Mapped[datetime | None] = _dt()


# ----------------------------------------------------------------------------- telemetry
class LLMCall(OrgOwned, Base):
    __tablename__ = "llm_calls"
    __table_args__ = (Index("ix_llm_org_time", "organization_id", "created_at"), Index("ix_llm_exec", "execution_id"))
    execution_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    workflow_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    step_key: Mapped[str | None] = mapped_column(String(60), nullable=True)
    agent_role: Mapped[str] = mapped_column(String(60), default="", nullable=False)
    purpose: Mapped[str] = mapped_column(String(20), default="step", nullable=False)  # step|judge|benchmark|experiment|simulation
    provider: Mapped[str] = mapped_column(String(40), nullable=False)
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    model_config_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    estimated_cost: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    actual_cost: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    priced: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="ok", nullable=False)  # ok|error|cached
    cached: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    error_kind: Mapped[str | None] = mapped_column(String(30), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempt: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    prompt_hash: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    prompt_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    response_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    span_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


class ToolCall(OrgOwned, Base):
    __tablename__ = "tool_calls"
    execution_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    step_key: Mapped[str | None] = mapped_column(String(60), nullable=True)
    tool_name: Mapped[str] = mapped_column(String(80), nullable=False)
    args: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    result: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="ok", nullable=False)  # ok|error|denied|approval_required
    side_effect: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    span_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


class Span(OrgOwned, Base):
    __tablename__ = "spans"
    execution_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    trace_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    parent_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)  # workflow|agent|llm|tool|queue
    start_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_time: Mapped[datetime | None] = _dt()
    duration_ms: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="ok", nullable=False)
    attributes: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)


class ExecutionLog(OrgOwned, Base):
    __tablename__ = "execution_logs"
    execution_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    step_key: Mapped[str | None] = mapped_column(String(60), nullable=True)
    level: Mapped[str] = mapped_column(String(10), default="INFO", nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    fields: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    exc_type: Mapped[str | None] = mapped_column(String(120), nullable=True)
    correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)


class ExecutionCheckpoint(OrgOwned, Base):
    __tablename__ = "execution_checkpoints"
    execution_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    step_key: Mapped[str | None] = mapped_column(String(60), nullable=True)
    state: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)


class DeadLetter(OrgOwned, Base):
    __tablename__ = "dead_letters"
    execution_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    step_key: Mapped[str | None] = mapped_column(String(60), nullable=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    error_kind: Mapped[str] = mapped_column(String(30), default="unknown", nullable=False)
    retry_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    resolved: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class Alert(OrgOwned, Base):
    __tablename__ = "alerts"
    kind: Mapped[str] = mapped_column(String(40), nullable=False, index=True)  # budget|cost_anomaly|sla|drift|failure|security
    severity: Mapped[str] = mapped_column(String(20), default="medium", nullable=False)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    detail: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="open", nullable=False)
    resource_type: Mapped[str | None] = mapped_column(String(40), nullable=True)
    resource_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    dedupe_key: Mapped[str | None] = mapped_column(String(160), nullable=True, index=True)


class RemediationRecord(OrgOwned, Base):
    __tablename__ = "remediation_records"
    execution_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    failure_class: Mapped[str] = mapped_column(String(40), nullable=False)
    root_cause: Mapped[str] = mapped_column(Text, default="", nullable=False)
    recommended: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    action_taken: Mapped[str] = mapped_column(String(60), default="none", nullable=False)
    outcome: Mapped[str] = mapped_column(String(30), default="pending", nullable=False)
    new_execution_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    authorized_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    attempt: Mapped[int] = mapped_column(Integer, default=1, nullable=False)


class DriftReport(OrgOwned, Base):
    __tablename__ = "drift_reports"
    scope: Mapped[str] = mapped_column(String(40), default="org", nullable=False)
    scope_ref: Mapped[str | None] = mapped_column(String(80), nullable=True)
    baseline_window: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    current_window: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    findings: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    severity: Mapped[str] = mapped_column(String(20), default="none", nullable=False)


# ----------------------------------------------------------------------------- versioning
class AgentVersion(OrgOwned, Base):
    __tablename__ = "agent_versions"
    __table_args__ = (UniqueConstraint("agent_id", "version", name="uq_agent_version"),)
    agent_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    spec: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    stage: Mapped[str] = mapped_column(String(20), default="draft", nullable=False)  # draft|candidate|canary|production|archived
    canary_percent: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    change_note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)


class PromptVersion(OrgOwned, Base):
    __tablename__ = "prompt_versions"
    __table_args__ = (UniqueConstraint("organization_id", "name", "version", name="uq_prompt_version"),)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    agent_role: Mapped[str] = mapped_column(String(60), default="", nullable=False)
    template: Mapped[str] = mapped_column(Text, nullable=False)
    variables: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    stage: Mapped[str] = mapped_column(String(20), default="draft", nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)


class WorkflowVersion(OrgOwned, Base):
    __tablename__ = "workflow_versions"
    __table_args__ = (UniqueConstraint("workflow_id", "version", name="uq_workflow_version"),)
    workflow_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    snapshot: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    stage: Mapped[str] = mapped_column(String(20), default="draft", nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)


# ----------------------------------------------------------------------------- evaluation
class EvalDataset(OrgOwned, Base):
    __tablename__ = "eval_datasets"
    __table_args__ = (UniqueConstraint("organization_id", "name", name="uq_dataset_org_name"),)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    task_type: Mapped[str] = mapped_column(String(40), default="general", nullable=False)
    is_regression: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    current_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)


class EvalDatasetVersion(OrgOwned, Base):
    __tablename__ = "eval_dataset_versions"
    __table_args__ = (UniqueConstraint("dataset_id", "version", name="uq_dataset_version"),)
    dataset_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)


class EvalTestCase(OrgOwned, Base):
    __tablename__ = "eval_test_cases"
    dataset_version_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    input_text: Mapped[str] = mapped_column(Text, nullable=False)
    reference_answer: Mapped[str | None] = mapped_column(Text, nullable=True)
    contexts: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    expected_tools: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    criteria: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    tags: Mapped[list] = mapped_column(JSON, default=list, nullable=False)


class EvalRun(OrgOwned, Base):
    __tablename__ = "eval_runs"
    dataset_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    dataset_version: Mapped[int] = mapped_column(Integer, nullable=False)
    target_type: Mapped[str] = mapped_column(String(20), nullable=False)  # workflow|agent|prompt
    target_id: Mapped[str] = mapped_column(String(80), nullable=False)
    target_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    evaluator: Mapped[str] = mapped_column(String(20), default="lexical", nullable=False)  # lexical|judge|both
    config: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    summary: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    gate: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    baseline_run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    started_at: Mapped[datetime | None] = _dt()
    finished_at: Mapped[datetime | None] = _dt()


class EvalCaseResult(OrgOwned, Base):
    __tablename__ = "eval_case_results"
    run_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    test_case_id: Mapped[str] = mapped_column(String(36), nullable=False)
    output_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    scores: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    judge: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    passed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cost: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    execution_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    human_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    human_comment: Mapped[str | None] = mapped_column(Text, nullable=True)


class QualityGate(OrgOwned, Base):
    __tablename__ = "quality_gates"
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    target_type: Mapped[str] = mapped_column(String(20), default="*", nullable=False)
    target_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    min_overall: Mapped[float] = mapped_column(Float, default=0.6, nullable=False)
    max_regression: Mapped[float] = mapped_column(Float, default=0.05, nullable=False)
    metric_mins: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    min_cases: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Release(OrgOwned, Base):
    __tablename__ = "releases"
    target_type: Mapped[str] = mapped_column(String(20), nullable=False)
    target_id: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    stage: Mapped[str] = mapped_column(String(20), nullable=False)
    canary_percent: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    eval_run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    gate_result: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    promoted_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    note: Mapped[str] = mapped_column(Text, default="", nullable=False)


class Experiment(OrgOwned, Base):
    __tablename__ = "experiments"
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)  # prompt|model|agent_config|workflow
    dataset_id: Mapped[str] = mapped_column(String(36), nullable=False)
    dataset_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    variants: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    results: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    mode: Mapped[str] = mapped_column(String(10), default="offline", nullable=False)  # offline|online
    winner: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    started_at: Mapped[datetime | None] = _dt()
    finished_at: Mapped[datetime | None] = _dt()


class BenchmarkRun(OrgOwned, Base):
    __tablename__ = "benchmark_runs"
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    config: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    results: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    started_at: Mapped[datetime | None] = _dt()
    finished_at: Mapped[datetime | None] = _dt()


class SimulationRun(OrgOwned, Base):
    __tablename__ = "simulation_runs"
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    config: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    results: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    synthetic: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    started_at: Mapped[datetime | None] = _dt()
    finished_at: Mapped[datetime | None] = _dt()


class ChaosRun(OrgOwned, Base):
    __tablename__ = "chaos_runs"
    scenario: Mapped[str] = mapped_column(String(60), nullable=False)
    environment: Mapped[str] = mapped_column(String(20), default="test", nullable=False)
    config: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    results: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)


# ----------------------------------------------------------------------------- content, scheduling, SLAs
class Document(OrgOwned, Base):
    __tablename__ = "documents"
    filename: Mapped[str] = mapped_column(String(300), nullable=False)
    media_type: Mapped[str] = mapped_column(String(120), default="text/plain", nullable=False)
    kind: Mapped[str] = mapped_column(String(20), default="text", nullable=False)  # text|pdf|table|image|audio|video
    size_bytes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    meta: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    sensitivity: Mapped[str] = mapped_column(String(20), default="internal", nullable=False)
    chunk_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    uploaded_by: Mapped[str | None] = mapped_column(String(36), nullable=True)


class DocumentChunk(OrgOwned, Base):
    __tablename__ = "document_chunks"
    document_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    meta: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    embedding: Mapped[list | None] = mapped_column(JSON, nullable=True)
    embedding_model: Mapped[str | None] = mapped_column(String(80), nullable=True)


class Schedule(OrgOwned, Base):
    __tablename__ = "schedules"
    workflow_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    cron: Mapped[str | None] = mapped_column(String(80), nullable=True)
    interval_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    input_text: Mapped[str] = mapped_column(Text, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    next_run_at: Mapped[datetime | None] = _dt()
    last_run_at: Mapped[datetime | None] = _dt()
    last_execution_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


class SLAPolicy(OrgOwned, Base):
    __tablename__ = "sla_policies"
    workflow_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    target_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    target_percent: Mapped[float] = mapped_column(Float, default=95.0, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class OutboxMessage(OrgOwned, Base):
    """Simulated outbound messages. Nothing is actually sent; this records what would have been sent."""
    __tablename__ = "outbox_messages"
    execution_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    channel: Mapped[str] = mapped_column(String(20), default="email", nullable=False)
    recipient: Mapped[str] = mapped_column(String(320), nullable=False)
    subject: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    body: Mapped[str] = mapped_column(Text, default="", nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="recorded_not_sent", nullable=False)


# ----------------------------------------------------------------------------- marketplace
class AgentTemplate(Base):
    __tablename__ = "agent_templates"
    __table_args__ = (UniqueConstraint("organization_id", "slug", name="uq_template_org_slug"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    organization_id: Mapped[str | None] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True, nullable=True)
    slug: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    category: Mapped[str] = mapped_column(String(60), default="general", nullable=False)
    visibility: Mapped[str] = mapped_column(String(10), default="org", nullable=False)  # private|org|public
    status: Mapped[str] = mapped_column(String(10), default="draft", nullable=False)  # draft|pending|approved|rejected
    current_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    builtin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    imports: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc, nullable=False)


class TemplateVersion(Base):
    __tablename__ = "template_versions"
    __table_args__ = (UniqueConstraint("template_id", "version", name="uq_template_version"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    template_id: Mapped[str] = mapped_column(ForeignKey("agent_templates.id", ondelete="CASCADE"), index=True, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    spec: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    changelog: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc, nullable=False)


# ----------------------------------------------------------------------------- external trace ingestion (LangSmith-style)
class TraceSpan(OrgOwned, Base):
    """One span of a trace sent by an external app through the ingest API (or the SDK). A trace is all spans sharing a trace_id."""
    __tablename__ = "trace_spans"
    __table_args__ = (
        UniqueConstraint("organization_id", "trace_id", "span_id", name="uq_trace_span"),
        Index("ix_trace_spans_org_project_started", "organization_id", "project", "started_at"),
    )
    project: Mapped[str] = mapped_column(String(80), default="default", nullable=False)
    trace_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    span_id: Mapped[str] = mapped_column(String(64), nullable=False)
    parent_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), default="chain", nullable=False)  # chain|llm|tool|retriever
    status: Mapped[str] = mapped_column(String(10), default="ok", nullable=False)  # ok|error
    input_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    output_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    provider: Mapped[str | None] = mapped_column(String(40), nullable=True)
    model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)  # NULL = unpriced (never guessed)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc, nullable=False)
    duration_ms: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    tags: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    meta: Mapped[dict] = mapped_column("metadata_json", JSON, default=dict, nullable=False)


class TraceFeedback(OrgOwned, Base):
    __tablename__ = "trace_feedback"
    trace_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    score: Mapped[int] = mapped_column(Integer, nullable=False)  # 1 = good, -1 = bad
    comment: Mapped[str] = mapped_column(Text, default="", nullable=False)
    user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)