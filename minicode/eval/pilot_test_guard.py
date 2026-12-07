"""Pytest-only enforcement for the restricted, provider-free admission suite."""
import sys
from pathlib import Path


def pytest_configure(config):
    from minicode.eval import dataset_loader
    from minicode.eval.coding_benchmark_v2 import TASK_RECORDS, Split
    from minicode.eval.coding_fixtures import CodingFixtureMaterializer
    from minicode.eval.runner import CodingEvalRunner
    from minicode.llm.claude import ClaudeAdapter
    from minicode.llm.kimi import KimiAdapter

    def forbidden(*args, **kwargs):
        raise AssertionError('pilot_preflight_full_dataset_or_paid_transport_forbidden')
    dataset_loader.load_eval_dataset = forbidden
    ClaudeAdapter._post_json = staticmethod(forbidden)
    KimiAdapter._post_json = staticmethod(forbidden)
    records = {r.case_id: r.split for r in TASK_RECORDS}
    materialize = CodingFixtureMaterializer.materialize
    run_case = CodingEvalRunner.run_case

    def check(case):
        if case.case_id in records and records[case.case_id] is not Split.VALIDATION:
            raise AssertionError('pilot_preflight_task_not_authorized')

    def scoped_materialize(self, dataset, case):
        check(case)
        return materialize(self, dataset, case)

    def scoped_run(self, dataset, case):
        check(case)
        return run_case(self, dataset, case)

    CodingFixtureMaterializer.materialize = scoped_materialize
    CodingEvalRunner.run_case = scoped_run

    def audit(event, args):
        if event == 'open' and isinstance(args[0], (str, bytes)):
            path = Path(args[0].decode() if isinstance(args[0], bytes) else args[0])
            if path.name == 'cases.jsonl' or any(p in records and records[p] is not Split.VALIDATION
                    for p in path.parts):
                raise AssertionError('pilot_preflight_hidden_input_read_forbidden')
        if event == 'socket.connect':
            raise AssertionError('pilot_preflight_network_forbidden')
    sys.addaudithook(audit)
