from minicode.agent.models import ToolCall, ToolResult
from minicode.context.artifact_store import ArtifactStore
from minicode.context.compressor import ContextCompressor
from minicode.memory.store import SQLiteStore


def _compressor(tmp_path, *, max_observation_chars=4000):
    store = SQLiteStore(tmp_path)
    store.initialize()
    return ContextCompressor(
        ArtifactStore(tmp_path, store),
        threshold_chars=1,
        max_observation_chars=max_observation_chars,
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

    result = _compress(_compressor(tmp_path, max_observation_chars=512), raw)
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

    result = _compress(_compressor(tmp_path, max_observation_chars=384), raw)
    observed = result.compressed_observation

    assert "Latest correction: use branch=feature/final." in observed
    assert "Required evidence: git status must remain clean." in observed
    assert "Previous correction: use branch=main." not in observed
    assert observed.count("verbose repeated tool log") <= 1
