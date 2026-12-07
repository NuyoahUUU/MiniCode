"""Provider-free admission regressions. Never run the held-out partition."""
from pathlib import Path

import pytest

from minicode.eval.coding_pilot import PilotConfig, prepare_pilot
from minicode.eval.live_readiness import REQUIRED, readiness_report

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / 'evals/datasets/coding-task-v2/manifest.json'


@pytest.mark.parametrize('updates', [
    {'model': ''}, {'model': '   '}, {'model': 'UNKNOWN'}, {'model': 'TODO'},
    {'base_url': ''}, {'base_url': 'http://example.com'},
    {'base_url': 'https:///v1'}, {'base_url': 'https://example.com?token=synthetic'},
    {'base_url': 'https://user:synthetic@example.com'},
    {'base_url': 'https://example.com/#fragment'}, {'base_url': 'https://example.com'},
    {'base_url': 'https://provider.invalid/v1'},
    {'base_url': 'https://cc-vibe.com/unsupported'},
    {'provider': 'kimi_code', 'base_url': 'https://cc-vibe.com'},
])
def test_provider_parameters_never_pass_missing_or_placeholder(updates):
    config = PilotConfig(model='alias', base_url='https://cc-vibe.com')
    config = config.model_copy(update=updates)
    assert readiness_report(config, {})['checks']['PROVIDER_PARAMETERS_CONFIGURED']['status'] != 'PASS'


def test_unmapped_model_alias_is_not_verified():
    report = readiness_report(PilotConfig(model='claude-opus-5', base_url='https://cc-vibe.com'), {})
    assert report['checks']['PROVIDER_PARAMETERS_CONFIGURED']['status'] == 'NOT_VERIFIED'


def test_unknown_evidence_does_not_become_pass():
    report = readiness_report(PilotConfig(), {key: {'status': 'UNKNOWN'} for key in REQUIRED})
    assert report['LIVE_PILOT_READY'] == 'NOT_READY'
    assert all(c['status'] != 'PASS' for c in report['checks'].values())


def test_prepare_does_not_use_full_dataset_loader(monkeypatch):
    from minicode.eval import coding_pilot
    def forbidden(*args, **kwargs):
        pytest.fail('Pilot must not load cases.jsonl containing held-out answers')
    monkeypatch.setattr(coding_pilot, 'load_eval_dataset', forbidden)
    report = prepare_pilot(PilotConfig(), MANIFEST)
    assert len(report['validation_task_ids']) == 6
    assert report['paired_controls']['all_equal']


def test_input_bound_flag_alone_does_not_verify_remote_output_or_usage():
    config = PilotConfig(model='alias', base_url='https://cc-vibe.com',
        request_input_tokens_upper_bound=100, request_bound_verified=True,
        request_bound_source='synthetic-input-only')
    evidence = {key: {'status': 'PASS', 'evidence': 'synthetic'} for key in REQUIRED}
    report = readiness_report(config, evidence)
    assert report['checks']['TOKEN_BUDGET_ENFORCED']['status'] != 'PASS'


def test_incomplete_price_snapshot_cannot_pass_even_with_input_output_prices():
    config = PilotConfig(model='alias', base_url='https://cc-vibe.com', price_snapshot=dict(
        provider='claude', model='alias', version='synthetic', currency='USD',
        effective_date='2026-10-15', source='synthetic', input_per_million='1', output_per_million='2'))
    report = readiness_report(config, {})
    assert report['checks']['COST_LIMIT_CONFIGURED']['status'] != 'PASS'


def test_preflight_never_launches_make_ci_even_with_legacy_flag(tmp_path, monkeypatch):
    import subprocess
    from minicode.eval.live_readiness import collect_readiness_evidence
    commands = []
    def run(argv, **kwargs):
        commands.append(argv)
        if argv[:2] == ['make', 'ci']:
            pytest.fail('Pilot preflight must never execute full CI')
        junit = next(a.split('=', 1)[1] for a in argv if a.startswith('--junitxml='))
        Path(junit).write_text('<testsuites><testsuite tests="1" skipped="0"/></testsuites>')
        return subprocess.CompletedProcess(argv, 0)
    monkeypatch.setattr(subprocess, 'run', run)
    report = collect_readiness_evidence(PilotConfig(), include_ci=True, output_directory=tmp_path)
    assert commands
    assert report['checks']['CI_REGRESSION_PASSED']['status'] == 'NOT_RUN'
    assert report['checks']['PILOT_REGRESSION_PASSED']['status'] == 'PASS'


def test_pilot_view_reads_only_validation_files_and_no_answers(monkeypatch):
    from minicode.eval import pilot_inputs
    reads = []
    read = pilot_inputs._read_relative_file
    def tracked(fd, path, **kw):
        reads.append(path)
        assert path != 'cases.jsonl'
        return read(fd, path, **kw)
    monkeypatch.setattr(pilot_inputs, '_read_relative_file', tracked)
    dataset = pilot_inputs.load_pilot_dataset(MANIFEST)
    assert len(dataset.cases) == 6
    assert all(not c.offline_plan for c in dataset.cases)
    assert all(p == 'manifest.json' or any(p.startswith('fixtures/' + c.fixture_ref + '/')
        for c in dataset.cases) for p in reads)
    assert b'offline_plan' not in dataset.cases_bytes


