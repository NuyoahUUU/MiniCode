from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class MemoryCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    memory_type: str
    title: str
    content: str
    tags: list[str] = Field(default_factory=list)
    source_trace_id: str
    confidence: float = 0.7


class MemoryRecord(MemoryCandidate):
    id: str
    created_at: str
    updated_at: str


class MemorySearchResult(BaseModel):
    memory: MemoryRecord
    score: float
    matched_terms: list[str] = Field(default_factory=list)
