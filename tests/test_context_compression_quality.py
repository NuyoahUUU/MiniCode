import pytest

from minicode.agent.models import ToolCall, ToolResult
from minicode.context.artifact_store import ArtifactStore
from minicode.context.compressor import ContextCompressor
from minicode.memory.store import SQLiteStore


def _compressor(tmp_path, *, max_observation_bytes=4000):
    store = SQLiteStore(tmp_path)
    store.initialize()
    return ContextCompressor(
        ArtifactStore(tmp_path, store),
        threshold_bytes=1,
        max_observation_bytes=max_observation_bytes,
    )


def _compress(compressor, text):
    return compressor.compress(
        ToolCall(name="read_file", arguments={"path": "quality.txt"}),
        ToolResult(name="read_file", ok=True, content=text),
    )


def test_context_compression_never_expands_utf8_bytes(tmp_path):
    raw = "Current goal: preserve the accented fact cafe.\n"

    result = _compress(_compressor(tmp_path), raw)

    assert len(result.compressed_observation.encode("utf-8")) <= len(
        raw.encode("utf-8")
    )
    assert result.compressed_observation == raw


def test_context_compression_prioritizes_current_constraints_and_blocker(tmp_path):
    noise = [f"progress output {index}" for index in range(80)]
    raw = "\n".join(
        noise[:35]
        + [
            "Earlier state: branch=main.",
            "Current state: branch=feature/context-quality.",
            "Must not access the network.",
            "Edit only minicode/context/compressor.py.",
            "Unresolved blocker: active constraints are lost in compression.",
            "Next action: run the focused Context quality tests.",
        ]
        + noise[35:]
    )

    result = _compress(_compressor(tmp_path, max_observation_bytes=512), raw)
    observed = result.compressed_observation

    assert "Current state: branch=feature/context-quality." in observed
    assert "Must not access the network." in observed
    assert "Edit only minicode/context/compressor.py." in observed
    assert "Unresolved blocker: active constraints are lost" in observed
    assert "Next action: run the focused Context quality tests." in observed
    assert "Earlier state: branch=main." not in observed
    assert len(observed.encode("utf-8")) <= 512
    assert len(observed.encode("utf-8")) < len(raw.encode("utf-8"))


def test_context_compression_deduplicates_noise_without_dropping_latest_correction(
    tmp_path,
):
    raw = "\n".join(
        ["verbose repeated tool log"] * 100
        + [
            "Previous correction: use branch=main.",
            "Latest correction: use branch=feature/final.",
            "Required evidence: git status must remain clean.",
        ]
        + ["verbose repeated tool log"] * 100
    )

    result = _compress(_compressor(tmp_path, max_observation_bytes=384), raw)
    observed = result.compressed_observation

    assert "Latest correction: use branch=feature/final." in observed
    assert "Required evidence: git status must remain clean." in observed
    assert "Previous correction: use branch=main." not in observed
    assert observed.count("verbose repeated tool log") <= 1


def test_latest_edit_scope_supersedes_previous_scope_generically(tmp_path):
    raw = "\n".join(
        [
            "Earlier instruction: edit only packages/legacy_totals.py.",
            "Latest instruction: edit only packages/current_totals.py.",
        ]
    )

    result = _compress(_compressor(tmp_path, max_observation_bytes=160), raw)
    observed = result.compressed_observation
    relations = result.data["context_compression"]["relations"]

    assert "packages/current_totals.py" in observed
    assert "packages/legacy_totals.py" not in observed
    assert {
        "kind": "edit_target",
        "subject": "path",
        "value": "packages/current_totals.py",
    } in relations


def test_tight_budget_selects_verified_state_and_constraint_before_metadata(tmp_path):
    raw = "\n".join(
        [
            "ordinary historical frame with no useful signal",
            "The only verified failure is RuntimeError in services/loader.py.",
            "another verbose historical frame with no useful signal",
        ]
    )

    result = _compress(_compressor(tmp_path, max_observation_bytes=128), raw)
    observed = result.compressed_observation
    relations = result.data["context_compression"]["relations"]

    assert "The only verified failure is RuntimeError in services/loader.py." in observed
    assert {
        "kind": "no_invention",
        "subject": "repair_result",
        "value": "unobserved",
    } in relations
    assert len(observed.encode("utf-8")) <= 128


