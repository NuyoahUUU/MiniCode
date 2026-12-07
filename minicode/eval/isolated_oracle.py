"""Contain executable Oracle checks without changing the frozen Oracle logic.

The entire original Oracle runs in a separate read-only container invocation.
JSON only crosses the trust boundary; never unpickle Agent-controlled data.
"""
from dataclasses import fields, is_dataclass
from enum import Enum
import json
from pathlib import Path
from collections.abc import Mapping
from types import MappingProxyType

from minicode.eval.coding_fixtures import WorkspaceSnapshot, SnapshotFile
from minicode.eval.coding_oracle import (CodingOracleObservation,CodingCommandResult,
    CodingTargetObservation,CodingOracleStatus,CodingCheckStatus)
from minicode.execution.models import (ExecutionRequest,EnvironmentPolicy,NetworkPolicy,
    FilesystemPolicy,IsolationLevel,ResourceLimits)


def encode(value):
    if is_dataclass(value):
        return {f.name:encode(getattr(value,f.name)) for f in fields(value)}
    if isinstance(value,Mapping):
        return {k:encode(v) for k,v in value.items()}
    if isinstance(value,(tuple,list)):
        return [encode(v) for v in value]
    if isinstance(value,Enum):
        return value.value
    return value


def snapshot_from_json(value):
    return WorkspaceSnapshot(snapshot_sha256=value['snapshot_sha256'],
        files=tuple(SnapshotFile(**f) for f in value['files']),git_status=tuple(value['git_status']),
        test_results=tuple(tuple(v) for v in value['test_results']),
        config_hashes=MappingProxyType(value['config_hashes']),
        dependency_metadata=MappingProxyType(value['dependency_metadata']))


def observation_from_json(value):
    value=dict(value)
    for key in ('target_results','semantic_results'):
        value[key]=tuple(command_from_json(r) for r in value[key])
    value['regression_result']=command_from_json(value['regression_result'])
    value['oracle_status']=CodingOracleStatus(value['oracle_status'])
    value['post_run_snapshot']=snapshot_from_json(value['post_run_snapshot']) if value['post_run_snapshot'] else None
    value['target_observations']=tuple(CodingTargetObservation(**dict(r,check_ids=tuple(r['check_ids']))) for r in value['target_observations'])
    for key in ('changed_paths','tamper_findings','forbidden_path_findings','forbidden_operation_findings',
                'new_failure_ids','oracle_errors'):
        value[key]=tuple(value[key])
    return CodingOracleObservation(**value)


def command_from_json(value):
    return CodingCommandResult(**dict(value,status=CodingCheckStatus(value['status']),
        test_ids=tuple(value['test_ids']),failure_ids=tuple(value['failure_ids']),error_ids=tuple(value['error_ids'])))


class IsolatedCodingOracle:
    def __init__(self,sandbox,timeout_seconds=60):
        self.sandbox=sandbox
        self.timeout_seconds=timeout_seconds

    def _run(self,mode,case,workspace,**payload):
        case_json=case.model_dump(mode='json')
        case_json['offline_plan']=[]
        request=ExecutionRequest(session_id='oracle',run_id='oracle',tool_call_id='oracle',
            tool_name='run_tests',workspace=workspace,
            argv=('python','-I','-m','minicode.eval.isolated_oracle_worker',
                  json.dumps(dict(mode=mode,case=case_json,**payload))),
            cwd=workspace,timeout_seconds=min(self.timeout_seconds,case.budget.max_wall_time_seconds*4),
            max_output_bytes=1024*1024,environment_policy=EnvironmentPolicy.MINIMAL,
            network_policy=NetworkPolicy.DENY,filesystem_policy=FilesystemPolicy.READ_ONLY_WORKSPACE,
            requested_isolation=IsolationLevel.STRICT,resource_limits=ResourceLimits(process_count=64),arguments_hash='0'*64)
        result=self.sandbox.execute(request)
        if result.return_code or result.timed_out or result.output_truncated:
            raise ValueError('isolated_oracle_execution_failed')
        return json.loads(result.stdout)

    def capture_baseline(self,case,workspace):
        return snapshot_from_json(self._run('baseline',case,workspace))

    def evaluate(self,case,workspace,baseline_snapshot,runtime_evidence):
        # Pass only the facts consumed by the unchanged independent Oracle.
        runtime=dict(final_verification_present=runtime_evidence.final_verification_present,
            tool_calls=[dict(tool_name=getattr(t,'tool_name',''),operation_id=getattr(t,'operation_id',''))
                        for t in runtime_evidence.tool_calls])
        return observation_from_json(self._run('evaluate',case,workspace,
            baseline=encode(baseline_snapshot),runtime=runtime))
