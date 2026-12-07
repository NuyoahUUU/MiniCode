"""Executable local Live Pilot admission. NOT_VERIFIED never means PASS."""
from pathlib import Path
import os
import subprocess
import sys
import xml.etree.ElementTree as ET

from minicode.eval.provider_preflight import parameter_check, price_check, usage_check, token_contract_verified

REQUIRED=(
    'HOST_FILESYSTEM_ISOLATED','PROVIDER_SECRETS_ISOLATED','NETWORK_POLICY_ENFORCED',
    'MODEL_CALL_LIMIT_ENFORCED','TOKEN_BUDGET_ENFORCED','TOKEN_BUDGET_MECHANISM_VERIFIED','EXPERIMENT_BUDGET_ENFORCED',
    'COST_LIMIT_CONFIGURED','OFFLINE_PLAN_NOT_EXPOSED','INDEPENDENT_ORACLE_VERIFIED',
    'EXPERIMENT_ARMS_ISOLATED','LEDGER_RECOVERY_VERIFIED','PILOT_REGRESSION_PASSED',
    'VALIDATION_INPUTS_VERIFIED')
VALID_STATUSES={'PASS','FAIL','NOT_VERIFIED','NOT_APPLICABLE'}


def readiness_report(config,evidence):
    checks={key:dict(status='NOT_VERIFIED',evidence='尚无本次执行证据') for key in REQUIRED}
    for key,value in evidence.items():
        if key in checks and isinstance(value,dict) and value.get('status') in VALID_STATUSES:
            checks[key]=dict(value)
    # Mandatory checks cannot be waived by NOT_APPLICABLE.
    for key in REQUIRED:
        if checks[key]['status']=='NOT_APPLICABLE':
            checks[key]=dict(status='NOT_VERIFIED',evidence='必需项不接受 NOT_APPLICABLE')
    checks['COST_LIMIT_CONFIGURED']=price_check(config)
    if not token_contract_verified(config):
        checks['TOKEN_BUDGET_ENFORCED']=dict(status='NOT_VERIFIED',evidence='Provider 请求输入上界尚未核定')
    if not config.sandbox_image_id:
        for key in ('HOST_FILESYSTEM_ISOLATED','PROVIDER_SECRETS_ISOLATED','NETWORK_POLICY_ENFORCED'):
            checks[key]=dict(status='NOT_VERIFIED',evidence='未选择不可变的 Sandbox 镜像')
    # No billing/quota connector exists. A configuration assertion is not
    # evidence of an executable Provider-side spending restriction.
    checks['PROVIDER_SPENDING_CAP_VERIFIED']=dict(
        status='NOT_VERIFIED' if config.require_provider_spending_cap else 'NOT_APPLICABLE',
        evidence='需要独立核实 Provider 实际支付/配额限制' if config.require_provider_spending_cap
            else '本配置仅要求本地保守费用准入，不声称绝对账单硬上限')
    checks['PROVIDER_PARAMETERS_CONFIGURED']=parameter_check(config)
    checks['PROVIDER_USAGE_VERIFIED']=usage_check(config)
    checks['CI_REGRESSION_PASSED']=dict(status='NOT_RUN', evidence='完整回归属于常规 CI；Pilot 不执行 HELD_OUT_TEST')
    checks['PILOT_AUTHORIZED']=dict(status='PASS' if config.authorized else 'FAIL', evidence='显式付费授权开关')
    # Explicit failed/unknown observations cannot be promoted by configuration.
    for key,value in evidence.items():
        if key in checks and (not isinstance(value,dict) or value.get('status')!='PASS'):
            status=value.get('status') if isinstance(value,dict) else None
            checks[key]=dict(status='FAIL' if status=='FAIL' else 'NOT_VERIFIED',
                evidence='本次证据失败或尚未核定；配置不能代替执行证据')
    required=(*REQUIRED,'PROVIDER_PARAMETERS_CONFIGURED','PROVIDER_USAGE_VERIFIED','PILOT_AUTHORIZED',
              *(('PROVIDER_SPENDING_CAP_VERIFIED',) if config.require_provider_spending_cap else ()))
    blockers=[key for key in required if checks[key]['status']!='PASS']
    code_keys=tuple(k for k in REQUIRED if k not in {'TOKEN_BUDGET_ENFORCED','COST_LIMIT_CONFIGURED'})
    return dict(LIVE_PILOT_READY='NOT_READY' if blockers else 'READY',checks=checks,
        CODE_PREFLIGHT=('FAIL' if any(checks[k]['status']=='FAIL' for k in code_keys) else
            'PASS' if all(checks[k]['status']=='PASS' for k in code_keys) else 'NOT_VERIFIED'),
        blockers=blockers,authorized=config.authorized,paid_requests_sent=0,
        billed_cost_guaranteed=False)


