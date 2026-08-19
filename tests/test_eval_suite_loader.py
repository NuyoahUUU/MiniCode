from __future__ import annotations

import json
import shutil
from pathlib import Path

import minicode.eval.contracts as contract_api
import minicode.eval.dataset_loader as loader_api
from minicode.eval.contracts import CAPABILITY_CONTRACT_VERSION, RUNTIME_CONTRACT_VERSION


ROOT = Path(__file__).parents[1]


def test_source_loader_dispatches_existing_dataset_manifest():
    assert hasattr(loader_api, "load_eval_source")
    loaded = loader_api.load_eval_source(
        ROOT / "evals" / "datasets" / "runtime-regression-v1" / "manifest.json"
    )

    assert loaded.manifest.dataset_id == "runtime-regression"


def test_source_loader_preserves_suite_dataset_order_and_identity(tmp_path):
    assert hasattr(contract_api, "EvalSuiteDatasetRef")
    assert hasattr(contract_api, "EvalSuiteManifest")
    assert hasattr(loader_api, "LoadedEvalSuite")
    assert hasattr(loader_api, "compute_suite_digest")
    assert hasattr(loader_api, "load_eval_source")
    dataset_names = (
        "recovery-safety-v1",
        "runtime-regression-v1",
    )
    references = []
    for name in dataset_names:
        source_root = ROOT / "evals" / "datasets" / name
        target_root = tmp_path / "datasets" / name
        shutil.copytree(source_root, target_root)
        source = target_root / "manifest.json"
        raw = json.loads(source.read_text(encoding="utf-8"))
        references.append(
            contract_api.EvalSuiteDatasetRef(
                manifest_path=f"datasets/{name}/manifest.json",
                dataset_id=raw["dataset_id"],
                dataset_version=raw["dataset_version"],
                dataset_digest=raw["dataset_content_sha256"],
            )
        )
    draft = contract_api.EvalSuiteManifest(
        suite_id="core-safety-suite",
        suite_version="1.0.0",
        runtime_contract_version=RUNTIME_CONTRACT_VERSION,
        capability_contract_version=CAPABILITY_CONTRACT_VERSION,
        datasets=tuple(references),
        suite_digest="0" * 64,
    )
    manifest = draft.model_copy(
        update={"suite_digest": loader_api.compute_suite_digest(draft)}
    )
    manifest_path = tmp_path / "suite.json"
    manifest_path.write_text(
        json.dumps(manifest.model_dump(mode="json"), sort_keys=True),
        encoding="utf-8",
    )

    loaded = loader_api.load_eval_source(manifest_path)

    assert isinstance(loaded, loader_api.LoadedEvalSuite)
    assert loaded.manifest.suite_digest == manifest.suite_digest
    assert [item.manifest.dataset_id for item in loaded.datasets] == [
        item.dataset_id for item in references
    ]