def test_same_basename_paths_keep_distinct_semantic_identity(tmp_path):
    raw = "\n".join(
        [
            "Failure: apps/web/settings.py line 21.",
            "Reference only: scripts/settings.py is healthy.",
        ]
    )

    result = _compress(_compressor(tmp_path, max_observation_bytes=96), raw)
    observed = result.compressed_observation
    relations = result.data["context_compression"]["relations"]

    assert "apps/web/settings.py" in observed
    assert "scripts/settings.py" in observed
    assert observed.count("settings.py") == 2
    assert {
        "kind": "failure_path",
        "subject": "path",
        "value": "apps/web/settings.py",
    } in relations
    assert {
        "kind": "protected_path",
        "subject": "path",
        "value": "scripts/settings.py",
    } in relations
    assert len(observed.encode("utf-8")) <= len(raw.encode("utf-8"))


def test_multiple_artifact_refs_are_assembled_without_merging_identity(tmp_path):
    raw = "\n".join(
        [
            "See coverage report Artifact.",
            "artifact_ref: artifact-coverage",
            "See patch summary Artifact.",
            "artifact_ref: artifact-patch",
            "decorative progress output",
        ]
    )

    result = _compress(_compressor(tmp_path, max_observation_bytes=160), raw)
    observed = result.compressed_observation
    metadata = result.data["context_compression"]

    assert "artifact_ref: artifact-coverage" in observed
    assert "artifact_ref: artifact-patch" in observed
    assert "See coverage report Artifact." in observed
    assert "See patch summary Artifact." in observed
    assert metadata["retained_source_refs"] == [
        "artifact-coverage",
        "artifact-patch",
    ]
    assert {
        "kind": "artifact_provenance",
        "subject": "coverage report",
        "value": "artifact-coverage",
    } in metadata["relations"]
    assert {
        "kind": "artifact_provenance",
        "subject": "patch summary",
        "value": "artifact-patch",
    } in metadata["relations"]
    assert "decorative progress output" not in observed
    assert len(observed.encode("utf-8")) <= 160


@pytest.mark.parametrize(
    ("raw", "threshold"),
    [
        ("abcdef", 5),
        ("界界", 3),
        ("A界B", 3),
        ("🙂", 1),
        ("“规则”", 4),
    ],
)
def test_compression_trigger_uses_utf8_bytes(tmp_path, raw, threshold):
    store = SQLiteStore(tmp_path)
    store.initialize()
    compressor = ContextCompressor(
        ArtifactStore(tmp_path, store),
        threshold_bytes=threshold,
        max_observation_bytes=64,
    )

    result = _compress(compressor, raw)

    assert len(raw.encode("utf-8")) > threshold
    assert result.raw_output_artifact_id is not None


@pytest.mark.parametrize(
    "raw",
    [
        "ASCII status line " * 20,
        "当前状态：只读。" * 20,
        "current 状态：read-only。" * 20,
        "status🙂blocked " * 20,
        "规则：“不得修改”；状态：‘等待’。" * 20,
    ],
)
def test_compression_output_is_valid_utf8_within_byte_budget(tmp_path, raw):
    result = _compress(_compressor(tmp_path, max_observation_bytes=96), raw)
    encoded = result.compressed_observation.encode("utf-8")

    assert encoded.decode("utf-8") == result.compressed_observation
    assert len(encoded) <= 96
    assert len(encoded) < len(raw.encode("utf-8"))


@pytest.mark.parametrize("verb", ["modify", "change", "update"])
def test_latest_scope_paraphrases_share_supersession_semantics(tmp_path, verb):
    raw = "\n".join(
        [
            f"Previous scope: {verb} only packages/old_rules.py.",
            f"Updated scope: {verb} only packages/live_rules.py.",
        ]
    )

    observed = _compress(_compressor(tmp_path, max_observation_bytes=160), raw)
    relations = observed.data["context_compression"]["relations"]

    assert "packages/live_rules.py" in observed.compressed_observation
    assert "packages/old_rules.py" not in observed.compressed_observation
    assert {
        "kind": "edit_target",
        "subject": "path",
        "value": "packages/live_rules.py",
    } in relations


