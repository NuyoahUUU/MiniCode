from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path

from minicode.collaboration.coordinator import CollaborationCoordinator
from minicode.context.artifact_store import ArtifactStore
from minicode.context.builder import ContextBuilder
from minicode.context.compressor import ContextCompressor
from minicode.llm.base import BaseLLM
from minicode.llm.config import LLMSettings
from minicode.llm.factory import create_llm
from minicode.memory.extractor import MemoryExtractor
from minicode.memory.store import MemoryStore, SQLiteStore
from minicode.persistence import (
    SecurityAuditPersistence,
    SkillMetadataPersistence,
    TracePersistence,
)
from minicode.runtime.commands import SlashCommandRegistry
from minicode.runtime.checkpoints import SQLiteCheckpointStore
from minicode.runtime.run_lease import RunLeaseManager
from minicode.runtime.config import ProjectConfig, ProjectConfigLoader
from minicode.runtime.hooks import HookManager
from minicode.runtime.models import RuntimeSessionState
from minicode.runtime.permissions import PermissionBroker
from minicode.security.policy import SecurityPolicy
from minicode.skills.registry import SkillRegistry
from minicode.skills.router import SkillRouter
from minicode.tools.registry import ToolRegistry, create_default_registry
from minicode.trace.logger import JSONLTraceLogger
from minicode.agent.state import new_session_id
from minicode.execution.sandbox import HardenedSubprocessSandbox
from minicode.execution.gateway import AuthorizedExecutionGateway
from minicode.security.approval import ApprovalBroker
from minicode.security.redaction import Redactor


@dataclass
class RuntimeSession:
    """Owns one workspace-scoped MiniCode runtime lifecycle."""

    session_id: str
    workspace: Path
    config: ProjectConfig
    registry: ToolRegistry
    llm: BaseLLM
    llm_settings: LLMSettings
    policy: SecurityPolicy
    context_builder: ContextBuilder
    trace: JSONLTraceLogger
    store: SQLiteStore
    trace_persistence: TracePersistence
    skill_metadata_persistence: SkillMetadataPersistence
    security_audit_persistence: SecurityAuditPersistence
    skill_registry: SkillRegistry
    skill_router: SkillRouter
    artifact_store: ArtifactStore
    context_compressor: ContextCompressor
    memory_store: MemoryStore
    memory_extractor: MemoryExtractor
    collaboration_coordinator: CollaborationCoordinator
    command_registry: SlashCommandRegistry
    hooks: HookManager
    permission_broker: PermissionBroker
    redactor: Redactor
    execution_sandbox: HardenedSubprocessSandbox
    approval_broker: ApprovalBroker
    execution_gateway: AuthorizedExecutionGateway
    checkpoint_store: SQLiteCheckpointStore
    run_lease_manager: RunLeaseManager

    @classmethod
    def create(
        cls,
        workspace: Path,
        *,
        llm_override: BaseLLM | None = None,
    ) -> "RuntimeSession":
        resolved_workspace = workspace.expanduser().resolve()
        resolved_workspace.mkdir(parents=True, exist_ok=True)

        redactor = Redactor()
        execution_sandbox = HardenedSubprocessSandbox(redactor)
        approval_broker = ApprovalBroker()
        execution_gateway = AuthorizedExecutionGateway(
            approval_broker,
            execution_sandbox,
        )
        store = SQLiteStore(resolved_workspace, redactor=redactor)
        store.initialize()
        checkpoint_store = SQLiteCheckpointStore(
            store.db_path,
            redactor=redactor,
        )
        skill_registry = SkillRegistry(resolved_workspace)
        skills = skill_registry.list_skills()
        skill_metadata_persistence = store.skill_metadata_persistence
        skill_metadata_persistence.sync_skill_metadata(skills)

        artifact_store = ArtifactStore(
            resolved_workspace,
            store.artifact_persistence,
            redactor=redactor,
        )
        config = ProjectConfigLoader().load(resolved_workspace)
        llm_settings = LLMSettings.load(resolved_workspace)
        session_id = new_session_id()
        trace = JSONLTraceLogger.create(
            resolved_workspace,
            session_id=session_id,
            redactor=redactor,
        )
        return cls(
            session_id=session_id,
            workspace=resolved_workspace,
            config=config,
            registry=create_default_registry(
                execution_gateway=execution_gateway,
                redactor=redactor,
            ),
            llm=(
                llm_override
                if llm_override is not None
                else create_llm(llm_settings)
            ),
            llm_settings=llm_settings,
            policy=SecurityPolicy(resolved_workspace),
            context_builder=ContextBuilder(resolved_workspace),
            trace=trace,
            store=store,
            trace_persistence=store.trace_persistence,
            skill_metadata_persistence=skill_metadata_persistence,
            security_audit_persistence=store.security_audit_persistence,
            skill_registry=skill_registry,
            skill_router=SkillRouter(skill_registry),
            artifact_store=artifact_store,
            context_compressor=ContextCompressor(artifact_store),
            memory_store=MemoryStore(store),
            memory_extractor=MemoryExtractor(),
            collaboration_coordinator=CollaborationCoordinator(),
            command_registry=SlashCommandRegistry(),
            hooks=HookManager.create(resolved_workspace),
            permission_broker=PermissionBroker(
                store.security_audit_persistence,
                trace,
            ),
            redactor=redactor,
            execution_sandbox=execution_sandbox,
            approval_broker=approval_broker,
            execution_gateway=execution_gateway,
            checkpoint_store=checkpoint_store,
            run_lease_manager=RunLeaseManager(resolved_workspace),
        )

    def state(self) -> RuntimeSessionState:
        return RuntimeSessionState(
            session_id=self.session_id,
            workspace=str(self.workspace),
            project_name=self.config.project_name,
            config_files=self.config.config_files,
            has_project_instructions=bool(self.config.project_instructions),
            slash_commands=[command.name for command in self.command_registry.list_commands()],
            hooks=[hook.name for hook in self.hooks.list_hooks()],
            llm_enabled=self.llm_settings.enabled,
            llm_provider=self.llm.provider_name,
            llm_model=self.llm.model_name,
            llm_fallback=self.llm_settings.fallback,
        )
