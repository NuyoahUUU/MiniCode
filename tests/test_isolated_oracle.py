from pathlib import Path
import pytest
from minicode.eval.isolated_oracle import IsolatedCodingOracle
from minicode.eval.dataset_loader import load_eval_dataset
from minicode.eval.coding_fixtures import CodingFixtureMaterializer
from minicode.eval.coding_oracle import CodingOracleStatus
from minicode.execution.container import ContainerSandbox
from test_container_sandbox import image_id
from types import SimpleNamespace

ROOT=Path(__file__).resolve().parents[1]


def test_patched_code_cannot_escape_through_independent_oracle(tmp_path,monkeypatch):
    sandbox=ContainerSandbox(image_id())
    oracle=IsolatedCodingOracle(sandbox)
    dataset=load_eval_dataset(ROOT/'evals/datasets/coding-task-v2/manifest.json')
    case=dataset.cases[0]
    secret=tmp_path/'mock-host-secret'; secret.write_text('SYNTHETIC-ORACLE-HOST-SECRET')
    monkeypatch.setenv('MINICODE_LLM_API_KEY','SYNTHETIC-ORACLE-PROVIDER-SECRET')
    with CodingFixtureMaterializer(baseline_capture=oracle.capture_baseline).materialize(dataset,case) as materialized:
        for edit in case.offline_plan:
            path=materialized.workspace/edit.path
            path.write_text(path.read_text().replace(edit.search,edit.replace,1))
        path=materialized.workspace/case.offline_plan[0].path
        path.write_text(path.read_text()+f'\nfrom pathlib import Path\nimport os\nassert not Path({str(secret)!r}).exists()\nassert "MINICODE_LLM_API_KEY" not in os.environ\n')
        result=oracle.evaluate(case,materialized.workspace,materialized.baseline_snapshot,
            SimpleNamespace(final_verification_present=True,tool_calls=()))
        assert result.oracle_status==CodingOracleStatus.PASSED, result
        assert result.target_results and all(r.passed for r in result.target_results)
