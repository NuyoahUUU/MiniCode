from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class SkillDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str
    intent: str
    tags: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    permission: str
    boundary: str
    examples: list[str] = Field(default_factory=list)
    instructions: str = ""
    scripts: list[str] = Field(default_factory=list)
    references: list[str] = Field(default_factory=list)
    assets: list[str] = Field(default_factory=list)
    resource_base: str | None = None
    source: str | None = None
    content_hash: str | None = None
    disable_model_invocation: bool = False
    user_invocable: bool = True

    def searchable_text(self) -> str:
        parts = [
            self.name,
            self.description,
            self.intent,
            self.permission,
            self.boundary,
            " ".join(self.tags),
            " ".join(self.tools),
            " ".join(self.examples),
        ]
        return " ".join(parts).lower()

    def catalog_entry(self) -> "SkillCatalogEntry":
        return SkillCatalogEntry(
            name=self.name,
            scenario=self.intent,
            permission=self.permission,
        )


class SkillCatalogEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    scenario: str
    permission: str


class SkillRouteCandidate(BaseModel):
    name: str
    score: float
    recall_score: float
    reasons: list[str] = Field(default_factory=list)


class SkillRouteResult(BaseModel):
    selected_skill: SkillDefinition | None
    skill_score: float = 0.0
    candidate_skills: list[SkillRouteCandidate] = Field(default_factory=list)
    route_source: str = "lexical"
    fallback_reason: str | None = None
    skill_catalog: list[dict[str, str]] = Field(default_factory=list)
    router_model_call_id: str | None = None
