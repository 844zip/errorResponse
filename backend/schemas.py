"""LLM 구조화 출력 스키마."""
from typing import Literal

from pydantic import BaseModel, Field

Expert = Literal["app", "db", "infra"]
Category = Literal["db_lock", "db_connection_exhaustion", "memory_leak", "cpu_saturation", "authentication_failure",
                   "message_backlog", "dependency_unreachable", "disk_full", "deployment_regression",
                   "code_exception", "unknown"]
ActionType = Literal["stop_blocking_job", "disable_cache_and_restart", "fix_endpoint_config", "rollback_config",
                     "rollback_release", "update_credentials", "restart_service", "scale_resources", "manual"]


class Triage(BaseModel):
    incident_type: str = Field(description="오류 유형 (증상 기준)")
    onset: str = Field(description="오류 발생 시점 (ISO 8601 UTC)")
    affected_services: list[str]
    scope: str = Field(description="영향 범위")
    severity: Literal["P1", "P2", "P3", "P4"]
    experts: list[Expert] = Field(description="조사할 전문가")
    reason: str


class Finding(BaseModel):
    """조사를 끝내고 결과를 제출한다."""
    summary: str
    evidence_ids: list[str] = Field(default_factory=list, description="Tool 결과에 실제로 나온 id 만")
    counter_evidence_ids: list[str] = Field(default_factory=list, description="원인과 무관하거나 반대되는 근거 id")
    missing_data: list[str] = Field(default_factory=list)


class TimelineItem(BaseModel):
    time: str
    description: str
    evidence_id: str


class RootCause(BaseModel):
    category: Category
    root_service: str
    statement: str
    confidence: float = Field(ge=0, le=1)
    evidence_ids: list[str]
    counter_evidence_ids: list[str] = Field(default_factory=list)
    rejected_hypotheses: list[str] = Field(default_factory=list, description="기각한 후보와 이유")
    impact: str
    timeline: list[TimelineItem] = Field(default_factory=list)


class Evaluation(BaseModel):
    sufficient: bool
    missing: str = ""
    next_experts: list[Expert] = Field(default_factory=list)


class Proposal(BaseModel):
    action_type: ActionType
    target_service: str
    method: str
    expected_impact: str
    risk: Literal["low", "medium", "high"]
    prechecks: list[str]
    rationale: str
    prevention: list[str] = Field(description="재발 방지 대책")
