from dataclasses import replace
from pathlib import Path
import pytest

from minicode.eval.coding_pilot import (
    PilotConfig, prepare_pilot, aggregate_paired_trials, frozen_candidate_snapshot,
    audit_representativeness, validate_resume,
)
from minicode.eval.coding_experiment_protocol import admitted_candidates, admit_candidates

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / 'evals/datasets/coding-task-v2/manifest.json'


def test_default_pilot_has_only_six_validation_tasks_and_no_authorization():
    config = PilotConfig()
    report = prepare_pilot(config, MANIFEST)
    assert not config.authorized
    assert len(report['validation_task_ids']) == 6
    assert len(report['schedule']) == 6 * 2 * config.repetitions
    assert report['live_task_success_rate'] == 'NOT_RUN'
    assert report['readiness'] == 'NOT_READY'
    assert 'HOST_READ_ISOLATION_UNAVAILABLE' in report['blockers']
    assert 'HARD_TOTAL_TOKEN_LIMIT_UNAVAILABLE' in report['blockers']
    assert report['paired_controls']['all_equal']
    assert report['candidate_snapshot']['held_out_source_count'] == 0


def test_snapshot_binds_content_not_just_ids():
    candidates = admitted_candidates(admit_candidates())
    before = frozen_candidate_snapshot(candidates)
    after = frozen_candidate_snapshot((replace(candidates[0], content='changed'), *candidates[1:]))
    assert before['snapshot_id'] != after['snapshot_id']


def test_pair_aggregation_keeps_budget_failures_in_success_denominator():
    trials = [dict(task_id='t', repetition=0, arm='OFF', oracle_verdict='TIMEOUT',
                   budget_exhausted=True, terminal_reason='max_steps_exhausted',
                   evidence_trust_status='TRUSTED', model_call_count=2, token_usage=None),
              dict(task_id='t', repetition=0, arm='ON', oracle_verdict='SUCCESS',
                   budget_exhausted=False, terminal_reason='completed',
                   evidence_trust_status='TRUSTED', model_call_count=1, token_usage=None)]
    summary = aggregate_paired_trials(trials)
    assert summary['arms']['OFF']['task_success_rate'] == [0, 1]
    assert summary['arms']['OFF']['budget_exhaustion_rate'] == [1, 1]
    assert summary['complete_pairs'] == 1
    assert summary['paired_success_difference'] == 1.0
    assert summary['statistical_significance_claimed'] is False


def test_duplicate_trial_keys_cannot_inflate_results():
    trial = dict(task_id='t', repetition=0, arm='OFF', oracle_verdict='SUCCESS')
    with pytest.raises(ValueError, match='duplicate_trial'):
        aggregate_paired_trials([trial, trial])


def test_resume_requires_same_fingerprint_and_no_incomplete_trial():
    with pytest.raises(ValueError, match='incomplete_trial_requires_manual_reconciliation'):
        validate_resume({'config_hash':'x','incomplete_trials':['t']}, 'x')
    with pytest.raises(ValueError, match='config_changed'):
        validate_resume({'config_hash':'x','incomplete_trials':[]}, 'y')
    validate_resume({'config_hash':'x','incomplete_trials':[]}, 'x')


def test_router_bias_is_quantified_for_each_frozen_task():
    audit = audit_representativeness(MANIFEST)
    assert len(audit) == 20
    assert all(row['route'] == 'fix_pytest' for row in audit)
    assert sum(row['category'] == 'FEATURE' for row in audit) == 4
    assert sum(row['artificial_defect_for_refactor'] for row in audit) == 3
    assert all(row['live_capability_success'] == 'NOT_RUN' for row in audit)


def test_cli_preparation_writes_not_ready_without_provider(tmp_path):
    import json
    from typer.testing import CliRunner
    from minicode.cli import app
    result = CliRunner().invoke(app, ['eval','coding-pilot-prepare',str(MANIFEST),
        '--config',str(ROOT / 'evals/pilots/validation-v1.json'),
        '--workspace',str(tmp_path),'--output','pilot.json'])
    assert result.exit_code == 0, result.output
    report = json.loads((tmp_path/'pilot.json').read_text())
    assert report['readiness'] == 'NOT_READY'
    assert report['authorized'] is False
