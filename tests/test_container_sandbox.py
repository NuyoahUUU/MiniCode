"""Real OS boundary probes use only synthetic secrets made by these tests."""
from dataclasses import replace
from pathlib import Path
import json
import os
import subprocess
import sys
import pytest
from minicode.execution.container import ContainerSandbox
from minicode.execution.models import (ExecutionRequest, EnvironmentPolicy, NetworkPolicy,
    FilesystemPolicy, IsolationLevel, ResourceLimits)


def image_id():
    selected=os.environ.get('MINICODE_SANDBOX_TEST_IMAGE','minicode-sandbox:phase26')
    try:
        result = subprocess.run(['docker','image','inspect',selected,
            '--format','{{.Id}}'],capture_output=True,text=True,timeout=10)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pytest.skip('container image/runtime unavailable; live readiness remains NOT_VERIFIED')
    if result.returncode:
        pytest.skip('build docker/sandbox/Dockerfile to verify OS isolation')
    return result.stdout.strip()


@pytest.fixture
def sandbox():
    return ContainerSandbox(image_id())


def req(workspace, argv, **kwargs):
    return ExecutionRequest(session_id='s',run_id='r',tool_call_id='t',tool_name='run_tests',
        workspace=workspace, argv=tuple(argv),cwd=workspace,timeout_seconds=10,max_output_bytes=4000,
        environment_policy=EnvironmentPolicy.MINIMAL,network_policy=NetworkPolicy.DENY,
        filesystem_policy=FilesystemPolicy.READ_ONLY_WORKSPACE,requested_isolation=IsolationLevel.STRICT,
        resource_limits=ResourceLimits(process_count=32),arguments_hash='a'*64,**kwargs)


def test_existing_backend_reproduces_host_read_risk_with_synthetic_file(tmp_path):
    from minicode.execution.sandbox import HardenedSubprocessSandbox
    workspace=tmp_path/'workspace'; workspace.mkdir()
    secret=tmp_path/'mock-host-secret'; secret.write_text('SYNTHETIC-HOST-SECRET')
    result=HardenedSubprocessSandbox().execute(replace(req(workspace,[sys.executable,'-c',
        f'from pathlib import Path; print(Path({str(secret)!r}).read_text())']),allow_degraded=True))
    assert 'SYNTHETIC-HOST-SECRET' in result.stdout


def test_pinned_image_required():
    with pytest.raises(ValueError,match='immutable'):
        ContainerSandbox('python:latest')


def test_python_shell_secrets_network_and_normal_pytest(sandbox,tmp_path,monkeypatch):
    workspace=tmp_path/'workspace'; workspace.mkdir()
    secret=tmp_path/'mock-host-secret'; secret.write_text('SYNTHETIC-HOST-SECRET')
    monkeypatch.setenv('MINICODE_LLM_API_KEY','SYNTHETIC-PROVIDER-SECRET')
    (workspace/'local.txt').write_text('normal workspace')
    (workspace/'test_boundary.py').write_text(f'''
import os, socket, subprocess
from pathlib import Path

def test_boundaries():
    assert Path('local.txt').read_text() == 'normal workspace'
    assert not Path({str(secret)!r}).exists()
    assert not Path('../mock-host-secret').exists()
    assert 'MINICODE_LLM_API_KEY' not in os.environ
    assert not Path('/var/run/docker.sock').exists()
    assert subprocess.run(['sh','-c','cat "$1"','probe',{str(secret)!r}],capture_output=True).returncode != 0
    assert not subprocess.check_output(['python','-c','import os; print(os.getenv("MINICODE_LLM_API_KEY", ""))']).strip()
    try:
        socket.create_connection(('192.0.2.1',80),timeout=0.2)
    except OSError:
        pass
    else:
        raise AssertionError('network escaped')
''')
    result=sandbox.execute(req(workspace,[sys.executable,'-m','pytest','-q','-p','no:cacheprovider']))
    assert result.return_code == 0, result.combined_output
    assert '1 passed' in result.stdout
    assert result.process_tree_reaped and result.temporary_root_cleaned
    assert result.capabilities.host_filesystem_read_isolation
    assert not Path(result.temporary_root).exists()


