"""Public contracts for the session collaboration layer."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

ObjectKind = Literal[
    "task_result",
    "finding",
    "decision",
    "request",
    "warning",
    "plan",
    "tool_result",
    "summary",
]
Audience = Literal["all", "supervisor", "task"]


class ProducerDescriptor(BaseModel):
    task_id: str | None = None
    agent: str | None = None
    responsibility: str = ""


class SchemaDescriptor(BaseModel):
    name: str
    version: str
    hash: str


class SharedObjectDescriptor(BaseModel):
    """Small discovery card. It is never evidence and never replaces the source JSON."""

    model_config = ConfigDict(populate_by_name=True, serialize_by_alias=True)

    object_id: str
    producer: ProducerDescriptor
    schema_info: SchemaDescriptor = Field(alias="schema")
    kind: str
    abstract: str = ""
    topics: list[str] = Field(default_factory=list)
    fields: list[str] = Field(default_factory=list)
    statistics: dict[str, int] = Field(default_factory=dict)
    evidence_types: list[str] = Field(default_factory=list)
    payload_sha256: str
    status: str = "validated"
    created_at: datetime | None = None


class SubmittedObject(BaseModel):
    object_id: str
    descriptor: SharedObjectDescriptor
    event_id: int
    deduplicated: bool = False


class InspectedObject(BaseModel):
    model_config = ConfigDict(populate_by_name=True, serialize_by_alias=True)

    object_id: str
    schema_info: SchemaDescriptor = Field(alias="schema")
    payload_sha256: str
    values: dict[str, Any]
    offset: int = 0
    returned: int = 0
    total: int | None = None


class SessionEvent(BaseModel):
    id: int
    event_type: str
    topic: str
    audience: str
    producer_task_id: str | None = None
    recipient_task_id: str | None = None
    object_id: str | None = None
    envelope: dict[str, Any] = Field(default_factory=dict)
    priority: int = 0
    created_at: datetime
