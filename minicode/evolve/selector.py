from __future__ import annotations

import json
import random
from collections.abc import Sequence
from typing import Literal

from minicode.evolve.models import ArchiveEntry


class ParentSelector:
    """Select parent candidates using Elites + Pareto Frontier + diversity sampling."""

    @staticmethod
    def _objectives(
        entry: ArchiveEntry,
        *,
        cost_metric: Literal["latency_ms", "total_tokens"],
    ) -> tuple[float, float]:
        if cost_metric == "total_tokens":
            try:
                metrics = json.loads(entry.metrics_json) if entry.metrics_json else {}
            except json.JSONDecodeError:
                metrics = {}
            primary = float(metrics.get("pass_rate", entry.train_score))
            cost = float(entry.total_tokens)
            return primary, cost
        return entry.train_score, entry.latency_ms

    @classmethod
    def pareto_frontier(
        cls,
        entries: Sequence[ArchiveEntry],
        *,
        cost_metric: Literal["latency_ms", "total_tokens"] = "latency_ms",
    ) -> list[ArchiveEntry]:
        """Extract non-dominated VALID candidates maximizing quality and minimizing cost."""
        valid = [
            entry
            for entry in entries
            if entry.verdict == "VALID" and entry.train_score > 0.0
        ]
        if not valid:
            return []

        objectives = {
            item.candidate_id: cls._objectives(item, cost_metric=cost_metric)
            for item in valid
        }

        frontier: list[ArchiveEntry] = []
        for candidate in valid:
            c_qual, c_cost = objectives[candidate.candidate_id]
            dominated = False
            for other in valid:
                if other.candidate_id == candidate.candidate_id:
                    continue
                o_qual, o_cost = objectives[other.candidate_id]
                better_or_equal = o_qual >= c_qual and o_cost <= c_cost
                strictly_better = o_qual > c_qual or o_cost < c_cost
                if better_or_equal and strictly_better:
                    dominated = True
                    break
            if not dominated:
                frontier.append(candidate)

        frontier.sort(
            key=lambda item: (
                -objectives[item.candidate_id][0],
                objectives[item.candidate_id][1],
                -item.train_score,
                item.candidate_id,
            )
        )
        return frontier

    def select(
        self,
        entries: Sequence[ArchiveEntry],
        *,
        rng: random.Random,
        elite_ratio: float = 0.5,
        pareto_ratio: float = 0.3,
        elite_top_k: int = 3,
        cost_metric: Literal["latency_ms", "total_tokens"] = "latency_ms",
    ) -> ArchiveEntry:
        if not entries:
            raise ValueError("Cannot select parent from an empty archive.")

        valid = [
            entry
            for entry in entries
            if entry.verdict == "VALID" and entry.train_score > 0.0
        ]
        if not valid:
            # Fall back to baseline / seed or highest-generation entry.
            return max(entries, key=lambda item: (item.train_score, -item.generation))

        elites = sorted(
            valid,
            key=lambda item: (
                -item.train_score,
                self._objectives(item, cost_metric=cost_metric)[1],
                item.candidate_id,
            ),
        )[: max(1, elite_top_k)]
        frontier = self.pareto_frontier(valid, cost_metric=cost_metric)
        frontier_ids = {item.candidate_id for item in frontier}
        diverse_pool = [item for item in valid if item.candidate_id not in frontier_ids]
        if not diverse_pool:
            diverse_pool = valid

        roll = rng.random()
        if roll < elite_ratio:
            return rng.choice(elites)
        if roll < elite_ratio + pareto_ratio and frontier:
            return rng.choice(frontier)
        return rng.choice(diverse_pool)