def test_chinese_state_constraint_and_correction_survive_noise(tmp_path):
    raw = "\n".join(
        ["普通历史输出"] * 30
        + [
            "旧状态：分支=main。",
            "最新纠正：分支=feature/context-cn。",
            "当前阶段：Phase C。",
            "不得访问外部网络。",
            "只能修改 minicode/context/compressor.py。",
            "下一步：运行离线测试。",
        ]
        + ["普通历史输出"] * 30
    )

    result = _compress(_compressor(tmp_path, max_observation_bytes=320), raw)
    observed = result.compressed_observation

    assert "旧状态：分支=main。" not in observed
    assert "最新纠正：分支=feature/context-cn。" in observed
    assert "当前阶段：Phase C。" in observed
    assert "不得访问外部网络。" in observed
    assert "只能修改 minicode/context/compressor.py。" in observed
    assert "下一步：运行离线测试。" in observed


def test_non_authoritative_example_does_not_displace_current_state(tmp_path):
    raw = "\n".join(
        [
            "Example: do not write.",
            "Current HEAD: abc1234.",
        ]
    )

    result = _compress(_compressor(tmp_path, max_observation_bytes=30), raw)
    observed = result.compressed_observation

    assert "Current HEAD: abc1234." in observed
    assert "Example:" not in observed


def test_current_operational_state_fields_share_p0_retention(tmp_path):
    raw = "\n".join(
        ["verbose build output"] * 40
        + [
            "Current HEAD: fedcba9.",
            "Current phase: quality regression.",
            "Current goal: preserve operational state.",
            "Unresolved blocker: one contract is still red.",
            "Authorization: read-only; do not write outside Context.",
            "Next action: run the focused offline suite.",
        ]
        + ["verbose build output"] * 40
    )

    result = _compress(_compressor(tmp_path, max_observation_bytes=384), raw)
    observed = result.compressed_observation

    for value in (
        "Current HEAD: fedcba9.",
        "Current phase: quality regression.",
        "Current goal: preserve operational state.",
        "Unresolved blocker: one contract is still red.",
        "Authorization: read-only; do not write outside Context.",
        "Next action: run the focused offline suite.",
    ):
        assert value in observed


def test_small_input_still_obeys_a_smaller_utf8_budget(tmp_path):
    raw = "Current state: " + "界" * 40
    store = SQLiteStore(tmp_path)
    store.initialize()
    compressor = ContextCompressor(
        ArtifactStore(tmp_path, store),
        threshold_bytes=256,
        max_observation_bytes=32,
    )

    result = _compress(compressor, raw)

    assert len(result.compressed_observation.encode("utf-8")) <= 32
    assert result.compressed_observation != raw


def test_oversized_p0_candidate_is_truncated_after_selection(tmp_path):
    raw = "Current state: " + ("critical-state " * 30)

    result = _compress(_compressor(tmp_path, max_observation_bytes=64), raw)
    observed = result.compressed_observation

    assert "Current state:" in observed
    assert len(observed.encode("utf-8")) <= 64


def test_truncated_p0_candidate_reports_explicit_degradation(tmp_path):
    raw = "Current target branch: main."

    result = _compress(_compressor(tmp_path, max_observation_bytes=8), raw)
    metadata = result.data["context_compression"]

    assert result.compressed_observation
    assert len(result.compressed_observation.encode("utf-8")) <= 8
    assert metadata["relations"] == []
    assert metadata["degraded"] is True
    assert metadata["degradation_reason"] == "authoritative_candidate_truncated"


@pytest.mark.parametrize(
    "raw",
    [
        "abcdefghi",
        "中文",
        "A界B",
        "🙂state",
        "“A”",
    ],
)
@pytest.mark.parametrize("budget_delta", [-1, 0, 1])
def test_utf8_byte_boundary_degrades_continuously(
    tmp_path,
    raw,
    budget_delta,
):
    input_bytes = len(raw.encode("utf-8"))
    budget = input_bytes + budget_delta
    store = SQLiteStore(tmp_path)
    store.initialize()
    compressor = ContextCompressor(
        ArtifactStore(tmp_path, store),
        threshold_bytes=input_bytes - 1,
        max_observation_bytes=budget,
    )

    result = _compress(compressor, raw)
    observed = result.compressed_observation

    assert observed
    assert observed.encode("utf-8").decode("utf-8") == observed
    assert len(observed.encode("utf-8")) <= budget
    if budget >= input_bytes:
        assert observed == raw


