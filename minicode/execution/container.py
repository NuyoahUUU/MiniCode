"""Opt-in container backend. No fallback to host execution is permitted.

The daemon is trusted infrastructure, not part of the Agent's tool environment.
Only a disposable, filtered copy of task files is mounted. Runtime journals,
provider configuration, Git state and the host HOME never enter the container.
"""
from __future__ import annotations

from dataclasses import replace
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from uuid import uuid4

from minicode.execution.models import (ExecutionBackendCapabilities, ExecutionPlan,
    ExecutionPolicy, ExecutionRequest, ExecutionResult, EnvironmentPolicy,
    NetworkPolicy, FilesystemPolicy, IsolationLevel, ResourceLimits)
from minicode.execution.sandbox import _BoundedCollector, _drain, TRUNCATION_MARKER, _bounded_text
from minicode.security.policy import SecurityPolicy
from minicode.security.redaction import Redactor


class SandboxEffectUnknown(RuntimeError):
    """Execution/copyback could have happened; retain TOOL_STARTED for recovery."""


class ContainerSandbox:
    backend_name = 'isolated_container'
    native_tools = frozenset({'read_file','list_files','grep_code','apply_patch'})

    def __init__(self,image_id: str,redactor=None):
        if not re.fullmatch(r'sha256:[0-9a-f]{64}',image_id):
            raise ValueError('immutable_image_id_required')
        self.image_id = image_id
        self.redactor = redactor or Redactor()
        self.docker = shutil.which('docker')
        if not self.docker:
            raise ValueError('container_runtime_unavailable')
        self.label = 'minicode.sandbox.owner=' + uuid4().hex

    def capabilities(self):
        # Describes this backend's enforced profile, not a probe result.
        # Live admission separately requires successful runtime probes.
        return ExecutionBackendCapabilities(True,True,True,True,True,True,True,
            True,True,True,False,True,True)

    def plan_for_tool(self,tool_name):
        policy = ExecutionPolicy(IsolationLevel.STRICT,EnvironmentPolicy.MINIMAL,
            NetworkPolicy.DENY,FilesystemPolicy.READ_ONLY_WORKSPACE)
        return ExecutionPlan(policy,policy,(),
            'Trusted daemon/image/kernel required; no protection against kernel/runtime vulnerabilities.')

    def _docker(self,args,*,timeout=15,check=True):
        return subprocess.run([self.docker,*args],capture_output=True,text=True,
            timeout=timeout,check=check)

    def active_containers(self):
        return self._docker(['ps','-aq','--filter','label='+self.label]).stdout.split()

    @staticmethod
    def _copy_workspace(workspace,destination):
        policy = SecurityPolicy(workspace)
        skipped = {'.git','.minicode','.venv','venv','__pycache__','.pytest_cache','build','dist'}
        count = total = 0
        for root,dirs,files in os.walk(workspace,followlinks=False):
            dirs[:] = [name for name in dirs if name not in skipped]
            for name in [*dirs,*files]:
                source = Path(root)/name
                if source.is_symlink():
                    raise ValueError('sandbox_workspace_symlink_rejected')
                relative = source.relative_to(workspace)
                if policy.is_sensitive_path(source):
                    if name in dirs:
                        dirs.remove(name)
                    continue
                target = destination/relative
                if source.is_dir():
                    target.mkdir(parents=True,exist_ok=True)
                    target.chmod(0o755)
                elif source.is_file():
                    count += 1; total += source.stat().st_size
                    if count>2000 or total>32*1024*1024:
                        raise ValueError('sandbox_workspace_size_exceeded')
                    target.parent.mkdir(parents=True,exist_ok=True)
                    shutil.copyfile(source,target)
                    target.chmod(0o666)
                else:
                    raise ValueError('sandbox_special_file_rejected')
        destination.chmod(0o755)

    def execute(self,request):
        return self._execute(request)

    def _execute(self,request,*,native_payload=None):
        workspace = request.workspace.resolve()
        cwd = request.cwd.resolve()
        relative = cwd.relative_to(workspace)
        argv = list(request.argv)
        if argv[0] == sys.executable or Path(argv[0]).name in {'python','python3'}:
            argv[0] = '/usr/local/bin/python'
        # No host absolute executable paths are transplanted into the image.
        elif Path(argv[0]).is_absolute():
            raise ValueError('sandbox_host_executable_rejected')
        started = time.monotonic()
        name = 'minicode-sandbox-'+uuid4().hex
        collector = _BoundedCollector(request.max_output_bytes)
        timed_out = False
        cleaned = False
        return_code = None
        with tempfile.TemporaryDirectory(prefix='minicode-container-') as temporary:
            # Parent only supports traversal; no host files are exposed by it.
            Path(temporary).chmod(0o755)
            snapshot = Path(temporary)/'workspace'; snapshot.mkdir()
            self._copy_workspace(workspace,snapshot)
            writable = native_payload is not None and native_payload['tool']=='apply_patch'
            if writable:
                snapshot.chmod(0o777)
                for root,dirs,_ in os.walk(snapshot):
                    for directory in dirs:
                        (Path(root)/directory).chmod(0o777)
            mount = f'type=bind,source={snapshot},target=/workspace' + ('' if writable else ',readonly')
            limits = request.resource_limits
            create = ['create','--pull=never','--name',name,'--label',self.label,
                '--label','minicode.sandbox.run_id='+request.run_id,
                '--label','minicode.sandbox.tool_call_id='+request.tool_call_id,
                '--network=none','--read-only','--user','65534:65534',
                '--cap-drop=ALL','--security-opt=no-new-privileges:true',
                '--pids-limit',str(min(limits.process_count,64)),
                '--memory',str(limits.memory_bytes),'--memory-swap',str(limits.memory_bytes),
                '--cpus','1','--ulimit',f'cpu={limits.cpu_seconds}:{limits.cpu_seconds}',
                '--ulimit',f'nofile={limits.open_files}:{limits.open_files}',
                '--ulimit',f'fsize={limits.file_size_bytes}:{limits.file_size_bytes}',
                '--ipc=private','--tmpfs','/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777',
                '--env','HOME=/tmp','--env','TMPDIR=/tmp','--env','PYTHONDONTWRITEBYTECODE=1',
                '--env','PYTHONNOUSERSITE=1','--env','PYTEST_DISABLE_PLUGIN_AUTOLOAD=1',
                '--workdir',str(Path('/workspace')/relative),'--mount',mount,
                '--entrypoint','/usr/local/bin/python',self.image_id,
                '-I','-m','minicode.execution.container_supervisor',str(request.timeout_seconds),*argv]
            process = None
            try:
                self._docker(create)
                # Inspect the actual daemon-side profile before it can execute.
                config = json.loads(self._docker(['inspect',name]).stdout)[0]
                host = config['HostConfig']
                mounts = config['Mounts']
                if not (host['NetworkMode']=='none' and host['ReadonlyRootfs']
                        and not host['Privileged'] and host['CapDrop']==['ALL']
                        and 'no-new-privileges:true' in host['SecurityOpt']
                        and host['Memory']==limits.memory_bytes and host['MemorySwap']==limits.memory_bytes
                        and host['NanoCpus']==1_000_000_000 and 0<host['PidsLimit']<=64
                        and not host['PidMode'] and host['IpcMode']=='private'
                        and not host.get('CapAdd') and not host.get('Devices')
                        and config['Config']['User']=='65534:65534'
                        and len(mounts)==1 and mounts[0]['Destination']=='/workspace'
                        and bool(mounts[0]['RW'])==writable):
                    raise ValueError('sandbox_actual_profile_mismatch')
                process = subprocess.Popen([self.docker,'start','--attach',name],
                    stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
                readers = [threading.Thread(target=_drain,args=(getattr(process,s),collector,s),daemon=True)
                           for s in ('stdout','stderr')]
                for reader in readers:
                    reader.start()
                try:
                    process.wait(timeout=max(0.001,request.timeout_seconds-(time.monotonic()-started)))
                except subprocess.TimeoutExpired:
                    timed_out = True
                    self._docker(['kill',name],check=False)
                    process.wait(timeout=10)
                state = json.loads(self._docker(['inspect',name]).stdout)[0]['State']
                return_code = state['ExitCode']
                timed_out = timed_out or return_code == 124
                for reader in readers:
                    reader.join(timeout=5)
                if state['Running'] or any(r.is_alive() for r in readers):
                    raise RuntimeError('sandbox_process_not_reaped')
                if native_payload is not None and not timed_out and return_code==0:
                    self._copy_patch_result(native_payload,snapshot,workspace,collector)
            finally:
                try:
                    self._docker(['rm','--force',name],check=False)
                    remaining = self._docker(['ps','-aq','--filter','name=^/'+name+'$']).stdout.strip()
                except Exception as exc:
                    raise SandboxEffectUnknown('sandbox_cleanup_unverified_unknown_effect') from exc
                cleaned = not remaining
                if process is not None and process.poll() is None:
                    process.kill(); process.wait(timeout=5)
                if not cleaned:
                    raise SandboxEffectUnknown('sandbox_cleanup_unverified_unknown_effect')
            out = self.redactor.redact_text(collector.value('stdout').decode('utf-8',errors='replace'))
            err = self.redactor.redact_text(collector.value('stderr').decode('utf-8',errors='replace'))
            stdout,stderr = str(out.sanitized),str(err.sanitized)
            combined = stdout+('\n'+stderr if stderr else '')
            if collector.truncated:
                combined = _bounded_text(combined,request.max_output_bytes,TRUNCATION_MARKER)
        return ExecutionResult(argv_summary=f'{Path(argv[0]).name} ({len(argv)-1} args)',
            return_code=return_code,stdout=stdout,stderr=stderr,combined_output=combined or '(no output)',
            timed_out=timed_out,output_truncated=collector.truncated,duration_seconds=time.monotonic()-started,
            termination_reason='timeout' if timed_out else 'completed',requested_isolation=request.requested_isolation,
            isolation_level=IsolationLevel.STRICT,backend_name=self.backend_name,capabilities=self.capabilities(),
            requested_policy=request.requested_policy,effective_policy=self.plan_for_tool(request.tool_name).effective_policy,
            unavailable_protections=(),remaining_risk=self.plan_for_tool(request.tool_name).remaining_risk,
            redaction_count=out.redaction_count+err.redaction_count,
            redaction_categories=tuple(sorted(set(out.categories)|set(err.categories))),
            process_tree_reaped=cleaned,temporary_root=temporary,temporary_root_cleaned=not Path(temporary).exists())

    @staticmethod
    def _copy_patch_result(payload,snapshot,workspace,collector):
        if payload['tool']!='apply_patch' or payload['arguments'].get('dry_run',True):
            return
        data = json.loads(collector.value('stdout'))
        if not data.get('ok') or not data.get('data',{}).get('applied'):
            return
        relative = Path(payload['arguments']['path'])
        if relative.is_absolute():
            relative = relative.relative_to(workspace)
        if '..' in relative.parts:
            raise ValueError('sandbox_patch_path_escape')
        target = SecurityPolicy(workspace).resolve_workspace_path(relative.as_posix())
        source = snapshot/relative
        if source.is_symlink() or not source.is_file():
            raise ValueError('sandbox_patch_result_invalid')
        # Synchronous copyback remains inside the existing TOOL_STARTED/terminal
        # boundary. A crash here remains UNKNOWN_EFFECT; never retry implicitly.
        try:
            target.write_bytes(source.read_bytes())
        except Exception as exc:
            raise SandboxEffectUnknown('sandbox_copyback_unknown_effect') from exc

    def invoke_tool(self,context,tool_call):
        from minicode.agent.models import ToolResult
        if tool_call.name not in self.native_tools:
            return ToolResult(name=tool_call.name,ok=False,content='sandbox_tool_not_supported',
                error='sandbox_tool_not_supported')
        payload = dict(tool=tool_call.name,arguments=tool_call.arguments)
        # Rewrite an approved absolute workspace path, without granting it any
        # additional authority. The worker re-applies SecurityPolicy.
        if 'path' in payload['arguments']:
            payload['arguments'] = dict(payload['arguments'])
            approved = context.policy.resolve_workspace_path(payload['arguments']['path'])
            payload['arguments']['path'] = approved.relative_to(context.workspace).as_posix()
        from minicode.runtime.budget import current_budget
        budget = current_budget()
        from minicode.runtime.model_resources import current_resources
        resources = current_resources()
        cap = resources.tool_timeout_seconds if resources is not None else 30
        timeout = min(cap,budget.remaining_seconds()) if budget is not None else cap
        request = ExecutionRequest(session_id=context.session_id or 's',run_id=context.run_id or 'r',
            tool_call_id=context.tool_call_id or 't',tool_name=tool_call.name,workspace=context.workspace,
            argv=('/usr/local/bin/python','-I','-m','minicode.execution.container_worker',json.dumps(payload)),
            cwd=context.workspace,timeout_seconds=timeout,max_output_bytes=1024*1024,
            environment_policy=EnvironmentPolicy.MINIMAL,network_policy=NetworkPolicy.DENY,
            filesystem_policy=FilesystemPolicy.READ_ONLY_WORKSPACE,requested_isolation=IsolationLevel.STRICT,
            resource_limits=ResourceLimits(process_count=32),arguments_hash='0'*64)
        result = self._execute(request,native_payload=payload)
        if result.return_code or result.timed_out or result.output_truncated:
            return ToolResult(name=tool_call.name,ok=False,content='sandbox_native_tool_failed',error='sandbox_native_tool_failed')
        return ToolResult.model_validate_json(result.stdout)
