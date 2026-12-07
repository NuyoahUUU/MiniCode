from __future__ import annotations

from minicode.evolve.models import ArchiveEntry
from minicode.persistence import (
    EvolutionArchivePersistence,
    evolution_archive_persistence,
)


class EvolutionArchive:
    """Repository-scoped evolution archive backed by narrow EvolutionArchivePersistence."""

    def __init__(self, persistence: EvolutionArchivePersistence | object) -> None:
        self.persistence = evolution_archive_persistence(persistence)

    def record(self, entry: ArchiveEntry) -> ArchiveEntry:
        self.persistence.insert_evolution_candidate(entry.model_dump(mode="json"))
        return entry

    def get(self, candidate_id: str) -> ArchiveEntry | None:
        row = self.persistence.get_evolution_candidate(candidate_id)
        return ArchiveEntry.model_validate(row) if row is not None else None

    def list_entries(
        self,
        *,
        run_id: str | None = None,
        limit: int = 500,
    ) -> list[ArchiveEntry]:
        rows = self.persistence.list_evolution_candidates(run_id=run_id, limit=limit)
        return [ArchiveEntry.model_validate(row) for row in rows]

    def best_entry(self, run_id: str) -> ArchiveEntry | None:
        entries = self.list_entries(run_id=run_id)
        valid = [entry for entry in entries if entry.verdict == "VALID"]
        pool = valid or entries
        if not pool:
            return None
        return max(
            pool,
            key=lambda item: (item.train_score, -item.latency_ms, -item.generation),
        )

    def has_seen_code(self, run_id: str, code_sha256: str) -> bool:
        return any(
            entry.code_sha256 == code_sha256
            for entry in self.list_entries(run_id=run_id)
        )