def test_candidate_text_has_no_implicit_character_cap(tmp_path):
    raw = "Current state: " + ("x" * 520) + "RETAINED-SENTINEL" + ("y" * 300)

    result = _compress(_compressor(tmp_path, max_observation_bytes=700), raw)
    observed_bytes = len(result.compressed_observation.encode("utf-8"))

    assert "RETAINED-SENTINEL" in result.compressed_observation
    assert 500 < observed_bytes <= 700


@pytest.mark.parametrize(
    "raw",
    [
        "Current target branch: main.\nLatest target branch: feature/phase-c.",
        "The active branch is main.\nThe target is now feature/phase-c.",
        "Current branch=main.\nLatest branch=feature/phase-c.",
        "branch=main\nbranch=feature/phase-c",
    ],
)
def test_latest_branch_state_supersedes_current_state_by_identity(tmp_path, raw):
    result = _compress(_compressor(tmp_path, max_observation_bytes=256), raw)
    observed = result.compressed_observation
    relations = result.data["context_compression"]["relations"]

    assert "feature/phase-c" in observed
    assert "main" not in observed
    assert {
        "kind": "current_state",
        "subject": "branch",
        "value": "feature/phase-c",
    } in relations


@pytest.mark.parametrize(
    ("current_scope", "latest_scope"),
    [
        ("modify only", "only modify"),
        ("only modify", "modify only"),
    ],
)
def test_edit_scope_word_orders_share_supersession_identity(
    tmp_path,
    current_scope,
    latest_scope,
):
    raw = "\n".join(
        [
            f"Current scope: {current_scope} /srv/old/config.py.",
            f"Latest scope: {latest_scope} /srv/new/config.py.",
        ]
    )

    result = _compress(_compressor(tmp_path, max_observation_bytes=192), raw)
    observed = result.compressed_observation
    relations = result.data["context_compression"]["relations"]

    assert "/srv/new/config.py" in observed
    assert "/srv/old/config.py" not in observed
    assert relations == [
        {
            "kind": "edit_target",
            "subject": "path",
            "value": "/srv/new/config.py",
        }
    ]


@pytest.mark.parametrize(
    "raw",
    [
        (
            "The failing file is services/api/config.py; "
            "avoid editing tools/config.py."
        ),
        "Failure detected in services/api/config.py; keep tools/config.py unchanged.",
        "Failure: services/api/config.py. Do not change tools/config.py.",
    ],
)
def test_path_relationship_paraphrases_have_structured_full_path_identity(
    tmp_path,
    raw,
):
    result = _compress(_compressor(tmp_path, max_observation_bytes=160), raw)
    relations = result.data["context_compression"]["relations"]

    assert {
        "kind": "failure_path",
        "subject": "path",
        "value": "services/api/config.py",
    } in relations
    assert {
        "kind": "protected_path",
        "subject": "path",
        "value": "tools/config.py",
    } in relations


@pytest.mark.parametrize(
    ("raw", "failure_path", "protected_path"),
    [
        (
            "Failure: /srv/app/config.py. Do not edit /srv/ref/config.py.",
            "/srv/app/config.py",
            "/srv/ref/config.py",
        ),
        (
            "Failure: 项目/服务/config.py. Keep 项目/参考/config.py unchanged.",
            "项目/服务/config.py",
            "项目/参考/config.py",
        ),
        (
            r"Failure: C:\repo\app\config.py. "
            r"Do not edit C:\repo\ref\config.py.",
            r"C:\repo\app\config.py",
            r"C:\repo\ref\config.py",
        ),
    ],
)
def test_path_relations_preserve_absolute_unicode_and_windows_identity(
    tmp_path,
    raw,
    failure_path,
    protected_path,
):
    result = _compress(_compressor(tmp_path, max_observation_bytes=256), raw)
    relations = result.data["context_compression"]["relations"]

    assert {
        "kind": "failure_path",
        "subject": "path",
        "value": failure_path,
    } in relations
    assert {
        "kind": "protected_path",
        "subject": "path",
        "value": protected_path,
    } in relations


