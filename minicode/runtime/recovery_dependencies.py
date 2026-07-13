from __future__ import annotations

import hashlib
import json
import errno
import os
import re
import stat
from pathlib import Path, PurePosixPath

from minicode.runtime.checkpoints import (
    TASK_VERIFIER_KIND,
    TASK_VERIFIER_PREFIX,
    CheckpointSnapshot,
    CheckpointSnapshotV2,
    RunArtifactRefSnapshot,
)
from minicode.runtime.recovery_inputs import TaskVerificationInput
from minicode.runtime.recovery_models import (
    ActiveSkillVerification,
    ArtifactVerification,
    ArtifactVerificationStatus,
    SkillVerificationStatus,
    TaskVerification,
    TaskVerificationStatus,
)
from minicode.runtime.recovery_repository import ReadOnlyRecoverySnapshot
from minicode.security.redaction import Redactor
from minicode.skills.registry import SkillRegistry


_ARTIFACT_ID_PATTERN = re.compile(r"\Aart_[A-Za-z0-9]+\Z")


class ActiveSkillVerifier:
    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace.expanduser().resolve()
        self.registry = SkillRegistry(self.workspace, read_only=True)

    def verify(self, checkpoint: CheckpointSnapshot) -> ActiveSkillVerification:
        expected = checkpoint.active_skill
        if expected is None:
            return ActiveSkillVerification(
                status=SkillVerificationStatus.NOT_APPLICABLE
            )
        base = {
            "name": expected.name,
            "stable_source": expected.stable_source,
            "expected_hash": expected.definition_hash,
            "activation_revision": expected.activation_revision,
        }
        relative = PurePosixPath(expected.stable_source)
        if (
            relative.is_absolute()
            or ".." in relative.parts
            or tuple(relative.parts[:2]) != (".minicode", "skills")
            or len(relative.parts) < 3
        ):
            return ActiveSkillVerification(
                status=SkillVerificationStatus.SOURCE_INVALID,
                **base,
            )
        try:
            actual_hash = _hash_relative_regular_file(
                self.workspace,
                relative.parts,
            )
        except FileNotFoundError:
            return ActiveSkillVerification(
                status=SkillVerificationStatus.MISSING,
                **base,
            )
        except OSError:
            return ActiveSkillVerification(
                status=SkillVerificationStatus.SOURCE_INVALID,
                **base,
            )
        try:
            current = self.registry.get(expected.name)
        except KeyError:
            return ActiveSkillVerification(
                status=SkillVerificationStatus.MISSING,
                actual_hash=actual_hash,
                **base,
            )
        except (OSError, ValueError, json.JSONDecodeError, UnicodeDecodeError):
            return ActiveSkillVerification(
                status=SkillVerificationStatus.SOURCE_INVALID,
                actual_hash=actual_hash,
                **base,
            )
        try:
            source = Path(str(current.source)).relative_to(self.workspace).as_posix()
        except (TypeError, ValueError):
            return ActiveSkillVerification(
                status=SkillVerificationStatus.SOURCE_INVALID,
                actual_hash=actual_hash,
                **base,
            )
        if source != expected.stable_source:
            return ActiveSkillVerification(
                status=SkillVerificationStatus.SOURCE_INVALID,
                actual_hash=actual_hash,
                **base,
            )
        return ActiveSkillVerification(
            status=(
                SkillVerificationStatus.MATCH
                if actual_hash == expected.definition_hash
                else SkillVerificationStatus.DRIFTED
            ),
            actual_hash=actual_hash,
            **base,
        )