def collect_readiness_evidence(config,*,include_ci=False,output_directory):
    """Run scoped checks only; legacy include_ci never executes full CI.

    Full regression remains `make ci`. Pilot admission verifies the same safety,
    budget, recovery and Oracle mechanisms using authorized inputs only.
    """
    root=Path(__file__).resolve().parents[2]
    output=Path(output_directory); output.mkdir(parents=True,exist_ok=True)
    groups={
        'sandbox':(['tests/test_container_sandbox.py','tests/test_pilot_validation_boundary.py'],
            ['HOST_FILESYSTEM_ISOLATED','PROVIDER_SECRETS_ISOLATED','NETWORK_POLICY_ENFORCED','INDEPENDENT_ORACLE_VERIFIED']),
        'budget':(['tests/test_experiment_budget.py','tests/test_budget_provider_gateway.py','tests/test_runtime_trial_budget.py','tests/test_phase26_pilot.py','tests/test_runtime_crash_consistency.py','tests/test_tool_call_ledger.py','tests/test_recovery_runtime_integration.py'],
            ['TOKEN_BUDGET_ENFORCED','TOKEN_BUDGET_MECHANISM_VERIFIED','EXPERIMENT_BUDGET_ENFORCED','MODEL_CALL_LIMIT_ENFORCED','LEDGER_RECOVERY_VERIFIED']),
        'isolation':(['tests/test_eval_phase25_pilot.py','tests/test_live_pilot_preflight.py','tests/test_pilot_validation_boundary.py'],
            ['OFFLINE_PLAN_NOT_EXPOSED','EXPERIMENT_ARMS_ISOLATED','VALIDATION_INPUTS_VERIFIED']),
    }
    evidence={}
    environment=dict(os.environ,MINICODE_RUN_LIVE_PROVIDER_TESTS='false',MINICODE_LLM_ENABLED='false')
    # Tests must probe the selected immutable image, not an unrelated tag.
    if config.sandbox_image_id:
        environment['MINICODE_SANDBOX_TEST_IMAGE']=config.sandbox_image_id
    else:
        environment.pop('MINICODE_SANDBOX_TEST_IMAGE',None)
    for group,(tests,keys) in groups.items():
        junit=output/(group+'.xml')
        log=output/(group+'.log')
        with log.open('w') as handle:
            result=subprocess.run([sys.executable,'-m','pytest','-p','minicode.eval.pilot_test_guard',
                *tests,'--junitxml='+str(junit)],
                cwd=root,env=environment,stdout=handle,stderr=subprocess.STDOUT)
        tree=ET.parse(junit)
        suites=list(tree.getroot().iter('testsuite'))
        skipped=sum(int(s.get('skipped',0)) for s in suites)
        count=sum(int(s.get('tests',0)) for s in suites)
        status='FAIL' if result.returncode else 'NOT_VERIFIED' if skipped or count==0 else 'PASS'
        for key in keys:
            evidence[key]=dict(status=status,evidence=str(junit),test_count=count,skipped=skipped)
    evidence['PILOT_REGRESSION_PASSED']=dict(
        status='PASS' if all(v['status']=='PASS' for v in evidence.values()) else 'NOT_VERIFIED',
        evidence='本次固定专项检查集；完整 CI 单独执行')
    # Bind executed checks to selected inputs and source state, not historical CI.
    import hashlib
    import json
    from minicode.eval.pilot_inputs import VIEW_SHA256
    source_hash=hashlib.sha256()
    for path in sorted((* (root/'minicode').rglob('*.py'), * (root/'tests').rglob('*.py'))):
        source_hash.update(path.relative_to(root).as_posix().encode())
        source_hash.update(path.read_bytes())
    report=readiness_report(config,evidence)
    report['evidence_binding']=dict(config_sha256=hashlib.sha256(
        json.dumps(config.model_dump(),sort_keys=True).encode()).hexdigest(),
        source_sha256=source_hash.hexdigest(),validation_view_sha256=VIEW_SHA256,
        scope='VALIDATION_ONLY_NO_REFERENCE_PLANS',legacy_include_ci_requested=include_ci)
    return report