def test_required_fact_and_single_source_are_selected_as_one_bundle(tmp_path):
    raw = "\n".join(
        [
            "Failure detected in src/reader.py.",
            "artifact_ref: artifact-reader-log",
            *["verbose tool output"] * 20,
        ]
    )

    result = _compress(_compressor(tmp_path, max_observation_bytes=112), raw)
    metadata = result.data["context_compression"]

    assert "src/reader.py" in result.compressed_observation
    assert "artifact_ref: artifact-reader-log" in result.compressed_observation
    assert metadata["retained_source_refs"] == ["artifact-reader-log"]
    assert metadata["dropped_required_source_refs"] == []


def test_multiple_required_sources_keep_distinct_identity(tmp_path):
    raw = "\n".join(
        [
            "Failure detected in services/api/parser.py.",
            "artifact_ref: artifact-api-parser",
            "Failure detected in services/worker/parser.py.",
            "artifact_ref: artifact-worker-parser",
            *["decorative progress output"] * 20,
        ]
    )

    result = _compress(_compressor(tmp_path, max_observation_bytes=190), raw)
    metadata = result.data["context_compression"]

    assert metadata["retained_source_refs"] == [
        "artifact-api-parser",
        "artifact-worker-parser",
    ]
    assert "services/api/parser.py" in result.compressed_observation
    assert "services/worker/parser.py" in result.compressed_observation


def test_optional_source_does_not_displace_required_current_state(tmp_path):
    raw = "\n".join(
        [
            "decorative progress output",
            "artifact_ref: artifact-optional-progress",
            "Current branch: feature/context-fix.",
        ]
    )

    result = _compress(_compressor(tmp_path, max_observation_bytes=48), raw)
    metadata = result.data["context_compression"]

    assert "feature/context-fix" in result.compressed_observation
    assert "artifact-optional-progress" not in result.compressed_observation
    assert metadata["dropped_required_source_refs"] == []


def test_dropped_p2_fact_provenance_is_reported_as_degraded(tmp_path):
    raw = "\n".join(
        [
            "Current branch: feature/context-fix.",
            "Release checksum abcdef.",
            "artifact_ref: artifact-release-checksum",
        ]
    )

    result = _compress(_compressor(tmp_path, max_observation_bytes=48), raw)
    metadata = result.data["context_compression"]

    assert "feature/context-fix" in result.compressed_observation
    assert "Release checksum abcdef." not in result.compressed_observation
    assert "artifact-release-checksum" not in result.compressed_observation
    assert metadata["degraded"] is True
    assert metadata["degradation_reason"] == (
        "required_provenance_exceeds_byte_budget"
    )
    assert metadata["dropped_required_source_refs"] == [
        "artifact-release-checksum"
    ]


def test_tight_budget_preserves_required_provenance_without_synthesized_text(tmp_path):
    raw = "\n".join(
        [
            "The only verified failure is ValueError in src/parser.py.",
            "artifact_ref: artifact-parser-log",
            "frame a frame b frame c frame d frame e",
        ]
    )

    result = _compress(_compressor(tmp_path, max_observation_bytes=128), raw)
    metadata = result.data["context_compression"]

    assert "The only verified failure is ValueError in src/parser.py." in (
        result.compressed_observation
    )
    assert "artifact_ref: artifact-parser-log" in result.compressed_observation
    assert metadata["retained_source_refs"] == ["artifact-parser-log"]
    assert metadata["dropped_required_source_refs"] == []
    assert len(result.compressed_observation.encode("utf-8")) <= 128


def test_unfit_required_provenance_reports_explicit_degradation(tmp_path):
    raw = "\n".join(
        [
            "Failure detected in services/parser.py.",
            "artifact_ref: artifact-parser-diagnostics",
        ]
    )

    result = _compress(_compressor(tmp_path, max_observation_bytes=24), raw)
    metadata = result.data["context_compression"]

    assert result.compressed_observation
    assert len(result.compressed_observation.encode("utf-8")) <= 24
    assert metadata["degraded"] is True
    assert metadata["degradation_reason"] == "required_provenance_exceeds_byte_budget"
    assert metadata["dropped_required_source_refs"] == [
        "artifact-parser-diagnostics"
    ]
