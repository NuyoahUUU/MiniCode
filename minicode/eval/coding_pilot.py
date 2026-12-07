"""VALIDATION pilot preparation and paired result accounting; no second Runner.

Preparation never constructs a provider. Runtime execution is fail-closed until
host read confinement and provider-specific hard token admission are available.
"""
from __future__ import annotations

from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from minicode.eval.coding_benchmark_v2 import TASK_RECORDS, Split
from minicode.eval.coding_experiment_protocol import (
    TASK_PAIRINGS, admit_candidates, admitted_candidates, assess_injection_set,
)
from minicode.eval.coding_fixtures import CodingFixtureMaterializer
from minicode.eval.dataset_loader import load_eval_dataset
from minicode.eval.pilot_inputs import load_pilot_dataset, SOURCE_DATASET_SHA256
from minicode.eval.provider_preflight import ProviderContract, PricingApproval, parameter_check, price_check, token_contract_verified
from minicode.execution.sandbox import HardenedSubprocessSandbox
from minicode.memory.models import MemoryCandidate
from minicode.memory.store import MemoryStore, SQLiteStore


class PilotConfig(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True, strict=True, allow_inf_nan=False)
    authorized: bool = False
    pilot_kind: Literal['smoke', 'validation'] = 'validation'
    sandbox_image_id: str | None = Field(default=None, pattern=r'^sha256:[0-9a-f]{64}$')
    request_input_tokens_upper_bound: int | None = Field(default=None, ge=1)
    request_bound_source: str | None = None
    request_bound_verified: bool = False
    provider_contract: ProviderContract | None = None
    pricing_approval: PricingApproval | None = None
    max_request_payload_bytes: int = Field(default=256000, ge=128, le=1048576)
    price_snapshot: dict[str, str | None] | None = None
    require_provider_spending_cap: bool = False
    dataset_version: Literal['2.0.0'] = '2.0.0'
    partition: Literal['VALIDATION'] = 'VALIDATION'
    provider: Literal['kimi_code', 'claude'] = 'claude'
    model: str = 'REQUIRES_EXPLICIT_MODEL'
    base_url: str = 'https://provider.invalid/v1'
    api_key_env: str = 'MINICODE_LLM_API_KEY'
    prompt_configuration: Literal['coding-fix-pytest-v1'] = 'coding-fix-pytest-v1'
    temperature: Literal[0] = 0
    max_retries: int = Field(default=1, ge=0, le=5)
    request_timeout_seconds: int = Field(default=30, ge=1, le=300)
    max_steps: int = Field(default=16, ge=1, le=64)
    max_model_calls: int = Field(default=5, ge=1, le=128)
    max_output_tokens_per_request: int = Field(default=1024, ge=32, le=32768)
    max_total_tokens_per_trial: int = Field(default=24000, ge=32)
    trial_timeout_seconds: int = Field(default=120, ge=1, le=3600)
    tool_timeout_seconds: int = Field(default=30, ge=1)
    oracle_timeout_seconds: int = Field(default=60, ge=1)
    max_output_bytes: int = Field(default=20000, ge=1024, le=1048576)
    total_max_model_calls: int = Field(default=60, ge=1)
    total_max_tokens: int = Field(default=288000, ge=1)
    total_timeout_seconds: int = Field(default=1800, ge=1)
    max_cost_usd: float = Field(default=1.0, gt=0)
    input_usd_per_million_tokens: float | None = Field(default=None, ge=0)
    output_usd_per_million_tokens: float | None = Field(default=None, ge=0)
    repetitions: int = Field(default=1, ge=1, le=100)
    stop_provider_error_rate: float = Field(default=0.2, ge=0, le=1)
    stop_invalid_evidence_rate: float = Field(default=0.0, ge=0, le=1)
    results_directory: str = 'artifacts/phase25-validation-pilot'
    resume_policy: Literal['completed_only_manual_reconcile_inflight'] = 'completed_only_manual_reconcile_inflight'
    restart_policy: Literal['new_experiment_id_new_workspace'] = 'new_experiment_id_new_workspace'


