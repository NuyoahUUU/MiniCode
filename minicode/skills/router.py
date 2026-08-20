from __future__ import annotations

import re
from dataclasses import dataclass

from minicode.skills.models import (
    SkillDefinition,
    SkillRouteCandidate,
    SkillRouteResult,
)
from minicode.skills.registry import SkillRegistry


TOKEN_RE = re.compile(r"[a-zA-Z0-9_]+")


@dataclass
class SkillRouter:
    registry: SkillRegistry

    def route(
        self,
        task: str,
        skills: list[SkillDefinition] | None = None,
    ) -> SkillRouteResult:
        task = _routing_task(task)
        skills = self.registry.list_metadata() if skills is None else skills
        skills = [skill for skill in skills if not skill.disable_model_invocation]
        recalled = self._recall(task, skills)
        if not recalled:
            recalled = [(skill, 0.0, ["fallback: no coarse match"]) for skill in skills]

        candidates: list[SkillRouteCandidate] = []
        for skill, recall_score, recall_reasons in recalled:
            score, rerank_reasons = self._score(task, skill, recall_score)
            candidates.append(
                SkillRouteCandidate(
                    name=skill.name,
                    score=score,
                    recall_score=recall_score,
                    reasons=recall_reasons + rerank_reasons,
                )
            )

        candidates.sort(key=lambda item: (-item.score, item.name))
        best = candidates[0] if candidates else None
        selected_name = (
            best.name if best is not None and best.score > 0.0 else None
        )
        selected = (
            next(skill for skill in skills if skill.name == selected_name)
            if selected_name
            else None
        )
        return SkillRouteResult(
            selected_skill=selected,
            skill_score=best.score if best is not None else 0.0,
            candidate_skills=candidates,
        )

    def _recall(
        self,
        task: str,
        skills: list[SkillDefinition],
    ) -> list[tuple[SkillDefinition, float, list[str]]]:
        recalled: list[tuple[SkillDefinition, float, list[str]]] = []
        task_text = task.lower()
        task_tokens = _tokens(task)
        for skill in skills:
            score = 0.0
            reasons: list[str] = []
            if skill.name.lower() in task_text:
                score += 4.0
                reasons.append("name")
            tag_hits = [tag for tag in skill.tags if _contains(task_text, tag)]
            if tag_hits:
                score += 2.0 * len(tag_hits)
                reasons.append("tags:" + ",".join(tag_hits[:4]))
            intent_hits = _matching_words(task_tokens, skill.intent)
            if intent_hits:
                score += 1.0 * len(intent_hits)
                reasons.append("intent:" + ",".join(intent_hits[:4]))
            example_hits = [
                example for example in skill.examples if _has_overlap(task_text, task_tokens, example)
            ]
            if example_hits:
                score += 1.5 * len(example_hits)
                reasons.append("examples")
            if score > 0:
                recalled.append((skill, score, reasons))
        return recalled

    def _score(
        self,
        task: str,
        skill: SkillDefinition,
        recall_score: float,
    ) -> tuple[float, list[str]]:
        task_text = task.lower()
        task_tokens = _tokens(task)
        score = recall_score
        reasons: list[str] = []

        if skill.name.lower() in task_text:
            score += 8.0
            reasons.append("rerank:name")

        tag_hits = [tag for tag in skill.tags if _contains(task_text, tag)]
        if tag_hits:
            score += 3.0 * len(tag_hits)
            reasons.append("rerank:tag")

        intent_hits = _matching_words(task_tokens, skill.intent)
        if intent_hits:
            score += 1.5 * len(intent_hits)
            reasons.append("rerank:intent")

        example_overlap = max(
            (_overlap_count(task_tokens, _tokens(example)) for example in skill.examples),
            default=0,
        )
        if example_overlap:
            score += 2.0 * example_overlap
            reasons.append("rerank:example")

        tool_hints = [tool for tool in skill.tools if tool.replace("_", " ") in task_text]
        if tool_hints:
            score += 1.0 * len(tool_hints)
            reasons.append("rerank:tools")

        return score, reasons


def _contains(text: str, term: str) -> bool:
    normalized = term.lower().strip()
    if not normalized:
        return False
    if re.search(r"[\u4e00-\u9fff]", normalized):
        return normalized in text
    return normalized in _tokens(text)


def _routing_task(task: str) -> str:
    prefix = "Original task:"
    if not task.startswith(prefix):
        return task
    return task[len(prefix) :].splitlines()[0].strip()


def _tokens(text: str) -> set[str]:
    return {token.lower() for token in TOKEN_RE.findall(text)}


def _matching_words(task_tokens: set[str], text: str) -> list[str]:
    words = [word for word in _tokens(text) if len(word) >= 4]
    return sorted(task_tokens.intersection(words))


def _overlap_count(left: set[str], right: set[str]) -> int:
    return len(left.intersection(right))


def _has_overlap(task_text: str, task_tokens: set[str], example: str) -> bool:
    example_text = example.lower()
    if example_text == task_text:
        return True
    if re.search(r"[\u4e00-\u9fff]", example_text):
        return any(fragment and fragment in task_text for fragment in re.split(r"\s+", example_text))
    if re.search(rf"\b{re.escape(example_text)}\b", task_text):
        return True
    if re.search(rf"\b{re.escape(task_text)}\b", example_text):
        return True
    return _overlap_count(task_tokens, _tokens(example)) >= 2
