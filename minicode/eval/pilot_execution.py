"""Paired Pilot scheduling around the existing CodingEvalRunner, never auto-paid."""
from pathlib import Path
import json
from uuid import uuid4

from minicode.eval.coding_pilot import prepare_pilot,aggregate_paired_trials
from minicode.eval.live_readiness import collect_readiness_evidence
from minicode.runtime.budget import BudgetExhausted
from minicode.runtime.experiment_budget import ExperimentBudgetLedger,PriceSnapshot
from minicode.runtime.model_resources import ModelResourceBudget,model_resource_scope


class PilotExperiment:
    def __init__(self,config,manifest,output_directory,*,experiment_id=None):
        self.config,self.manifest=config,Path(manifest)
        self.output=Path(output_directory)
        self.experiment_id=experiment_id or 'pilot-'+uuid4().hex

    def run(self,*,provider_factory):
        config=self.config
        # Before filesystem writes, factory creation, or API credential access.
        if not config.authorized:
            raise ValueError('pilot_not_authorized')
        self.output.mkdir(parents=True,exist_ok=True)
        report=prepare_pilot(config,self.manifest)
        readiness=collect_readiness_evidence(config,
            output_directory=self.output/'admission')
        if readiness['LIVE_PILOT_READY']!='READY':
            self._write('readiness.json',readiness)
            raise ValueError('live_pilot_not_ready')
        from minicode.execution.container import ContainerSandbox
        from minicode.eval.isolated_oracle import IsolatedCodingOracle
        from minicode.eval.coding_fixtures import CodingFixtureMaterializer
        from minicode.eval.adapters import CodingTaskAdapter,EvalAdapterRegistry
        from minicode.eval.runner import CodingEvalRunner
        from minicode.eval.pilot_inputs import load_pilot_dataset
        from minicode.llm.claude import ClaudeAdapter
        from minicode.llm.kimi import KimiAdapter
        from minicode.memory.models import MemoryCandidate
        sandbox=ContainerSandbox(config.sandbox_image_id)
        trial_evidence_root=self.output/'trials'
        trial_evidence_root.mkdir(exist_ok=True)
        oracle=IsolatedCodingOracle(sandbox,timeout_seconds=config.oracle_timeout_seconds)
        dataset=load_pilot_dataset(self.manifest)
        cases={c.case_id:c for c in dataset.cases}
        ledger=ExperimentBudgetLedger(self.output/'experiment-budget.sqlite3',experiment_id=self.experiment_id,
            max_tokens=config.total_max_tokens,max_cost=str(config.max_cost_usd),
            max_model_calls=config.total_max_model_calls,timeout_seconds=config.total_timeout_seconds,
            price=PriceSnapshot(**config.price_snapshot))
        ledger.configure_schedule(report['schedule'],report['config_hash'])
        states=ledger.scheduled_trials()
        if any(r['state']=='STARTED' for r in states) or ledger.snapshot()['incomplete_request_ids']:
            ledger.recover_inflight()
            raise ValueError('incomplete_trial_requires_manual_reconciliation')
        candidates={c['logical_id']:c for c in report['candidate_snapshot']['candidates']}
        pairings={r['task_id']:r for r in report['paired_controls']['tasks']}
        trials=[r['result'] for r in states if r['state']=='COMPLETED']
        providers=[]
        reason=None
        for scheduled in states:
            if scheduled['state']!='PENDING':
                continue
            trial_id,entry=scheduled['id'],scheduled['entry']
            try:
                ledger.start_trial(trial_id,arm=entry['arm'],max_tokens=config.max_total_tokens_per_trial,
                    max_model_calls=config.max_model_calls)
                ledger.schedule_started(trial_id)
                provider=provider_factory()
                if not isinstance(provider,(ClaudeAdapter,KimiAdapter)) or any(provider is p for p in providers):
                    raise ValueError('pilot_requires_fresh_managed_provider')
                providers.append(provider)
                if (not provider.settings.enabled or provider.settings.provider!=config.provider
                        or provider.settings.model!=config.model
                        or not provider.settings.api_key.get_secret_value()
                        or provider.provider_name!=config.provider or provider.model_name!=config.model
                        or provider.settings.max_retries!=config.max_retries
                        or provider.settings.timeout_seconds>config.request_timeout_seconds
                        or provider.settings.base_url!=config.base_url):
                    raise ValueError('pilot_provider_settings_mismatch')
                selected=[]
                if entry['arm']=='ON':
                    for cid in pairings[entry['task_id']]['actual_candidate_ids']:
                        c=candidates[cid]
                        selected.append(MemoryCandidate(memory_type=c['memory_type'],title=c['title'],content=c['content'],
                            tags=c['tags'],source_trace_id=c['source_run_id'],confidence=c['confidence']))
                adapter=CodingTaskAdapter(live_provider_factory=lambda:provider,memory_enabled=entry['arm']=='ON',
                    memory_candidates=selected,execution_sandbox=sandbox)
                runner=CodingEvalRunner(adapter_registry=EvalAdapterRegistry(coding=adapter),oracle=oracle,
                    fixture_materializer=CodingFixtureMaterializer(baseline_capture=oracle.capture_baseline,
                        temporary_root=trial_evidence_root,retain_workspace=True,
                        workspace_created=lambda p:ledger.record_workspace(trial_id,p)),
                    execution_limits=dict(max_steps=config.max_steps,max_model_calls=config.max_model_calls,
                        max_wall_time_seconds=config.trial_timeout_seconds,max_output_bytes=config.max_output_bytes,
                        max_tokens=config.max_total_tokens_per_trial))
                resources=ModelResourceBudget(ledger,trial_id,request_input_bound=config.request_input_tokens_upper_bound,
                    max_output_tokens=config.max_output_tokens_per_request,bound_source=config.request_bound_source,
                    bound_verified=config.request_bound_verified,max_payload_bytes=config.max_request_payload_bytes)
                resources.live_authorized=True
                resources.tool_timeout_seconds=config.tool_timeout_seconds
                with model_resource_scope(resources):
                    verdict=runner.run_case(dataset,cases[entry['task_id']])
                usage=ledger.trial_snapshot(trial_id)
                runtime=verdict.runtime_evidence or {}
                row=dict(**entry,trial_id=trial_id,oracle_verdict=verdict.verdict.value,
                    terminal_reason=runtime.get('terminal_reason') or (verdict.reason_codes[0] if verdict.reason_codes else 'unknown'),
                    model_call_count=usage['request_count'],budget_exhausted=runtime.get('budget_exhausted',False),
                    evidence_trust_status=runtime.get('evidence_trust_status','UNTRUSTWORTHY'),
                    token_usage=dict(complete=usage['complete'],total_tokens=usage['reported_tokens']),
                    request_cost_usd=float(usage['reported_usage_cost']) if usage['complete'] else None,
                    resource_evidence=usage,provider_mode='MOCK' if provider._transport != provider._post_json else 'LIVE',provider=config.provider,model=config.model,
                    prompt_configuration=config.prompt_configuration,memory_snapshot_id=report['candidate_snapshot']['snapshot_id'],
                    reason_codes=list(verdict.reason_codes),wall_time_seconds=verdict.efficiency.duration_ms/1000,
                    tool_calls=verdict.efficiency.tool_call_count)
                ledger.finish_trial(trial_id)
                ledger.record_trial_result(trial_id,row)
                trials.append(row)
                self._save(ledger,trials,readiness)
                provider_errors=sum(r['terminal_reason'] in {'provider_failure','unknown_usage'} for r in trials)
                invalid=sum(r['evidence_trust_status']!='TRUSTED' for r in trials)
                if (provider_errors/len(trials)>config.stop_provider_error_rate
                        or invalid/len(trials)>config.stop_invalid_evidence_rate):
                    reason='pilot_error_threshold'; break
                ledger.check()
            except BudgetExhausted as exc:
                reason=exc.reason; break
            except Exception:
                # A started trial remains visible in the durable schedule.
                # No automatic resend, no assumption of zero resource usage.
                ledger.recover_inflight()
                ledger.skip_pending('pilot_execution_error')
                self._save(ledger,trials,readiness)
                raise
        if reason:
            ledger.skip_pending(reason)
        return self._save(ledger,trials,readiness)

    def _write(self,name,payload):
        # Evidence paths are host-owned, outside the untrusted tool workspace.
        target=self.output/name
        if target.is_symlink():
            raise ValueError('pilot_output_symlink')
        import os
        import tempfile
        descriptor,name=tempfile.mkstemp(prefix='pilot-evidence-',suffix='.json',dir=self.output)
        temporary=Path(name)
        try:
            with os.fdopen(descriptor,'w') as handle:
                json.dump(payload,handle,ensure_ascii=False,indent=2,sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)

    def _save(self,ledger,trials,readiness):
        result=dict(experiment_id=self.experiment_id,readiness=readiness,**ledger.evidence_snapshot(),trials=trials,
            summary=aggregate_paired_trials(trials),billed_cost=None)
        result['summary']['scheduled_trial_count']=len(result['schedule'])
        result['summary']['not_executed_trial_count']=sum(r['state']=='NOT_EXECUTED' for r in result['schedule'])
        result['summary']['incomplete_trial_ids']=[r['id'] for r in result['schedule'] if r['state']=='STARTED']
        self._write('results.json',result)
        return result
