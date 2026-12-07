"""Image-local invocation of the unchanged authoritative CodingOracleRunner."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace

# Load the shared contract first: it also registers coding case types.
from minicode.eval import contracts
from minicode.eval.coding_contracts import CodingTaskEvalCase
from minicode.eval.coding_oracle import CodingOracleRunner,capture_baseline_snapshot
from minicode.eval.isolated_oracle import encode,snapshot_from_json


def main():
    payload=json.loads(sys.argv[1])
    case=CodingTaskEvalCase.model_validate(payload['case'])
    workspace=Path('/workspace')
    if payload['mode']=='baseline':
        result=capture_baseline_snapshot(case,workspace)
    elif payload['mode']=='evaluate':
        runtime=payload['runtime']
        runtime['tool_calls']=tuple(SimpleNamespace(**r) for r in runtime['tool_calls'])
        result=CodingOracleRunner().evaluate(case,workspace,snapshot_from_json(payload['baseline']),SimpleNamespace(**runtime))
    else:
        raise ValueError('unsupported_oracle_mode')
    print(json.dumps(encode(result),sort_keys=True))


if __name__=='__main__':
    main()