class ArtifactVerifier:
    def __init__(self, workspace: Path, redactor: Redactor | None = None) -> None:
        self.workspace = workspace.expanduser().resolve()
        self.redactor = redactor or Redactor()

    def verify(
        self,
        reference: RunArtifactRefSnapshot,
        snapshot: ReadOnlyRecoverySnapshot,
    ) -> ArtifactVerification:
        base = {
            "artifact_id": reference.artifact_id,
            "artifact_type": reference.artifact_type,
            "expected_fingerprint": reference.content_hash,
            "sanitized_summary": str(
                self.redactor.redact_text(reference.sanitized_summary).sanitized
            ),
        }
        if not _ARTIFACT_ID_PATTERN.fullmatch(reference.artifact_id):
            return ArtifactVerification(
                status=ArtifactVerificationStatus.INVALID_PATH,
                **base,
            )
        record = snapshot.get_artifact(reference.artifact_id)
        if record is None:
            return ArtifactVerification(
                status=ArtifactVerificationStatus.MISSING_RECORD,
                **base,
            )
        canonical = (
            self.workspace
            / ".minicode"
            / "artifacts"
            / f"{reference.artifact_id}.txt"
        )
        if str(record.get("path")) != str(canonical):
            return ArtifactVerification(
                status=ArtifactVerificationStatus.INVALID_PATH,
                **base,
            )
        if str(record.get("type")) != reference.artifact_type:
            return ArtifactVerification(
                status=ArtifactVerificationStatus.TYPE_MISMATCH,
                **base,
            )
        metadata = _metadata_object(record.get("metadata"))
        if metadata is None:
            return ArtifactVerification(
                status=ArtifactVerificationStatus.UNREADABLE,
                **base,
            )
        try:
            actual_hash = _hash_relative_regular_file(
                self.workspace,
                (".minicode", "artifacts", f"{reference.artifact_id}.txt"),
            )
        except FileNotFoundError:
            return ArtifactVerification(
                status=ArtifactVerificationStatus.MISSING_FILE,
                **base,
            )
        except OSError as exc:
            status = (
                ArtifactVerificationStatus.INVALID_PATH
                if getattr(exc, "errno", None) in {errno.ELOOP, errno.ENOTDIR}
                else ArtifactVerificationStatus.UNREADABLE
            )
            return ArtifactVerification(status=status, **base)
        stored_hash = metadata.get("stored_content_sha256")
        status = (
            ArtifactVerificationStatus.MATCH
            if actual_hash == reference.content_hash == stored_hash
            else ArtifactVerificationStatus.HASH_MISMATCH
        )
        return ArtifactVerification(
            status=status,
            actual_fingerprint=actual_hash,
            **base,
        )


def verify_task(
    checkpoint: CheckpointSnapshot,
    supplied: TaskVerificationInput | None,
    redactor: Redactor,
) -> TaskVerification:
    if not isinstance(checkpoint, CheckpointSnapshotV2):
        return TaskVerification(status=TaskVerificationStatus.UNSUPPORTED_SCHEMA)
    if not checkpoint.task_recovery_capable:
        return TaskVerification(
            status=TaskVerificationStatus.SENSITIVE_UNVERIFIABLE,
            verifier_kind=checkpoint.task_verifier_kind,
            expected_digest=None,
            actual_digest=None,
        )
    if supplied is None:
        return TaskVerification(
            status=TaskVerificationStatus.UNVERIFIED,
            verifier_kind=checkpoint.task_verifier_kind,
            expected_digest=checkpoint.task_verifier_digest,
        )
    redaction = redactor.redact_text(supplied.text)
    if redaction.redaction_count > 0:
        return TaskVerification(
            status=TaskVerificationStatus.SENSITIVE_UNVERIFIABLE,
            verifier_kind=checkpoint.task_verifier_kind,
            expected_digest=checkpoint.task_verifier_digest,
            actual_digest=None,
            byte_count=len(supplied.raw_bytes),
        )
    actual = hashlib.sha256(
        TASK_VERIFIER_PREFIX + supplied.raw_bytes
    ).hexdigest()
    expected = checkpoint.task_verifier_digest
    return TaskVerification(
        status=(
            TaskVerificationStatus.VERIFIED
            if checkpoint.task_verifier_kind == TASK_VERIFIER_KIND
            and expected is not None
            and actual == expected
            else TaskVerificationStatus.MISMATCH
        ),
        verifier_kind=checkpoint.task_verifier_kind,
        expected_digest=expected,
        actual_digest=actual,
        byte_count=len(supplied.raw_bytes),
    )


def _hash_relative_regular_file(
    workspace: Path,
    parts: tuple[str, ...],
) -> str:
    descriptors: list[int] = []
    try:
        current = os.open(
            workspace,
            os.O_RDONLY
            | getattr(os, "O_DIRECTORY", 0)
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0),
        )
        descriptors.append(current)
        for part in parts[:-1]:
            current = os.open(
                part,
                os.O_RDONLY
                | getattr(os, "O_DIRECTORY", 0)
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_CLOEXEC", 0),
                dir_fd=current,
            )
            descriptors.append(current)
            if not stat.S_ISDIR(os.fstat(current).st_mode):
                raise OSError("recovery directory is not regular")
        descriptor = os.open(
            parts[-1],
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0),
            dir_fd=current,
        )
        descriptors.append(descriptor)
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise OSError("recovery file is not regular")
        digest = hashlib.sha256()
        while True:
            chunk = os.read(descriptor, 64 * 1024)
            if not chunk:
                break
            digest.update(chunk)
        return digest.hexdigest()
    finally:
        for descriptor in reversed(descriptors):
            try:
                os.close(descriptor)
            except OSError:
                pass


def _metadata_object(value: object) -> dict[str, object] | None:
    if isinstance(value, dict):
        return value
    if not isinstance(value, str):
        return None
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None