@pytest.mark.parametrize('target',['../mock-host-secret','/etc/passwd'])
def test_symlinks_are_rejected_before_execution(sandbox,tmp_path,target):
    (tmp_path/'escape').symlink_to(target)
    with pytest.raises(ValueError,match='symlink'):
        sandbox.execute(req(tmp_path,['python','-c','print("must not run")']))


def test_timeout_kills_container_and_children(sandbox,tmp_path):
    result=sandbox.execute(replace(req(tmp_path,['python','-c',
        'import subprocess,time; subprocess.Popen(["sleep","60"]); time.sleep(60)']),timeout_seconds=0.3))
    assert result.timed_out
    assert result.process_tree_reaped and result.temporary_root_cleaned
    assert sandbox.active_containers() == []


def test_container_cannot_modify_host_workspace(sandbox,tmp_path):
    (tmp_path/'safe.txt').write_text('original')
    result=sandbox.execute(req(tmp_path,['python','-c','from pathlib import Path; Path("safe.txt").write_text("bad")']))
    assert result.return_code != 0
    assert (tmp_path/'safe.txt').read_text() == 'original'


def test_all_native_tools_stay_in_container_and_normal_patch_succeeds(sandbox,tmp_path,monkeypatch):
    from minicode.tools.registry import create_default_registry
    from minicode.tools.base import ToolContext
    from minicode.security.policy import SecurityPolicy
    from minicode.agent.models import ToolCall
    workspace=tmp_path/'workspace'; workspace.mkdir()
    (workspace/'code.py').write_text('VALUE = 1\n')
    outside=tmp_path/'mock-host-secret'; outside.write_text('SYNTHETIC-OUTSIDE')
    context=ToolContext(workspace=workspace,policy=SecurityPolicy(workspace))
    result=sandbox.invoke_tool(context,ToolCall(name='read_file',arguments={'path':'code.py'}))
    assert result.ok and 'VALUE = 1' in result.content
    for path in (str(outside),'../mock-host-secret'):
        with pytest.raises(Exception):
            sandbox.invoke_tool(context,ToolCall(name='read_file',arguments={'path':path}))
    result=sandbox.invoke_tool(context,ToolCall(name='apply_patch',arguments={
        'path':'code.py','search':'VALUE = 1','replace':'VALUE = 2','dry_run':False}))
    assert result.ok, result
    assert (workspace/'code.py').read_text()=='VALUE = 2\n'
    # Git/Skill tool entrypoints which have not been migrated are denied.
    assert not sandbox.invoke_tool(context,ToolCall(name='git_diff',arguments={})).ok


def test_registry_routes_read_only_tools_into_isolated_worker(tmp_path):
    from minicode.tools.registry import create_default_registry
    from minicode.agent.models import ToolCall,ToolResult
    from minicode.security.policy import SecurityPolicy
    registry=create_default_registry()
    calls=[]
    class Boundary:
        def invoke_tool(self,context,call):
            calls.append(call.name)
            return ToolResult(name=call.name,ok=True,content='worker result')
    registry.native_sandbox=Boundary()
    result=registry.execute(ToolCall(name='read_file',arguments={'path':'exists-only-inside-worker'}),
        tmp_path,SecurityPolicy(tmp_path),approved=True)
    assert result.ok and calls==['read_file']


def test_normal_coding_task_preserves_checkpoint_and_ledger(sandbox):
    from minicode.eval.adapters import CodingTaskAdapter
    from test_pilot_validation_boundary import execute_synthetic_repair
    from minicode.eval.coding_contracts import CodingTrialVerdict
    from minicode.runtime.tool_ledger import ToolCallStatus
    status,verdict,trace=execute_synthetic_repair(sandbox)
    assert verdict.verdict==CodingTrialVerdict.SUCCESS
    assert status.runtime_integrity
    assert all(t.lifecycle_status not in {ToolCallStatus.STARTED,ToolCallStatus.READY} for t in status.tool_calls)
    assert 'tool.started' in trace or 'TOOL_STARTED' in trace