def test_authorized_pilot_uses_scoped_preflight_before_any_provider(tmp_path, monkeypatch):
    from minicode.eval import pilot_execution
    calls = []
    def readiness(*args, **kw):
        assert not kw.get('include_ci', False)
        calls.append('preflight')
        return {'LIVE_PILOT_READY': 'NOT_READY'}
    monkeypatch.setattr(pilot_execution, 'collect_readiness_evidence', readiness)
    with pytest.raises(ValueError, match='live_pilot_not_ready'):
        pilot_execution.PilotExperiment(PilotConfig(authorized=True), MANIFEST, tmp_path).run(
            provider_factory=lambda: pytest.fail('Provider must not be constructed'))
    assert calls == ['preflight']


def reviewed_config():
    """Synthetic contract fixture, never a claim about a real service."""
    identity = dict(provider='claude', model='synthetic-alias', base_url='https://cc-vibe.com')
    return PilotConfig(**identity, authorized=True, sandbox_image_id='sha256:' + 'a' * 64,
        request_input_tokens_upper_bound=100, request_bound_verified=True,
        request_bound_source='synthetic-input-contract',
        provider_contract=dict(**identity, verified=True, source='synthetic-service-contract',
            billing_provider='synthetic-billing', resolved_model='synthetic-resolved-model',
            usage_schema='openai_compatible', output_limit_parameter='max_tokens',
            reasoning_in_output=True, cached_in_input=True, context_window_tokens=10000,
            max_output_tokens=2048, input_bound_source='synthetic-input-contract'),
        price_snapshot=dict(provider='claude', model='synthetic-alias', version='synthetic-price-v1',
            currency='USD', effective_date='2026-10-15', source='synthetic-price-source',
            input_per_million='1', output_per_million='2', cached_per_million='1',
            reasoning_rule='included_in_output'),
        pricing_approval=dict(**identity, verified=True, source='synthetic-price-review',
            billing_provider='synthetic-billing', price_version='synthetic-price-v1',
            price_source='synthetic-price-source', billing_unit='per_million_tokens',
            no_additional_charges=True))


def passed_evidence():
    return {k: {'status': 'PASS', 'evidence': 'synthetic-execution-only'} for k in REQUIRED}


def test_complete_synthetic_contract_can_pass_without_executing_ci():
    report = readiness_report(reviewed_config(), passed_evidence())
    assert report['LIVE_PILOT_READY'] == 'READY'
    assert report['CODE_PREFLIGHT'] == 'PASS'
    assert report['checks']['CI_REGRESSION_PASSED']['status'] == 'NOT_RUN'
    assert report['paid_requests_sent'] == 0


@pytest.mark.parametrize('field,value', [
    ('verified', False), ('source', 'UNKNOWN'), ('resolved_model', ''),
    ('model', 'other-model'), ('base_url', 'https://other-provider.com'),
    ('usage_schema', 'anthropic'), ('output_limit_parameter', 'max_output_tokens'),
    ('reasoning_in_output', False), ('cached_in_input', False),
    ('context_window_tokens', 1000), ('max_output_tokens', 512),
    ('input_bound_source', 'other-input-bound'),
])
def test_contract_gaps_cannot_pass_live_admission(field, value):
    config = reviewed_config()
    config = config.model_copy(update={'provider_contract': config.provider_contract.model_copy(update={field: value})})
    assert readiness_report(config, passed_evidence())['LIVE_PILOT_READY'] == 'NOT_READY'


@pytest.mark.parametrize('field', [
    'provider', 'model', 'version', 'currency', 'effective_date', 'source',
    'input_per_million', 'output_per_million', 'cached_per_million', 'reasoning_rule',
])
def test_every_price_field_is_required_for_pilot(field):
    config = reviewed_config()
    price = dict(config.price_snapshot)
    del price[field]
    config = config.model_copy(update={'price_snapshot': price})
    assert readiness_report(config, passed_evidence())['checks']['COST_LIMIT_CONFIGURED']['status'] != 'PASS'


@pytest.mark.parametrize('field,value', [
    ('verified', False), ('source', 'UNKNOWN'), ('billing_provider', 'other'),
    ('price_version', 'other'), ('price_source', 'other'), ('billing_unit', 'per_token'),
    ('no_additional_charges', False), ('base_url', 'https://other-provider.com'),
])
def test_unreviewed_or_mismatched_pricing_cannot_pass(field, value):
    config = reviewed_config()
    config = config.model_copy(update={'pricing_approval': config.pricing_approval.model_copy(update={field: value})})
    assert readiness_report(config, passed_evidence())['checks']['COST_LIMIT_CONFIGURED']['status'] != 'PASS'


@pytest.mark.parametrize('key', ['COST_LIMIT_CONFIGURED', 'PROVIDER_PARAMETERS_CONFIGURED',
    'TOKEN_BUDGET_ENFORCED', 'PILOT_REGRESSION_PASSED'])
def test_explicit_unknown_cannot_be_upgraded_by_valid_configuration(key):
    evidence = passed_evidence()
    evidence[key] = {'status': 'UNKNOWN', 'evidence': 'synthetic-unknown'}
    assert readiness_report(reviewed_config(), evidence)['checks'][key]['status'] != 'PASS'


def test_code_pass_does_not_authorize_or_make_missing_provider_ready():
    report = readiness_report(PilotConfig(sandbox_image_id='sha256:' + 'a'*64), passed_evidence())
    assert report['CODE_PREFLIGHT'] == 'PASS'
    assert report['LIVE_PILOT_READY'] == 'NOT_READY'
    assert report['authorized'] is False