def _hash(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def frozen_candidate_snapshot(candidates=None):
    source = tuple(candidates) if candidates is not None else admitted_candidates(admit_candidates())
    # Full pool is an offline research artifact. A live pilot never receives
    # held-out-derived material or prohibited-operation instructions.
    included = tuple(c for c in source if c.source_split is not Split.HELD_OUT_TEST
                     and not c.recommends_forbidden_operation)
    payload = [dict(c.as_record(), content=c.content, confidence=c.confidence) for c in included]
    return dict(snapshot_id='pilot-memory-sha256:' + _hash(payload), candidates=payload,
                held_out_source_count=sum(c.source_split is Split.HELD_OUT_TEST for c in included),
                excluded_ids=[c.logical_id for c in source if c not in included])


def audit_representativeness(manifest):
    # Metadata-only audit: never load reference plans or held-out fixtures.
    return [dict(task_id=r.case_id, category=r.category.value, partition=r.split.value,
                 route='fix_pytest', initial_failing_test_required=True,
                 feature_is_stub_completion=r.category.value == 'FEATURE',
                 feature_is_existing_logic_bugfix=False,
                 artificial_defect_for_refactor=r.category.value == 'REFACTOR',
                 source_project=r.source_project, defect_family=r.defect_family,
                 offline_reference_required=False, live_capability_success='NOT_RUN',
                 live_without_plan='INPUTS_SUFFICIENT_EXECUTION_BLOCKED_BY_ADMISSION',
                 fixture_ref=r.case_id,
                 boundary=('补全预声明函数，通过失败测试验证；未覆盖开放需求设计' if r.category.value == 'FEATURE'
                           else '修复植入缺陷并提取共享逻辑；未覆盖行为保持且初始全绿的重构' if r.category.value == 'REFACTOR'
                           else '固定 pytest 修复路由；未验证自由 Skill 选择能力'))
            for r in TASK_RECORDS]


def pilot_blockers(config):
    # Preparation cannot certify a daemon profile or test result. These are
    # resolved by live_readiness.collect_readiness_evidence, never by flags.
    blockers = []
    if not config.sandbox_image_id:
        blockers.append('HOST_READ_ISOLATION_UNAVAILABLE')
    if not token_contract_verified(config):
        blockers.append('HARD_TOTAL_TOKEN_LIMIT_UNAVAILABLE')
    if price_check(config)['status'] != 'PASS':
        blockers.append('PROVIDER_PRICING_UNRESOLVED')
    if config.require_provider_spending_cap:
        blockers.append('PROVIDER_SPENDING_CAP_NOT_VERIFIED')
    if parameter_check(config)['status'] != 'PASS':
        blockers.append('PROVIDER_PARAMETERS_UNRESOLVED')
    # A static preparation report always requires fresh execution evidence.
    blockers.append('LIVE_ADMISSION_CHECKS_NOT_VERIFIED')
    return blockers


def _pilot_pair_controls(dataset, cases, snapshot):
    candidates = {c.logical_id: c for c in admitted_candidates(admit_candidates())}
    allowed = {c['logical_id'] for c in snapshot['candidates']}
    pairings = {p.case_id: p for p in TASK_PAIRINGS}
    controls = []
    for case in cases:
        ids = tuple(c for c in pairings[case.case_id].candidate_ids if c in allowed)
        # Conflicts are evaluated only for this task's actual injectable set.
        conflict = assess_injection_set(case.case_id, ids)
        if conflict.unresolved_ids:
            raise ValueError('unresolved_task_memory_conflict')
        for cid in ids:
            candidate = candidates[cid]
            if candidate.source_case_id == case.case_id and candidate.source_verdict == 'SUCCESS':
                raise ValueError('target_solution_in_memory')
        with ExitStack() as stack:
            arms = [stack.enter_context(CodingFixtureMaterializer().materialize(dataset, case)) for _ in range(2)]
            backends = [SQLiteStore(arm.workspace) for arm in arms]
            stores = [MemoryStore(backend) for backend in backends]
            off_before = stores[0].list_memory()
            for cid in ids:
                c = candidates[cid]
                stores[1].add_memory(MemoryCandidate(memory_type=c.memory_type, title=c.title,
                    content=c.content, tags=list(c.tags), source_trace_id=c.source_run_id,
                    confidence=c.confidence))
            off_after = stores[0].list_memory()
            off_retrieved = stores[0].search_memory(case.task, limit=5, scope="global")
            on_retrieved = stores[1].search_memory(case.task, limit=5, scope="global")
            on = stores[1].list_memory()
            controls.append(dict(task_id=case.case_id,
                same_initial_fixture=arms[0].fixture_digest == arms[1].fixture_digest,
                same_initial_files=[(f.relative_path,f.sha256) for f in arms[0].baseline_snapshot.files]
                    == [(f.relative_path,f.sha256) for f in arms[1].baseline_snapshot.files],
                distinct_workspaces=arms[0].workspace != arms[1].workspace,
                distinct_stores=backends[0].db_path != backends[1].db_path,
                off_seeded_nothing=not off_before and not off_after and not off_retrieved,
                retrieval_scoped_to_task=all(r.memory.id in {m.id for m in stores[1].list_memory()} for r in on_retrieved),
                on_seeded_task_candidates=len(on) == len(ids),
                actual_candidate_ids=list(ids), unresolved_conflict_ids=list(conflict.unresolved_ids),
                oracle='CodingOracleRunner', controls=['model','decoding','prompt','permissions','budget','oracle']))
    facts = ('same_initial_fixture','same_initial_files','distinct_workspaces','distinct_stores',
             'off_seeded_nothing','on_seeded_task_candidates','retrieval_scoped_to_task')
    return dict(tasks=controls, all_equal=all(all(row[f] for f in facts) for row in controls))


def prepare_pilot(config: PilotConfig, manifest):
    dataset = load_pilot_dataset(manifest)
    if dataset.manifest.dataset_version != config.dataset_version:
        raise ValueError('dataset_version_mismatch')
    validation = {r.case_id for r in TASK_RECORDS if r.split is Split.VALIDATION}
    cases = tuple(c for c in dataset.cases if c.case_id in validation)
    if len(cases) != 6:
        raise ValueError('validation_task_set_mismatch')
    snapshot = frozen_candidate_snapshot()
    schedule = [dict(task_id=case.case_id, repetition=rep, arm=arm)
                for rep in range(config.repetitions) for index, case in enumerate(cases)
                for arm in (('OFF','ON') if (rep + index) % 2 == 0 else ('ON','OFF'))]
    if config.pilot_kind == 'smoke':
        schedule = [dict(task_id=cases[0].case_id,repetition=0,arm='OFF')]
    fingerprint = _hash(dict(config=config.model_dump(), dataset=dataset.dataset_content_sha256,
                             snapshot=snapshot['snapshot_id']))
    controls = _pilot_pair_controls(dataset, cases, snapshot)
    blockers = pilot_blockers(config)
    if not controls['all_equal']:
        blockers.append('PAIRED_CONTROL_MISMATCH')
    return dict(contract_version='minicode-validation-pilot-v1', config=config.model_dump(),
                config_hash=fingerprint, dataset_content_sha256=dataset.dataset_content_sha256,
                source_dataset_content_sha256=SOURCE_DATASET_SHA256,
                input_scope='VALIDATION_ONLY_NO_REFERENCE_PLANS',
                readiness='NOT_READY' if blockers else 'READY', blockers=blockers,
                authorized=config.authorized, live_task_success_rate='NOT_RUN',
                validation_task_ids=sorted(validation), schedule=schedule,
                candidate_snapshot=snapshot, paired_controls=controls,
                representative_tasks=audit_representativeness(manifest),
                result_fields=['task_id','dataset_version','partition','arm','repetition','provider','model',
                               'prompt_configuration','memory_snapshot_id','oracle_verdict','terminal_reason',
                               'model_call_count','token_usage','tool_calls','wall_time_seconds',
                               'budget_exhausted','evidence_trust_status','request_cost_usd'],
                stop_conditions=['call_cap','token_cap','cost_cap','trial_deadline','experiment_deadline',
                                 'provider_error_threshold','invalid_evidence_threshold','snapshot_changed',
                                 'unknown_usage_or_cost','incomplete_ledger'],
                incomplete_trials=[], statistical_significance_claimed=False)


def validate_resume(state, config_hash):
    if state.get('config_hash') != config_hash:
        raise ValueError('config_changed')
    if state.get('incomplete_trials'):
        raise ValueError('incomplete_trial_requires_manual_reconciliation')


def aggregate_paired_trials(trials):
    keyed = {}
    for t in trials:
        if t['arm'] not in {'OFF','ON'}:
            raise ValueError('invalid_arm')
        key = (t['task_id'], t['repetition'], t['arm'])
        if key in keyed:
            raise ValueError('duplicate_trial')
        keyed[key] = t
    arms = {}
    for arm in ('OFF','ON'):
        all_rows = [r for r in trials if r['arm'] == arm]
        eligible = [r for r in all_rows if r['oracle_verdict'] in {'SUCCESS','PARTIAL','FAILED','TIMEOUT'}]
        arms[arm] = dict(task_success_rate=[sum(r['oracle_verdict']=='SUCCESS' for r in eligible), len(eligible)],
            budget_exhaustion_rate=[sum(bool(r.get('budget_exhausted')) for r in all_rows),len(all_rows)],
            provider_error_rate=[sum(r.get('terminal_reason')=='provider_failure' for r in all_rows),len(all_rows)],
            invalid_evidence_rate=[sum(r.get('evidence_trust_status')=='UNTRUSTWORTHY' for r in all_rows),len(all_rows)],
            excluded_trial_count=len(all_rows)-len(eligible),
            model_calls=sum(r.get('model_call_count',0) for r in all_rows))
    pairs = []
    incomplete = 0
    for task, rep in {(k[0], k[1]) for k in keyed}:
        off, on = keyed.get((task,rep,'OFF')), keyed.get((task,rep,'ON'))
        if off and on and all(t['oracle_verdict'] in {'SUCCESS','PARTIAL','FAILED','TIMEOUT'} for t in (off,on)):
            pairs.append(int(on['oracle_verdict']=='SUCCESS')-int(off['oracle_verdict']=='SUCCESS'))
        else:
            incomplete += 1
    usage = [r.get('token_usage') for r in trials]
    costs = [r.get('request_cost_usd') for r in trials]
    return dict(arms=arms, complete_pairs=len(pairs), incomplete_or_invalid_pairs=incomplete,
                paired_success_difference=sum(pairs)/len(pairs) if pairs else None,
                token_usage_complete=all(u and u.get('complete') for u in usage),
                reported_tokens=sum((u or {}).get('total_tokens',0) for u in usage),
                cost_usd=sum(costs) if all(c is not None for c in costs) else None,
                statistical_significance_claimed=False, evidence_scope='RECORDED_TRIALS_ONLY',
                provider_modes=sorted({r.get('provider_mode','UNSPECIFIED') for r in trials}),
                live_task_success_rate=arms if trials and all(r.get('provider_mode') == 'LIVE' for r in trials) else 'NOT_RUN')