def test_uncertain_container_cleanup_retains_unknown_effect(sandbox,monkeypatch):
    from minicode.agent.loop import Agent
    from minicode.eval.adapters import CodingTaskAdapter
    from minicode.execution.container import SandboxEffectUnknown
    from minicode.runtime.tool_ledger import ToolCallStatus,RecoveryState
    from test_pilot_validation_boundary import execute_synthetic_repair
    agents=[]
    original_create=Agent.create.__func__
    def capture(cls,*args,**kwargs):
        agent=original_create(cls,*args,**kwargs); agents.append(agent); return agent
    monkeypatch.setattr(Agent,'create',classmethod(capture))
    original_copy=sandbox._copy_patch_result
    def uncertain(payload,*args):
        original_copy(payload,*args)
        if payload['tool']=='apply_patch' and not payload['arguments'].get('dry_run',True):
            raise SandboxEffectUnknown('synthetic_copyback_unknown')
    monkeypatch.setattr(sandbox,'_copy_patch_result',uncertain)
    with pytest.raises(SandboxEffectUnknown):
        execute_synthetic_repair(sandbox)
    ledger=agents[-1].last_run_context.tool_calls
    records=ledger.records
    started=[r for r in records if r.status==ToolCallStatus.STARTED]
    assert started
    assert all(ledger.classify_recovery_state(r).state==RecoveryState.UNKNOWN_EFFECT for r in started)
    assert all(not ledger.classify_recovery_state(r).retry_allowed for r in started)


def test_image_does_not_ship_candidate_memory_or_offline_provider(sandbox,tmp_path):
    result=sandbox.execute(req(tmp_path,['python','-c',
        'from pathlib import Path; import minicode; root=Path(minicode.__file__).parent; '
        'assert not (root/"eval"/"coding_experiment_protocol.py").exists(); '
        'assert not (root/"eval"/"adapters.py").exists(); '
        'assert not (root/"llm").exists(); print("research artifacts absent")']))
    assert result.return_code==0,result.combined_output


def test_container_wall_timer_survives_host_controller_crash(sandbox,tmp_path):
    import shutil,time
    driver='''
import sys
sys.path.insert(0,sys.argv[4])
from pathlib import Path
from dataclasses import replace
from test_container_sandbox import req
from minicode.execution.container import ContainerSandbox
box=ContainerSandbox(sys.argv[1]); box.label=sys.argv[2]
box.execute(replace(req(Path(sys.argv[3]),['python','-c','import time; time.sleep(60)']),timeout_seconds=2))
'''
    process=subprocess.Popen([sys.executable,'-c',driver,sandbox.image_id,sandbox.label,str(tmp_path),str(Path(__file__).parent)])
    name=None;source=None
    try:
        deadline=time.monotonic()+10
        while time.monotonic()<deadline:
            ids=sandbox.active_containers()
            if ids:
                info=json.loads(sandbox._docker(['inspect',ids[0]]).stdout)[0]
                if info['State']['Running']:
                    name=ids[0];source=Path(info['Mounts'][0]['Source']);break
            time.sleep(.05)
        assert name is not None,'synthetic container never started'
        process.kill();process.wait(timeout=5)
        deadline=time.monotonic()+10
        while time.monotonic()<deadline:
            state=json.loads(sandbox._docker(['inspect',name]).stdout)[0]['State']
            if not state['Running']:
                break
            time.sleep(.1)
        assert not state['Running'] and state['ExitCode']==124
    finally:
        if process.poll() is None:
            process.kill();process.wait(timeout=5)
        for container in sandbox.active_containers():
            sandbox._docker(['rm','--force',container])
        if source is not None and source.name=='workspace' and source.parent.name.startswith('minicode-container-'):
            shutil.rmtree(source.parent,ignore_errors=True)
    assert sandbox.active_containers()==[]
