"""FastAPI application for the Cloud-Native Agent Platform Console."""

import hashlib
import json
import os
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

import httpx
from agent_core.execution_evidence import (
    AppendDisposition,
    AppendResult,
    AuthorizedEvidenceScope,
    AuthorizedReference,
    EvidenceDigestConflict,
    ExecutionEvidenceRecord,
    ReferenceType,
    ReferenceVisibility,
    SQLiteExecutionEvidenceRepository,
)
from agent_core.execution_evidence import (
    AuthorizationDecision as EvidenceAuthorizationDecision,
)
from agent_core.interface_spine.v0_2 import InternalExecutionEnvelope, SourceTaskRef
from agent_core.representation.v0_2 import (
    AgentDefinitionRef,
    DesiredRuntimeBinding,
    EffectiveRuntimeBinding,
    RuntimeBinding,
    SelectedInstanceEvidence,
    mint_agent_instance_id,
    mint_platform_execution_identity,
)
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from kubernetes.client.exceptions import ApiException
from pydantic import BaseModel, ValidationError

from agent_console import (
    knowledge_api,
    runtime_profile_api,
    skill_mcp_api,
    workflow_definition_api,
)
from agent_console.agent_binding_validation import BindingResolution
from agent_console.agent_definition_postgres import PostgresAgentDefinitionRepository
from agent_console.agent_definition_repository import AgentDefinitionRepositoryError
from agent_console.agent_definition_schemas import (
    CreateAgentDefinition,
    EditAgentDefinition,
    LifecycleCommand,
    PublishCommand,
    ReviewCommand,
    VersionCommand,
)
from agent_console.agent_definition_service import (
    AgentDefinitionFailure,
    AgentDefinitionService,
)
from agent_console.business_problem_api import router as business_problem_router
from agent_console.digital_employee_api import router as digital_employee_router
from agent_console.digital_employee_bootstrap import (
    DigitalEmployeeProductAssembly,
    complete_digital_employee_assembly,
    migrate_execution_authority,
    migrate_workflow_controls,
)
from agent_console.execution_domain import ExecutionPersistenceError
from agent_console.execution_postgres import PostgresExecutionAuthorityRepository
from agent_console.governed_execution import GovernedExecutionApplication
from agent_console.governed_execution_api import router as governed_execution_router
from agent_console.governed_execution_authorization import (
    GovernedAuthorizationError,
    GovernedExecutionAuthority,
)
from agent_console.governed_execution_ownership import (
    SupervisedRecoveryGuard,
    execution_database_fingerprint,
)
from agent_console.intervention_feedback import (
    CaptureDenied,
    CaptureNotFound,
    CaptureUnavailable,
    InterventionFeedbackFailure,
    InterventionFeedbackService,
    TrustedCapturePrincipal,
    TrustedInterventionTarget,
)
from agent_console.intervention_feedback_schemas import (
    InterventionCaptureCommand,
    InterventionFeedbackError,
    InterventionFeedbackResponse,
    InterventionLifecycleCommand,
    OutcomeFeedbackCommand,
)
from agent_console.knowledge_api import get_knowledge_service
from agent_console.knowledge_api import router as knowledge_router
from agent_console.live_journey import (
    LiveJourneyCoordinator,
    TrustedJourneyPrincipal,
)
from agent_console.live_journey import (
    LiveJourneyError as JourneyServiceError,
)
from agent_console.live_journey_schemas import (
    ApprovalRequest as JourneyApprovalRequest,
)
from agent_console.live_journey_schemas import (
    CorrectionRequest,
    LiveJourneyError,
    LiveJourneyResponse,
    RerunRequest,
)
from agent_console.live_journey_stream import (
    JourneyResumeUnavailable,
    JourneyStreamFailure,
    JourneyStreamScope,
    format_sse,
)
from agent_console.live_journey_stream_schemas import (
    JourneyEventEnvelope,
    JourneyEventPayload,
)
from agent_console.native_dispatch_application import NativeDispatchApplication
from agent_console.persistence_bootstrap import (
    BootstrapStep,
    activate_in_order,
    migration_recorded,
    prepare_in_parallel,
)
from agent_console.preview_schemas import PreviewError, PreviewResponse
from agent_console.preview_service import (
    PreviewService,
    PreviewServiceError,
    TrustedPreviewPrincipal,
)
from agent_console.problems import (
    ProblemPlanningError,
    ProblemPlanningService,
)
from agent_console.problems import (
    TrustedPrincipal as ProblemPrincipal,
)
from agent_console.repository import (
    KubernetesWorkflowRepository,
    WorkflowRepository,
)
from agent_console.resource_catalog_api import router as resource_catalog_router
from agent_console.resource_use_domain import canonical_digest as resource_digest
from agent_console.runtime_profile_api import (
    binding_resolver as runtime_binding_resolver,
)
from agent_console.runtime_profile_api import router as runtime_profile_router
from agent_console.schemas import (
    WorkflowExecutionDetail,
    WorkflowRunList,
)
from agent_console.service import WorkflowService
from agent_console.skill_executor import (
    HttpReadOnlySkillExecutor,
    SkillExecutorRegistry,
)
from agent_console.skill_invocation_application import FixedReadOnlyPolicyAuthority
from agent_console.skill_invocation_composition import (
    SkillInvocationComposition,
    compose_governed_skill_invocation,
)
from agent_console.skill_invocation_domain import SideEffectClass, SideEffectPolicy
from agent_console.skill_mcp_api import get_skill_mcp_service
from agent_console.skill_mcp_api import router as skill_mcp_router
from agent_console.supplier_quality_demo import (
    SupplierQualityDemoFailure,
    SupplierQualityDemoService,
)
from agent_console.supplier_quality_demo_schemas import (
    SupplierQualityDemoError,
    SupplierQualityDemoResetRequest,
    SupplierQualityDemoResetResponse,
    SupplierQualityDemoStartRequest,
    SupplierQualityDemoStartResponse,
)
from agent_console.workflow_control_domain import WorkflowControlError
from agent_console.workflow_control_postgres import PostgresWorkflowControlRepository
from agent_console.workflow_definition_api import (
    binding_resolver as workflow_binding_resolver,
)
from agent_console.workflow_definition_api import router as workflow_definition_router

_MIGRATIONS = Path(__file__).parents[2] / "migrations"


def _prepare_agent_definition_repository():
    database_url = os.environ.get("AGENT_DEFINITION_DATABASE_URL", "")
    if not database_url:
        return None
    return PostgresAgentDefinitionRepository(
        database_url,
        migration_path=_MIGRATIONS / "0001_agent_definition_lifecycle.sql",
        governed_bindings_migration_path=_MIGRATIONS
        / "0006_agent_governed_bindings.sql",
        min_pool_size=int(os.environ.get("AGENT_DEFINITION_DB_POOL_MIN", "1")),
        max_pool_size=int(os.environ.get("AGENT_DEFINITION_DB_POOL_MAX", "4")),
        timeout=float(os.environ.get("AGENT_DEFINITION_DB_TIMEOUT_SECONDS", "5")),
    )


def _prepare_digital_employee_persistence():
    database_url = os.environ.get("EXECUTION_DATABASE_URL", "")
    if not database_url:
        return None
    minimum = int(os.environ.get("EXECUTION_DB_POOL_MIN", "1"))
    maximum = int(os.environ.get("EXECUTION_DB_POOL_MAX", "4"))
    timeout = float(os.environ.get("EXECUTION_DB_TIMEOUT_SECONDS", "5"))
    steps = (
        BootstrapStep(
            "authority",
            lambda: PostgresExecutionAuthorityRepository(
                database_url,
                migration_path=_MIGRATIONS / "0008_execution_runtime_authority.sql",
                min_pool_size=minimum,
                max_pool_size=maximum,
                timeout=timeout,
            ),
            lambda _prepared: None,
        ),
        BootstrapStep(
            "control_9",
            lambda: PostgresWorkflowControlRepository(
                database_url,
                migration_path=_MIGRATIONS / "0009_workflow_control_persistence.sql",
                min_pool_size=minimum,
                max_pool_size=maximum,
                timeout=timeout,
            ),
            lambda _prepared: None,
        ),
        BootstrapStep(
            "control_10",
            lambda: PostgresWorkflowControlRepository(
                database_url,
                migration_path=_MIGRATIONS / "0010_workflow_control_uow_extension.sql",
                min_pool_size=minimum,
                max_pool_size=maximum,
                timeout=timeout,
            ),
            lambda _prepared: None,
        ),
    )
    prepared = prepare_in_parallel(steps)
    return prepared["authority"], (
        prepared["control_9"],
        prepared["control_10"],
    )


_PREPARATION_STEPS = (
    BootstrapStep("knowledge", knowledge_api.prepare, knowledge_api.activate),
    BootstrapStep(
        "runtime_profile", runtime_profile_api.prepare, runtime_profile_api.activate
    ),
    BootstrapStep("skill_mcp", skill_mcp_api.prepare, skill_mcp_api.activate),
    BootstrapStep(
        "workflow_definition",
        workflow_definition_api.prepare,
        workflow_definition_api.activate,
    ),
)
_PREPARE_ONLY_STEPS = (
    BootstrapStep(
        "agent_definition",
        _prepare_agent_definition_repository,
        lambda _prepared: None,
    ),
    BootstrapStep(
        "digital_employee",
        _prepare_digital_employee_persistence,
        lambda _prepared: None,
    ),
)
_prepared_persistence = prepare_in_parallel((*_PREPARATION_STEPS, *_PREPARE_ONLY_STEPS))


def _activate_runtime_workflow(prepared) -> None:
    runtime, workflow = prepared
    runtime_profile_api.activate(runtime)
    workflow_definition_api.activate_shared(workflow)


def _activate_execution_base(prepared) -> None:
    if prepared is not None:
        authority, _controls = prepared
        migrate_execution_authority(
            authority,
            already_recorded=migration_recorded(authority, "execution_authority", 8),
        )
        authority.migrate_native_dispatch(
            _MIGRATIONS / "0022_native_execution_dispatch.sql"
        )


_FIRST_MIGRATION_WAVE = (
    BootstrapStep("knowledge", lambda: None, knowledge_api.activate),
    BootstrapStep("runtime_workflow", lambda: None, _activate_runtime_workflow),
)
_first_wave_prepared = {
    "knowledge": _prepared_persistence["knowledge"],
    "runtime_workflow": (
        _prepared_persistence["runtime_profile"],
        _prepared_persistence["workflow_definition"],
    ),
    "agent_pending": _prepared_persistence["agent_definition"],
    "execution_pending": _prepared_persistence["digital_employee"],
}
activate_in_order(
    (BootstrapStep("digital_employee", lambda: None, _activate_execution_base),),
    _prepared_persistence,
)
activate_in_order(_FIRST_MIGRATION_WAVE, _first_wave_prepared)

app = FastAPI(
    title="Cloud-Native Agent Platform Console",
    version="0.1.0",
)
app.include_router(skill_mcp_router)
app.include_router(knowledge_router)
app.include_router(runtime_profile_router)
app.include_router(workflow_definition_router)
app.include_router(resource_catalog_router)
app.include_router(digital_employee_router)
app.include_router(governed_execution_router)

app.include_router(business_problem_router)


class _SupplierQualityExecutionEvidence:
    """Process-local adapter for the existing append-only Evidence port."""

    def __init__(self, clock: Callable[[], datetime]) -> None:
        self._clock = clock
        self._records: dict[str, ExecutionEvidenceRecord] = {}
        self._sequence = 0
        self.references: tuple[AuthorizedReference, ...] = ()

    def append(self, record: ExecutionEvidenceRecord) -> AppendResult:
        decorated = replace(record, references=self.references)
        existing = self._records.get(decorated.evidence_record_id)
        if existing is not None:
            if existing.payload_digest != decorated.payload_digest:
                raise EvidenceDigestConflict("EVIDENCE_DIGEST_CONFLICT")
            return AppendResult(AppendDisposition.REPLAYED, existing)
        self._sequence += 1
        stored = decorated.with_repository_metadata(
            storage_sequence=self._sequence,
            recorded_at=self._clock().isoformat().replace("+00:00", "Z"),
        )
        self._records[stored.evidence_record_id] = stored
        return AppendResult(AppendDisposition.APPENDED, stored)

    def high_water_mark(self, scope: AuthorizedEvidenceScope) -> int:
        return max(
            (
                item.storage_sequence or 0
                for item in self._records.values()
                if item.namespace == scope.namespace
                and item.security_domain == scope.security_domain
            ),
            default=0,
        )

    def read_execution(
        self,
        scope: AuthorizedEvidenceScope,
        platform_execution_identity: str,
        *,
        through_high_water_mark: int,
    ) -> tuple[ExecutionEvidenceRecord, ...]:
        return tuple(
            sorted(
                (
                    item
                    for item in self._records.values()
                    if item.namespace == scope.namespace
                    and item.security_domain == scope.security_domain
                    and item.platform_execution_identity == platform_execution_identity
                    and (item.storage_sequence or 0) <= through_high_water_mark
                ),
                key=lambda item: item.storage_sequence or 0,
            )
        )

    def read_subject(
        self,
        scope: AuthorizedEvidenceScope,
        workflow_identity: str,
        task_identity: str,
        *,
        through_high_water_mark: int,
    ) -> tuple[ExecutionEvidenceRecord, ...]:
        return tuple(
            item
            for item in self._records.values()
            if item.namespace == scope.namespace
            and item.security_domain == scope.security_domain
            and item.workflow_identity == workflow_identity
            and item.task_identity == task_identity
            and (item.storage_sequence or 0) <= through_high_water_mark
        )

    @property
    def records(self) -> tuple[ExecutionEvidenceRecord, ...]:
        return tuple(
            sorted(self._records.values(), key=lambda item: item.storage_sequence or 0)
        )


class _SupplierQualityExecutionAuthority:
    """Composition-root access to frozen Core identity and Evidence contracts."""

    def __init__(
        self,
        clock: Callable[[], datetime],
        opaque_id: Callable[[], str],
    ) -> None:
        self._clock = clock
        self._opaque_id = opaque_id
        self.evidence_repository = _SupplierQualityExecutionEvidence(clock)

    @staticmethod
    def scope(namespace: str, security_domain: str) -> AuthorizedEvidenceScope:
        return AuthorizedEvidenceScope(namespace, security_domain)

    def attach_knowledge_references(
        self,
        *,
        namespace: str,
        security_domain: str,
        evidence_id: str,
        citation_ids: tuple[str, ...],
    ) -> None:
        reference_kwargs: dict[str, Any] = {
            "namespace": namespace,
            "security_domain": security_domain,
            "authorization_decision": EvidenceAuthorizationDecision.ALLOW,
            "reason_code": "KNOWLEDGE_REFERENCE_ALLOWED",
            "visibility": ReferenceVisibility.BOTH,
            "source_identity": "knowledge-retrieval",
            "provenance": "live-execution",
        }
        self.evidence_repository.references = (
            AuthorizedReference(
                reference_identity=evidence_id,
                reference_type=ReferenceType.EVIDENCE,
                **reference_kwargs,
            ),
            *(
                AuthorizedReference(
                    reference_identity=citation_id,
                    reference_type=ReferenceType.CITATION,
                    **reference_kwargs,
                )
                for citation_id in citation_ids
            ),
        )

    def create_envelope(
        self,
        *,
        namespace: str,
        definition_id: str,
        task_id: str,
        binding_id: str,
        provider_ref: str,
        runtime_mode: str,
        package_ref: str,
        selection_reason: str,
        configuration: Mapping[str, str],
    ) -> InternalExecutionEnvelope:
        instance_id = mint_agent_instance_id(lambda: f"instance:{self._opaque_id()}")
        execution_identity = mint_platform_execution_identity(
            lambda: f"execution:{self._opaque_id()}"
        )
        definition_ref = AgentDefinitionRef(namespace, definition_id)
        binding = RuntimeBinding(
            binding_id=binding_id,
            provider_ref=provider_ref,
            mode=runtime_mode,
            package_ref=package_ref,
            configuration=configuration,
        )
        return InternalExecutionEnvelope(
            definition_ref=definition_ref,
            selected_instance_id=instance_id,
            execution_identity=execution_identity,
            desired_runtime_binding=DesiredRuntimeBinding(binding),
            effective_runtime_binding=EffectiveRuntimeBinding(
                binding, resolved_at=self._clock()
            ),
            selection_evidence=SelectedInstanceEvidence(
                definition_ref=definition_ref,
                instance_id=instance_id,
                authority="published-role-matching",
                reason=selection_reason,
                selected_at=self._clock(),
            ),
            source_task_ref=SourceTaskRef(namespace, task_id),
        )


def _create_supplier_quality_execution_authority(
    clock: Callable[[], datetime],
    opaque_id: Callable[[], str],
) -> _SupplierQualityExecutionAuthority:
    return _SupplierQualityExecutionAuthority(clock, opaque_id)


def get_repository() -> WorkflowRepository:
    """Provide the production Workflow repository."""
    return KubernetesWorkflowRepository()


RepositoryDependency = Annotated[
    WorkflowRepository,
    Depends(get_repository),
]


def get_workflow_service(
    repository: RepositoryDependency,
) -> WorkflowService:
    """Provide the Workflow application service."""
    return WorkflowService(repository)


WorkflowServiceDependency = Annotated[
    WorkflowService,
    Depends(get_workflow_service),
]


def get_preview_principal() -> TrustedPreviewPrincipal:
    """Resolve preview authority from trusted server configuration only."""
    principal = os.environ.get("AGENT_CONSOLE_PREVIEW_PRINCIPAL", "")
    namespace = os.environ.get("AGENT_CONSOLE_PREVIEW_NAMESPACE", "")
    security_domain = os.environ.get("AGENT_CONSOLE_PREVIEW_SECURITY_DOMAIN", "")
    return TrustedPreviewPrincipal(
        principal_id=principal,
        namespace=namespace,
        security_domain=security_domain,
        authorized=bool(principal and namespace and security_domain),
    )


def get_preview_service(repository: RepositoryDependency) -> PreviewService:
    location = os.environ.get("AGENT_EXECUTION_EVIDENCE_DB")
    evidence = SQLiteExecutionEvidenceRepository(Path(location)) if location else None
    return PreviewService(repository, evidence)


PreviewPrincipalDependency = Annotated[
    TrustedPreviewPrincipal, Depends(get_preview_principal)
]
PreviewServiceDependency = Annotated[PreviewService, Depends(get_preview_service)]


_live_journey_service = LiveJourneyCoordinator()
_supplier_quality_root = os.environ.get("AGENT_CONSOLE_SUPPLIER_QUALITY_ROOT")
_supplier_quality_demo_service = SupplierQualityDemoService(
    materialized_root=(
        None if not _supplier_quality_root else Path(_supplier_quality_root)
    ),
    live_journeys=_live_journey_service,
    execution_authority_factory=_create_supplier_quality_execution_authority,
)
_agent_definition_service: AgentDefinitionService | None = None
_agent_definition_startup_error: str | None = None
_digital_employee_assembly: DigitalEmployeeProductAssembly | None = None
_digital_employee_startup_error: str | None = None
_native_dispatch_application: NativeDispatchApplication | None = None
_governed_execution_application: GovernedExecutionApplication | None = None
_governed_execution_startup_error: str | None = None
_governed_execution_authority: GovernedExecutionAuthority | None = None
_skill_invocation_composition: SkillInvocationComposition | None = None
_governed_execution_supervision = SupervisedRecoveryGuard.from_environment()


class _WorkbenchBindingResolver:
    """Compose domain-owned exact binding reads without becoming authority."""

    def resolve(self, scope, kind, resource_id):
        if kind in {"skill", "mcp"}:
            return self._skill_mcp(scope, kind, resource_id)
        if kind == "knowledge":
            return self._knowledge(scope, resource_id)
        if kind == "workflow":
            return workflow_binding_resolver.resolve(scope, kind, resource_id)
        if kind == "runtime-profile":
            return runtime_binding_resolver.resolve(scope, kind, resource_id)
        return None

    @staticmethod
    def _published(record):
        revision_id = record.get("publishedRevisionId")
        return next(
            (
                revision
                for revision in record.get("revisions", [])
                if revision.get("revisionId") == revision_id
            ),
            None,
        )

    def _skill_mcp(self, scope, kind, resource_id):
        try:
            service = get_skill_mcp_service()
            record = service.repository.get(
                service.scope(scope.namespace, scope.security_domain), kind, resource_id
            )
        except Exception:
            return None
        revision = self._published(record)
        if revision is None:
            return None
        selections = record.get("toolSelections", []) if kind == "mcp" else []
        return BindingResolution(
            resource_id=record["resourceId"],
            revision_id=revision["revisionId"],
            digest=revision["digest"],
            published=revision.get("state") == "PUBLISHED",
            enabled=record.get("enabled", True) and not record.get("archived", False),
            deprecated=record.get("lifecycleState") == "DEPRECATED",
            compatible=record.get("compatible", True),
            tools=tuple(
                sorted(
                    {
                        tool
                        for selection in selections
                        for tool in selection.get("toolNames", [])
                    }
                )
            ),
            snapshots=tuple(
                snapshot.get("snapshotId")
                for snapshot in record.get("discoverySnapshots", [])
                if snapshot.get("snapshotId")
            ),
        )

    def _knowledge(self, scope, resource_id):
        try:
            service = get_knowledge_service()
            record = service.repository.get(
                service.scope(scope.namespace, scope.security_domain), resource_id
            )
        except Exception:
            return None
        revision = self._published(record)
        if revision is None:
            return None
        snapshot_id = record.get("activeIndexSnapshotId")
        return BindingResolution(
            resource_id=record["knowledgeId"],
            revision_id=revision["revisionId"],
            digest=revision["digest"],
            published=revision.get("state") == "PUBLISHED",
            enabled=record.get("enabled", True) and not record.get("archived", False),
            deprecated=record.get("lifecycleState") == "DEPRECATED",
            compatible=record.get("compatible", True),
            snapshots=(snapshot_id,) if snapshot_id else (),
        )


def _activate_agent_definitions(repository) -> None:
    global _agent_definition_service, _agent_definition_startup_error
    if repository is None:
        _agent_definition_startup_error = "AGENT_DEFINITION_STORAGE_UNAVAILABLE"
        return
    if migration_recorded(repository, "agent_definition", 1) and migration_recorded(
        repository, "agent_definition", 6
    ):
        repository.compatibility()
    else:
        repository.migrate()
    _agent_definition_service = AgentDefinitionService(
        repository, binding_resolver=_WorkbenchBindingResolver()
    )
    _agent_definition_startup_error = None


def _configure_agent_definitions() -> None:
    global _agent_definition_service, _agent_definition_startup_error
    try:
        _activate_agent_definitions(_prepare_agent_definition_repository())
    except (AgentDefinitionRepositoryError, ValueError):
        _agent_definition_service = None
        _agent_definition_startup_error = "AGENT_DEFINITION_STORAGE_UNAVAILABLE"


def _activate_digital_employees(prepared) -> None:
    global _digital_employee_assembly, _digital_employee_startup_error
    global _native_dispatch_application
    if prepared is None or _agent_definition_service is None:
        _digital_employee_assembly = None
        _native_dispatch_application = None
        _digital_employee_startup_error = "DIGITAL_EMPLOYEE_STORAGE_UNAVAILABLE"
        return
    authority, _controls = prepared
    _digital_employee_assembly = complete_digital_employee_assembly(
        _agent_definition_service,
        authority,
        migration_path=_MIGRATIONS / "0008_execution_runtime_authority.sql",
        already_recorded=migration_recorded(
            authority, "digital_employee_definition", 14
        ),
    )
    _native_dispatch_application = NativeDispatchApplication(authority)
    _digital_employee_startup_error = None


def _activate_workflow_controls(prepared) -> None:
    if prepared is not None:
        _authority, controls = prepared
        migrate_workflow_controls(
            controls,
            recorded_versions=frozenset(
                version
                for version, control in zip((9, 10), controls, strict=True)
                if migration_recorded(control, "execution_authority", version)
            ),
        )


_SECOND_MIGRATION_WAVE = (
    BootstrapStep("skill_mcp", lambda: None, skill_mcp_api.activate),
    BootstrapStep("workflow_controls", lambda: None, _activate_workflow_controls),
)
_second_wave_prepared = {
    "skill_mcp": _prepared_persistence["skill_mcp"],
    "workflow_controls": _prepared_persistence["digital_employee"],
    "knowledge_active": _prepared_persistence["knowledge"],
    "runtime_active": _prepared_persistence["runtime_profile"],
    "workflow_active": _prepared_persistence["workflow_definition"],
    "agent_pending": _prepared_persistence["agent_definition"],
}
activate_in_order(_SECOND_MIGRATION_WAVE, _second_wave_prepared)
activate_in_order(
    (BootstrapStep("agent_definition", lambda: None, _activate_agent_definitions),),
    _prepared_persistence,
)
activate_in_order(
    (BootstrapStep("digital_employee", lambda: None, _activate_digital_employees),),
    _prepared_persistence,
)


def _configure_digital_employees() -> None:
    global _digital_employee_assembly, _digital_employee_startup_error
    global _native_dispatch_application
    database_url = os.environ.get("EXECUTION_DATABASE_URL", "")
    if not database_url or _agent_definition_service is None:
        _digital_employee_assembly = None
        _native_dispatch_application = None
        _digital_employee_startup_error = "DIGITAL_EMPLOYEE_STORAGE_UNAVAILABLE"
        return
    try:
        prepared = _prepare_digital_employee_persistence()
        _activate_execution_base(prepared)
        _activate_workflow_controls(prepared)
        _activate_digital_employees(prepared)
    except (ExecutionPersistenceError, WorkflowControlError, ValueError):
        _digital_employee_assembly = None
        _native_dispatch_application = None
        _digital_employee_startup_error = "DIGITAL_EMPLOYEE_STORAGE_UNAVAILABLE"


def _configure_governed_execution() -> None:
    global _governed_execution_application, _governed_execution_startup_error
    global _governed_execution_authority, _skill_invocation_composition
    database_url = os.environ.get("EXECUTION_DATABASE_URL", "")
    endpoint = os.environ.get("SKILL_EXECUTOR_ENDPOINT", "")
    authority_file = os.environ.get("GOVERNED_EXECUTION_AUTHORITY_FILE", "")
    if not database_url or not _governed_execution_supervision.allows(database_url):
        _governed_execution_application = None
        _governed_execution_authority = None
        _governed_execution_startup_error = "GOVERNED_EXECUTION_SUPERVISION_REQUIRED"
        return
    if not authority_file:
        _governed_execution_application = None
        _governed_execution_authority = None
        _governed_execution_startup_error = "GOVERNED_AUTHORITY_UNAVAILABLE"
        return
    if not database_url or not endpoint or _digital_employee_assembly is None:
        _governed_execution_application = None
        _governed_execution_authority = None
        _governed_execution_startup_error = "GOVERNED_EXECUTION_STORAGE_UNAVAILABLE"
        return
    try:
        governed_authority = GovernedExecutionAuthority.from_file(authority_file)
    except GovernedAuthorizationError:
        _governed_execution_application = None
        _governed_execution_authority = None
        _governed_execution_startup_error = "GOVERNED_AUTHORITY_UNAVAILABLE"
        return
    try:
        executor = HttpReadOnlySkillExecutor(
            executor_id=os.environ.get(
                "SKILL_EXECUTOR_ID", "supplier-quality-readonly"
            ),
            executor_revision=os.environ.get("SKILL_EXECUTOR_REVISION", "1.0.0"),
            endpoint=endpoint,
        )
        policy_semantic = {
            "policyId": os.environ.get(
                "SKILL_SIDE_EFFECT_POLICY_ID", "skill-readonly-policy"
            ),
            "policyRevision": os.environ.get("SKILL_SIDE_EFFECT_POLICY_REVISION", "1"),
            "allowedClass": "READ_ONLY",
        }
        policy = SideEffectPolicy(
            policy_semantic["policyId"],
            policy_semantic["policyRevision"],
            resource_digest(policy_semantic),
            SideEffectClass.READ_ONLY,
        )
        migrations = Path(__file__).parents[2] / "migrations"
        composition = compose_governed_skill_invocation(
            database_url,
            migrations,
            None,
            FixedReadOnlyPolicyAuthority(policy),
            SkillExecutorRegistry((executor,)),
        )
        control = PostgresWorkflowControlRepository(
            database_url,
            migration_path=(
                migrations / "0011_workflow_control_plan_evidence_outcome.sql"
            ),
            min_pool_size=int(os.environ.get("EXECUTION_DB_POOL_MIN", "1")),
            max_pool_size=int(os.environ.get("EXECUTION_DB_POOL_MAX", "4")),
            timeout=float(os.environ.get("EXECUTION_DB_TIMEOUT_SECONDS", "5")),
        )
        control.migrate()
        execution = _digital_employee_assembly.repository.authority
        execution.migrate_governed_execution_claims(
            migrations / "0017_governed_execution_claim.sql"
        )
        _skill_invocation_composition = composition
        _governed_execution_authority = governed_authority
        _governed_execution_application = GovernedExecutionApplication(
            execution,
            control,
            composition,
            governed_authority,
            ownership_scope=execution_database_fingerprint(database_url),
        )
        _governed_execution_startup_error = None
    except (
        ExecutionPersistenceError,
        WorkflowControlError,
        ValueError,
    ):
        _governed_execution_application = None
        _governed_execution_authority = None
        _governed_execution_startup_error = "GOVERNED_EXECUTION_STORAGE_UNAVAILABLE"


_configure_governed_execution()
_problem_planning_service = ProblemPlanningService(
    agent_definitions=lambda scope: (
        []
        if _agent_definition_service is None
        else _agent_definition_service.eligible(scope)
    )
)


def get_digital_employee_assembly() -> DigitalEmployeeProductAssembly:
    if _digital_employee_assembly is None:
        raise HTTPException(
            503,
            detail={
                "reasonCode": _digital_employee_startup_error
                or "DIGITAL_EMPLOYEE_STORAGE_UNAVAILABLE"
            },
        )
    return _digital_employee_assembly


def get_governed_execution_application() -> GovernedExecutionApplication:
    database_url = os.environ.get("EXECUTION_DATABASE_URL", "")
    if (
        _governed_execution_application is None
        or not _governed_execution_supervision.allows(database_url)
    ):
        raise HTTPException(
            503,
            detail={
                "reasonCode": (
                    "GOVERNED_EXECUTION_SUPERVISION_REQUIRED"
                    if _governed_execution_application is not None
                    else _governed_execution_startup_error
                    or "GOVERNED_EXECUTION_STORAGE_UNAVAILABLE"
                )
            },
        )
    return _governed_execution_application


def get_governed_execution_authority() -> GovernedExecutionAuthority:
    database_url = os.environ.get("EXECUTION_DATABASE_URL", "")
    if (
        _governed_execution_authority is None
        or not _governed_execution_supervision.allows(database_url)
    ):
        raise HTTPException(
            503,
            detail={
                "reasonCode": (
                    "GOVERNED_EXECUTION_SUPERVISION_REQUIRED"
                    if _governed_execution_authority is not None
                    else _governed_execution_startup_error
                    or "GOVERNED_AUTHORITY_UNAVAILABLE"
                )
            },
        )
    return _governed_execution_authority


def get_live_journey_principal() -> TrustedJourneyPrincipal:
    """Resolve journey scope from trusted server configuration only."""
    principal = os.environ.get("AGENT_CONSOLE_JOURNEY_PRINCIPAL", "")
    tenant = os.environ.get("AGENT_CONSOLE_JOURNEY_TENANT", "")
    domain = os.environ.get("AGENT_CONSOLE_JOURNEY_SECURITY_DOMAIN", "")
    return TrustedJourneyPrincipal(
        principal_id=principal,
        tenant_id=tenant,
        security_domain=domain,
        authorized=bool(principal and tenant and domain),
    )


def get_live_journey_service() -> LiveJourneyCoordinator:
    """Return the explicitly configured in-memory Technical Preview coordinator."""
    return _live_journey_service


JourneyPrincipalDependency = Annotated[
    TrustedJourneyPrincipal, Depends(get_live_journey_principal)
]
JourneyServiceDependency = Annotated[
    LiveJourneyCoordinator, Depends(get_live_journey_service)
]


def get_supplier_quality_demo_service() -> SupplierQualityDemoService:
    """Return the bounded process-local Package 7 composition bridge."""
    return _supplier_quality_demo_service


SupplierQualityDemoDependency = Annotated[
    SupplierQualityDemoService, Depends(get_supplier_quality_demo_service)
]


def get_problem_planning_service() -> ProblemPlanningService:
    return _problem_planning_service


ProblemPlanningDependency = Annotated[
    ProblemPlanningService, Depends(get_problem_planning_service)
]


def _problem_principal(
    tenant_id: Annotated[str, Header(alias="X-Tenant-ID")] = "tenant-a",
    security_domain: Annotated[
        str, Header(alias="X-Security-Domain")
    ] = "supplier-quality",
    principal_id: Annotated[
        str, Header(alias="X-Principal-ID")
    ] = "human:supplier-quality-manager",
) -> ProblemPrincipal:
    return ProblemPrincipal(tenant_id, security_domain, principal_id)


ProblemPrincipalDependency = Annotated[ProblemPrincipal, Depends(_problem_principal)]


def get_agent_definition_service() -> AgentDefinitionService:
    if _agent_definition_service is None:
        raise HTTPException(
            status_code=503,
            detail={
                "reasonCode": _agent_definition_startup_error
                or "AGENT_DEFINITION_STORAGE_UNAVAILABLE"
            },
        )
    return _agent_definition_service


AgentDefinitionServiceDependency = Annotated[
    AgentDefinitionService, Depends(get_agent_definition_service)
]

_intervention_feedback_service = InterventionFeedbackService()


def get_intervention_feedback_service() -> InterventionFeedbackService:
    """Return the bounded in-memory Package 6A fact service."""
    return _intervention_feedback_service


InterventionFeedbackServiceDependency = Annotated[
    InterventionFeedbackService, Depends(get_intervention_feedback_service)
]


def _capture_principal(principal: TrustedJourneyPrincipal) -> TrustedCapturePrincipal:
    return TrustedCapturePrincipal(
        principal_id=principal.principal_id,
        tenant_id=principal.tenant_id,
        security_domain=principal.security_domain,
        authorized=principal.authorized,
    )


def _capture_target(
    journey_id: str,
    principal: TrustedJourneyPrincipal,
    journey_service: LiveJourneyCoordinator,
) -> TrustedInterventionTarget:
    """Resolve authorization and exact Package 5 identities before capture reads."""
    try:
        journey = journey_service.get(journey_id, principal)
    except JourneyServiceError as exc:
        if exc.state == "DENIED":
            raise CaptureDenied() from exc
        if exc.state == "NOT_FOUND":
            raise CaptureNotFound() from exc
        raise CaptureUnavailable("UPSTREAM_JOURNEY_AUTHORITY_UNAVAILABLE") from exc
    predecessor = journey.predecessor
    successor = journey.successor
    return TrustedInterventionTarget(
        journey_id=journey.journeyId,
        tenant_id=successor.identity.tenantId,
        security_domain=successor.identity.securityDomain,
        provenance=journey.provenance,
        predecessor_revision_id=(
            None
            if predecessor is None
            else predecessor.identity.canonicalWorkflowRevisionId
        ),
        predecessor_digest=(
            None if predecessor is None else predecessor.identity.canonicalDigest
        ),
        successor_revision_id=successor.identity.canonicalWorkflowRevisionId,
        successor_digest=successor.identity.canonicalDigest,
        platform_execution_identity=successor.identity.platformExecutionIdentity,
        outcome_id=None if successor.outcome is None else successor.outcome.outcomeId,
        execution_evidence_ids=tuple(successor.identity.evidenceIds),
    )


def _capture_command[CommandModel: BaseModel](
    model: type[CommandModel], payload: dict[str, object]
) -> CommandModel:
    try:
        return model.model_validate(payload)
    except ValidationError as exc:
        raise InterventionFeedbackFailure("CAPTURE_COMMAND_INVALID") from exc


def _capture_http_error(exc: InterventionFeedbackFailure) -> HTTPException:
    payload = InterventionFeedbackError(
        state=exc.state,
        reasonCode=exc.reason_code,
    )
    return HTTPException(status_code=exc.status_code, detail=payload.model_dump())


def _journey_http_error(exc: JourneyServiceError) -> HTTPException:
    payload = LiveJourneyError(
        state=exc.state,
        reasonCode=exc.reason_code,
        message="Live planning journey is unavailable",
    )
    return HTTPException(status_code=exc.status_code, detail=payload.model_dump())


def _demo_http_error(exc: SupplierQualityDemoFailure) -> HTTPException:
    payload = SupplierQualityDemoError(
        state=exc.state,
        reasonCode=exc.reason_code,
        message="Supplier quality live journey is unavailable",
    )
    return HTTPException(status_code=exc.status_code, detail=payload.model_dump())


@app.get("/healthz")
def healthz() -> dict[str, str]:
    """Return Console process health."""
    return {"status": "ok"}


@app.get(
    "/api/v1/workflows",
    response_model=WorkflowRunList,
)
def list_workflows(
    service: WorkflowServiceDependency,
) -> WorkflowRunList:
    """List Workflow executions."""
    return service.list_workflows()


@app.get(
    "/api/v1/workflows/{namespace}/{name}",
    response_model=WorkflowExecutionDetail,
)
def get_workflow(
    namespace: str,
    name: str,
    service: WorkflowServiceDependency,
) -> WorkflowExecutionDetail:
    """Return one Workflow execution projection."""
    try:
        return service.get_workflow(
            namespace=namespace,
            name=name,
        )
    except ApiException as exc:
        if exc.status == 404:
            raise HTTPException(
                status_code=404,
                detail="workflow not found",
            ) from exc

        raise


@app.get(
    "/api/internal/preview/v1/executions/{namespace}/{workflow_name}/{task_name}",
    response_model=PreviewResponse,
    responses={
        403: {"model": PreviewError},
        404: {"model": PreviewError},
        500: {"model": PreviewError},
        503: {"model": PreviewError},
    },
)
def get_execution_preview(
    namespace: str,
    workflow_name: str,
    task_name: str,
    principal: PreviewPrincipalDependency,
    service: PreviewServiceDependency,
    response: Response,
    if_none_match: Annotated[str | None, Header()] = None,
) -> PreviewResponse | Response:
    """Return one authorization-first internal Technical Preview snapshot."""
    try:
        preview = service.get_preview(
            principal=principal,
            namespace=namespace,
            workflow_name=workflow_name,
            task_name=task_name,
        )
    except PreviewServiceError as exc:
        payload = PreviewError(
            state=exc.state,
            reasonCode=exc.reason_code,
            message="Execution preview is unavailable",
        )
        raise HTTPException(
            status_code=exc.status_code, detail=payload.model_dump()
        ) from exc
    etag = f'"{preview.sharedSnapshotId}"'
    if if_none_match == etag:
        return Response(status_code=304, headers={"ETag": etag})
    response.headers["ETag"] = etag
    response.headers["Cache-Control"] = "private, no-cache"
    return preview


@app.post(
    "/api/internal/demo/v1/supplier-quality-journeys",
    response_model=SupplierQualityDemoStartResponse,
    responses={
        403: {"model": SupplierQualityDemoError},
        409: {"model": SupplierQualityDemoError},
        422: {"model": SupplierQualityDemoError},
        503: {"model": SupplierQualityDemoError},
    },
)
def start_supplier_quality_demo(
    request: SupplierQualityDemoStartRequest,
    principal: JourneyPrincipalDependency,
    service: SupplierQualityDemoDependency,
) -> SupplierQualityDemoStartResponse:
    """Start or exactly replay the one authorized Package 7 live journey."""
    try:
        return service.start(request, principal)
    except SupplierQualityDemoFailure as exc:
        raise _demo_http_error(exc) from exc


@app.delete(
    "/api/internal/demo/v1/supplier-quality-journeys/{journey_id}",
    response_model=SupplierQualityDemoResetResponse,
    responses={
        403: {"model": SupplierQualityDemoError},
        404: {"model": SupplierQualityDemoError},
        503: {"model": SupplierQualityDemoError},
    },
)
def reset_supplier_quality_demo(
    journey_id: str,
    request: SupplierQualityDemoResetRequest,
    principal: JourneyPrincipalDependency,
    service: SupplierQualityDemoDependency,
) -> SupplierQualityDemoResetResponse:
    """Clear only exact bridge-owned transient registration and replay state."""
    try:
        return service.reset(journey_id, request, principal)
    except SupplierQualityDemoFailure as exc:
        raise _demo_http_error(exc) from exc
    except JourneyServiceError as exc:
        raise _journey_http_error(exc) from exc


@app.get(
    "/api/internal/preview/v1/live-planning-journeys/{journey_id}",
    response_model=LiveJourneyResponse,
    responses={
        403: {"model": LiveJourneyError},
        404: {"model": LiveJourneyError},
        503: {"model": LiveJourneyError},
    },
)
def get_live_planning_journey(
    journey_id: str,
    principal: JourneyPrincipalDependency,
    service: JourneyServiceDependency,
    demo_service: SupplierQualityDemoDependency,
) -> LiveJourneyResponse:
    """Return equal Product and Technical projections of one live journey."""
    try:
        if demo_service.owns(journey_id):
            return demo_service.get(journey_id, principal)
        return service.get(journey_id, principal)
    except JourneyServiceError as exc:
        raise _journey_http_error(exc) from exc


@app.get(
    "/api/internal/preview/v1/live-planning-journeys/{journey_id}/events",
    response_class=StreamingResponse,
)
def stream_live_planning_journey(
    journey_id: str,
    request: Request,
    principal: JourneyPrincipalDependency,
    service: JourneyServiceDependency,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> StreamingResponse:
    """Authorize first, then frame one shared backend-issued event stream."""
    try:
        journey = service.get(journey_id, principal)
        identity = journey.successor.identity
        scope = JourneyStreamScope(
            identity.tenantId, identity.securityDomain, journey.journeyId
        )
        # Authorization is deliberately rechecked immediately before cursor access.
        service.get(journey_id, principal)
        subscription = service.event_source.replay_and_subscribe(scope, last_event_id)
    except JourneyServiceError as exc:
        raise _journey_http_error(exc) from exc
    except JourneyResumeUnavailable:
        sequence = service.event_source.next_sequence(scope)
        event = JourneyEventEnvelope(
            journeyId=journey_id,
            eventId=(
                "journey-event:resume:"
                + hashlib.sha256(
                    f"{scope.key}:{last_event_id}:{sequence}".encode()
                ).hexdigest()
            ),
            sequence=sequence,
            occurredAt=datetime.now(UTC),
            eventType="RESUME_UNAVAILABLE",
            stage="RESUME",
            status="UNAVAILABLE",
            terminal=True,
            reasonCode="RESUME_UNAVAILABLE",
            localizationKey="liveJourney.event.resumeUnavailable",
            identity=identity,
            payload=JourneyEventPayload(
                revision=journey.successor.revision,
                limitationCodes=["SAME_PROCESS_REPLAY_UNAVAILABLE"],
            ),
        )

        async def unavailable():
            yield format_sse(event)

        return StreamingResponse(
            unavailable(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
    except JourneyStreamFailure as exc:
        raise HTTPException(status_code=503, detail=exc.reason_code) from exc

    async def frames():
        try:
            async for event in subscription.events():
                if await request.is_disconnected():
                    break
                # Reauthorize before every replayed or live delivery.
                authorized = service.get(journey_id, principal).successor.identity
                if (
                    authorized.tenantId,
                    authorized.securityDomain,
                    journey_id,
                ) != scope.key:
                    break
                yield format_sse(event)
                if event.terminal:
                    break
        finally:
            subscription.close()

    return StreamingResponse(
        frames(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post(
    "/api/internal/preview/v1/live-planning-journeys/{journey_id}/corrections",
    response_model=LiveJourneyResponse,
)
def correct_live_planning_journey(
    journey_id: str,
    request: CorrectionRequest,
    principal: JourneyPrincipalDependency,
    service: JourneyServiceDependency,
    demo_service: SupplierQualityDemoDependency,
) -> LiveJourneyResponse:
    try:
        if demo_service.owns(journey_id):
            return demo_service.correct(
                journey_id,
                principal,
                predecessor_revision_id=request.predecessorRevisionId,
                predecessor_digest=request.predecessorDigest,
                objective=request.objective,
                reason_code=request.reasonCode,
            )
        return service.correct(
            journey_id,
            principal,
            predecessor_revision_id=request.predecessorRevisionId,
            predecessor_digest=request.predecessorDigest,
            objective=request.objective,
            reason_code=request.reasonCode,
        )
    except JourneyServiceError as exc:
        raise _journey_http_error(exc) from exc


@app.post(
    "/api/internal/preview/v1/live-planning-journeys/{journey_id}/approvals",
    response_model=LiveJourneyResponse,
)
def approve_live_planning_journey(
    journey_id: str,
    request: JourneyApprovalRequest,
    principal: JourneyPrincipalDependency,
    service: JourneyServiceDependency,
    demo_service: SupplierQualityDemoDependency,
) -> LiveJourneyResponse:
    try:
        if demo_service.owns(journey_id):
            return demo_service.approve(
                journey_id,
                principal,
                candidate_digest=request.candidateDigest,
                decision=request.decision,
                reason_code=request.reasonCode,
                replay_identity=request.replayIdentity,
            )
        return service.approve(
            journey_id,
            principal,
            candidate_digest=request.candidateDigest,
            decision=request.decision,
            reason_code=request.reasonCode,
            replay_identity=request.replayIdentity,
        )
    except JourneyServiceError as exc:
        raise _journey_http_error(exc) from exc


@app.post(
    "/api/internal/preview/v1/live-planning-journeys/{journey_id}/reruns",
    response_model=LiveJourneyResponse,
)
def rerun_live_planning_journey(
    journey_id: str,
    request: RerunRequest,
    principal: JourneyPrincipalDependency,
    service: JourneyServiceDependency,
    demo_service: SupplierQualityDemoDependency,
) -> LiveJourneyResponse:
    try:
        if demo_service.owns(journey_id):
            return demo_service.rerun(
                journey_id,
                principal,
                revision_id=request.canonicalWorkflowRevisionId,
                digest=request.canonicalDigest,
            )
        return service.rerun(
            journey_id,
            principal,
            revision_id=request.canonicalWorkflowRevisionId,
            digest=request.canonicalDigest,
        )
    except JourneyServiceError as exc:
        raise _journey_http_error(exc) from exc


@app.get(
    "/api/internal/preview/v1/live-planning-journeys/{journey_id}/intervention-feedback",
    response_model=InterventionFeedbackResponse,
    responses={
        403: {"model": InterventionFeedbackError},
        404: {"model": InterventionFeedbackError},
        503: {"model": InterventionFeedbackError},
    },
)
def get_intervention_feedback(
    journey_id: str,
    principal: JourneyPrincipalDependency,
    journey_service: JourneyServiceDependency,
    capture_service: InterventionFeedbackServiceDependency,
) -> InterventionFeedbackResponse:
    """Return authorization-first equal Product and Technical fact projections."""
    try:
        target = _capture_target(journey_id, principal, journey_service)
        return capture_service.project(_capture_principal(principal), target)
    except InterventionFeedbackFailure as exc:
        raise _capture_http_error(exc) from exc


@app.post(
    "/api/internal/preview/v1/live-planning-journeys/{journey_id}/interventions",
    response_model=InterventionFeedbackResponse,
)
def capture_intervention(
    journey_id: str,
    request: dict[str, object],
    principal: JourneyPrincipalDependency,
    journey_service: JourneyServiceDependency,
    capture_service: InterventionFeedbackServiceDependency,
) -> InterventionFeedbackResponse:
    """Append one immutable intervention fact without changing upstream authority."""
    try:
        target = _capture_target(journey_id, principal, journey_service)
        command = _capture_command(InterventionCaptureCommand, request)
        capture_principal = _capture_principal(principal)
        capture_service.capture_intervention(capture_principal, target, command)
        return capture_service.project(capture_principal, target)
    except InterventionFeedbackFailure as exc:
        raise _capture_http_error(exc) from exc


@app.post(
    "/api/internal/preview/v1/live-planning-journeys/{journey_id}/interventions/"
    "{intervention_event_id}/lifecycle",
    response_model=InterventionFeedbackResponse,
)
def append_intervention_lifecycle(
    journey_id: str,
    intervention_event_id: str,
    request: dict[str, object],
    principal: JourneyPrincipalDependency,
    journey_service: JourneyServiceDependency,
    capture_service: InterventionFeedbackServiceDependency,
) -> InterventionFeedbackResponse:
    """Append an EXCLUDED, RETAINED, or TOMBSTONED lifecycle fact."""
    try:
        target = _capture_target(journey_id, principal, journey_service)
        command = _capture_command(InterventionLifecycleCommand, request)
        capture_principal = _capture_principal(principal)
        capture_service.append_intervention_lifecycle(
            capture_principal, target, intervention_event_id, command
        )
        return capture_service.project(capture_principal, target)
    except InterventionFeedbackFailure as exc:
        raise _capture_http_error(exc) from exc


@app.post(
    "/api/internal/preview/v1/live-planning-journeys/{journey_id}/outcome-feedback",
    response_model=InterventionFeedbackResponse,
)
def capture_outcome_feedback(
    journey_id: str,
    request: dict[str, object],
    principal: JourneyPrincipalDependency,
    journey_service: JourneyServiceDependency,
    capture_service: InterventionFeedbackServiceDependency,
) -> InterventionFeedbackResponse:
    """Append one feedback version against an exact Outcome/Evidence pair."""
    try:
        target = _capture_target(journey_id, principal, journey_service)
        command = _capture_command(OutcomeFeedbackCommand, request)
        capture_principal = _capture_principal(principal)
        capture_service.capture_feedback(capture_principal, target, command)
        return capture_service.project(capture_principal, target)
    except InterventionFeedbackFailure as exc:
        raise _capture_http_error(exc) from exc


def _problem_http_error(exc: ProblemPlanningError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail={"reasonCode": exc.reason})


def _agent_http_error(exc: AgentDefinitionFailure) -> HTTPException:
    return HTTPException(status_code=exc.status, detail={"reasonCode": exc.reason})


def _agent_scope(principal: ProblemPrincipal, service: AgentDefinitionService):
    return service.scope(principal.tenant_id, principal.security_domain)


@app.get("/api/internal/v0.2.2/agent-definitions")
def list_agent_definitions(
    principal: ProblemPrincipalDependency,
    service: AgentDefinitionServiceDependency,
):
    return service.list(_agent_scope(principal, service))


@app.post("/api/internal/v0.2.2/agent-definitions", status_code=201)
def create_agent_definition(
    command: CreateAgentDefinition,
    principal: ProblemPrincipalDependency,
    service: AgentDefinitionServiceDependency,
):
    try:
        record = service.create(
            _agent_scope(principal, service),
            principal.principal_id,
            command.name,
            command.content.model_dump(),
        )
        return service.project(record)
    except AgentDefinitionFailure as exc:
        raise _agent_http_error(exc) from exc


@app.get("/api/internal/v0.2.2/agent-definitions/{definition_id}")
def get_agent_definition(
    definition_id: str,
    principal: ProblemPrincipalDependency,
    service: AgentDefinitionServiceDependency,
):
    try:
        return service.get(_agent_scope(principal, service), definition_id)
    except AgentDefinitionFailure as exc:
        raise _agent_http_error(exc) from exc


@app.put("/api/internal/v0.2.2/agent-definitions/{definition_id}/draft")
def edit_agent_definition(
    definition_id: str,
    command: EditAgentDefinition,
    principal: ProblemPrincipalDependency,
    service: AgentDefinitionServiceDependency,
):
    try:
        return service.edit(
            _agent_scope(principal, service),
            definition_id,
            principal.principal_id,
            command.expectedVersion,
            command.content.model_dump(),
        )
    except AgentDefinitionFailure as exc:
        raise _agent_http_error(exc) from exc


@app.post("/api/internal/v0.2.2/agent-definitions/{definition_id}/validation")
def validate_agent_definition(
    definition_id: str,
    command: VersionCommand,
    principal: ProblemPrincipalDependency,
    service: AgentDefinitionServiceDependency,
):
    try:
        return service.validate(
            _agent_scope(principal, service),
            definition_id,
            principal.principal_id,
            command.expectedVersion,
        )
    except AgentDefinitionFailure as exc:
        raise _agent_http_error(exc) from exc


@app.post("/api/internal/v0.2.2/agent-definitions/{definition_id}/reviews")
def review_agent_definition(
    definition_id: str,
    command: ReviewCommand,
    principal: ProblemPrincipalDependency,
    service: AgentDefinitionServiceDependency,
):
    try:
        return service.review(
            _agent_scope(principal, service),
            definition_id,
            principal.principal_id,
            command.expectedVersion,
            command.digest,
            command.decision,
            command.reason,
        )
    except AgentDefinitionFailure as exc:
        raise _agent_http_error(exc) from exc


@app.post("/api/internal/v0.2.2/agent-definitions/{definition_id}/publications")
def publish_agent_definition(
    definition_id: str,
    command: PublishCommand,
    principal: ProblemPrincipalDependency,
    service: AgentDefinitionServiceDependency,
):
    try:
        return service.publish(
            _agent_scope(principal, service),
            definition_id,
            principal.principal_id,
            command.expectedVersion,
            command.digest,
            command.reviewId,
        )
    except AgentDefinitionFailure as exc:
        raise _agent_http_error(exc) from exc


@app.post("/api/internal/v0.2.2/agent-definitions/{definition_id}/successors")
def successor_agent_definition(
    definition_id: str,
    command: VersionCommand,
    principal: ProblemPrincipalDependency,
    service: AgentDefinitionServiceDependency,
):
    try:
        return service.successor(
            _agent_scope(principal, service),
            definition_id,
            principal.principal_id,
            command.expectedVersion,
        )
    except AgentDefinitionFailure as exc:
        raise _agent_http_error(exc) from exc


@app.get("/api/internal/v0.2.2/agent-definitions/{definition_id}/deletion-impact")
def agent_definition_impact(
    definition_id: str,
    principal: ProblemPrincipalDependency,
    service: AgentDefinitionServiceDependency,
):
    try:
        return service.impact(_agent_scope(principal, service), definition_id)
    except AgentDefinitionFailure as exc:
        raise _agent_http_error(exc) from exc


@app.post("/api/internal/v0.2.2/agent-definitions/{definition_id}/{action}")
def agent_definition_lifecycle(
    definition_id: str,
    action: str,
    command: LifecycleCommand,
    principal: ProblemPrincipalDependency,
    service: AgentDefinitionServiceDependency,
):
    try:
        return service.lifecycle(
            _agent_scope(principal, service),
            definition_id,
            principal.principal_id,
            command.expectedVersion,
            action.upper(),
            command.reason,
        )
    except AgentDefinitionFailure as exc:
        raise _agent_http_error(exc) from exc


@app.delete("/api/internal/v0.2.2/agent-definitions/{definition_id}", status_code=204)
def delete_agent_definition(
    definition_id: str,
    expectedVersion: int,
    principal: ProblemPrincipalDependency,
    service: AgentDefinitionServiceDependency,
):
    try:
        service.delete_draft(
            _agent_scope(principal, service),
            definition_id,
            principal.principal_id,
            expectedVersion,
        )
    except AgentDefinitionFailure as exc:
        raise _agent_http_error(exc) from exc


def _problem_analysis_sse(events: Any) -> Any:
    for event in events:
        yield (
            f"id: {event['eventId']}\n"
            f"event: {event['eventType']}\n"
            f"data: {json.dumps(event, ensure_ascii=False, separators=(',', ':'))}\n\n"
        ).encode()


@app.post("/api/internal/v0.2.1/problem-analysis-streams")
def begin_problem_analysis_stream(
    command: dict[str, Any],
    principal: ProblemPrincipalDependency,
    service: ProblemPlanningDependency,
) -> StreamingResponse:
    """Emit real incremental interpretation and pause for Human clarification."""
    try:
        events = service.begin_analysis(command, principal)
        return StreamingResponse(
            _problem_analysis_sse(events), media_type="text/event-stream"
        )
    except ProblemPlanningError as exc:
        raise _problem_http_error(exc) from exc


@app.post("/api/internal/v0.2.1/problem-analysis-streams/{stream_id}/resume")
def resume_problem_analysis_stream(
    stream_id: str,
    response: dict[str, Any],
    principal: ProblemPrincipalDependency,
    service: ProblemPlanningDependency,
) -> StreamingResponse:
    """Resume after Human clarification and stream real planning artifacts."""
    try:
        events = service.resume_analysis(stream_id, response, principal)
        return StreamingResponse(
            _problem_analysis_sse(events), media_type="text/event-stream"
        )
    except ProblemPlanningError as exc:
        raise _problem_http_error(exc) from exc


@app.get("/api/internal/v0.2.1/problem-analysis-streams/{stream_id}/events")
def replay_problem_analysis_stream(
    stream_id: str,
    principal: ProblemPrincipalDependency,
    service: ProblemPlanningDependency,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> StreamingResponse:
    """Authorized replay after one exact event without duplicate delivery."""
    try:
        events = service.replay_analysis(stream_id, last_event_id, principal)
        return StreamingResponse(
            _problem_analysis_sse(events), media_type="text/event-stream"
        )
    except ProblemPlanningError as exc:
        raise _problem_http_error(exc) from exc


@app.post("/api/internal/v0.2.1/problems")
def create_problem_plan(
    command: dict[str, Any],
    principal: ProblemPrincipalDependency,
    service: ProblemPlanningDependency,
) -> dict[str, Any]:
    """Submit a formal Problem and produce one reviewable inert plan."""
    try:
        return service.create(command, principal)
    except (ProblemPlanningError, httpx.HTTPError) as exc:
        failure = (
            exc
            if isinstance(exc, ProblemPlanningError)
            else ProblemPlanningError("CONTROLLED_PROVIDER_UNAVAILABLE", 503)
        )
        raise _problem_http_error(failure) from exc


@app.get("/api/internal/v0.2.1/problems")
def list_problem_plans(
    principal: ProblemPrincipalDependency,
    service: ProblemPlanningDependency,
) -> list[dict[str, Any]]:
    return service.list(principal)


@app.get("/api/internal/v0.2.1/problems/{problem_id}")
def get_problem_plan(
    problem_id: str,
    principal: ProblemPrincipalDependency,
    service: ProblemPlanningDependency,
) -> dict[str, Any]:
    try:
        return service.get(problem_id, principal)
    except ProblemPlanningError as exc:
        raise _problem_http_error(exc) from exc


@app.post("/api/internal/v0.2.1/problems/{problem_id}/corrections")
def correct_problem_plan(
    problem_id: str,
    command: dict[str, Any],
    principal: ProblemPrincipalDependency,
    service: ProblemPlanningDependency,
) -> dict[str, Any]:
    try:
        return service.correct(problem_id, command, principal)
    except ProblemPlanningError as exc:
        raise _problem_http_error(exc) from exc


@app.post("/api/internal/v0.2.1/problems/{problem_id}/rematches")
def rematch_problem_plan(
    problem_id: str,
    principal: ProblemPrincipalDependency,
    service: ProblemPlanningDependency,
) -> dict[str, Any]:
    try:
        return service.rematch(problem_id, principal)
    except ProblemPlanningError as exc:
        raise _problem_http_error(exc) from exc


@app.post("/api/internal/v0.2.1/problems/{problem_id}/interventions")
def intervene_problem_plan(
    problem_id: str,
    command: dict[str, Any],
    principal: ProblemPrincipalDependency,
    service: ProblemPlanningDependency,
) -> dict[str, Any]:
    """Record one governed Human decision and create an immutable successor."""
    try:
        return service.intervene(problem_id, command, principal)
    except ProblemPlanningError as exc:
        raise _problem_http_error(exc) from exc


@app.post("/api/internal/v0.2.1/problems/{problem_id}/approvals")
def approve_problem_plan(
    problem_id: str,
    command: dict[str, Any],
    principal: ProblemPrincipalDependency,
    service: ProblemPlanningDependency,
) -> dict[str, Any]:
    try:
        return service.approve(problem_id, command, principal)
    except ProblemPlanningError as exc:
        raise _problem_http_error(exc) from exc


# Durable Product entry is independent of preview and does not enable dispatch.
_business_problem_application = None


def _configure_business_problems():
    global _business_problem_application
    from agent_console.business_problem_bootstrap import (
        build_business_problem_application,
    )

    database_url = os.environ.get("EXECUTION_DATABASE_URL", "")
    _business_problem_application = None
    if not database_url or _digital_employee_assembly is None:
        return
    _business_problem_application = build_business_problem_application(
        database_url, _digital_employee_assembly
    )


_configure_business_problems()


# Public Workbench remains disabled unless every accepted I2 authority boundary is
# configured.  The private ``app`` above never gains browser-session dependencies.
_workbench_composition = None
_draft_assistance_composition = None
_conversation_routing_composition = None
_understanding_adoption_composition = None
_understanding_source_adoption_composition = None
_typed_question_answer_composition = None
_structured_understanding_composition = None
_catalogue_dialogue_composition = None
workbench_app = None
_workbench_startup_error = "WORKBENCH_DISABLED"


def _configure_workbench() -> None:
    global \
        _draft_assistance_composition, \
        _workbench_composition, \
        _conversation_routing_composition, \
        _understanding_adoption_composition, \
        _understanding_source_adoption_composition, \
        _typed_question_answer_composition, \
        _structured_understanding_composition, \
        _catalogue_dialogue_composition
    global workbench_app, _workbench_startup_error
    from agent_console.catalogue_dialogue_runtime import (
        CatalogueDialogueComposition,
    )
    from agent_console.catalogue_dialogue_runtime import (
        configured_paths as dialogue_paths,
    )
    from agent_console.draft_assistance_bootstrap import (
        build_draft_assistance_composition,
        close_composition_owners,
    )
    from agent_console.workbench_bootstrap import build_workbench_composition

    runtime_path = os.environ.get("WORKBENCH_AUTHORITY_RUNTIME_FILE", "")
    allowed_host = os.environ.get("WORKBENCH_ALLOWED_HOST", "")
    allowed_origin = os.environ.get("WORKBENCH_ALLOWED_ORIGIN", "")
    _workbench_composition = None
    _draft_assistance_composition = None
    _understanding_source_adoption_composition = None
    _typed_question_answer_composition = None
    _structured_understanding_composition = None
    _catalogue_dialogue_composition = None
    workbench_app = None
    if not runtime_path or not allowed_host or not allowed_origin:
        _workbench_startup_error = "WORKBENCH_DISABLED"
        return
    if _business_problem_application is None:
        _workbench_startup_error = "BUSINESS_PROBLEM_STORAGE_UNAVAILABLE"
        return
    if _digital_employee_assembly is None:
        _workbench_startup_error = "DIGITAL_EMPLOYEE_STORAGE_UNAVAILABLE"
        return
    if _agent_definition_service is None:
        _workbench_startup_error = "AGENT_DEFINITION_STORAGE_UNAVAILABLE"
        return
    workflow_database_url = os.environ.get("WORKFLOW_RUNTIME_DATABASE_URL", "")
    workflow_service = None
    if workflow_database_url:
        try:
            workflow_service = workflow_definition_api.get_service()
        except HTTPException:
            _workbench_startup_error = "WORKFLOW_DEFINITION_STORAGE_UNAVAILABLE"
            return
    from agent_console.plan_suggestion_domain import PlanningError
    from agent_console.plan_suggestion_runtime import build_planning_runtime

    planning_runtime = None
    planning_unavailable = "PLANNING_NOT_CONFIGURED"
    planning_path = os.environ.get("PLANNING_RUNTIME_FILE", "")
    prepared_knowledge_pool = None
    fixed_question_owner = None
    dialogue_binding = None
    try:
        dialogue_configuration = dialogue_paths(os.environ)
        dialogue_binding = None
        from agent_console.sales_supplement_runtime import SalesSupplementFeatures

        sales_features = SalesSupplementFeatures.from_environment(os.environ)
        if planning_path and os.environ.get("PLANNING_V2_ENABLED") == "true":
            try:
                planning_runtime = build_planning_runtime(
                    database_url=os.environ.get("EXECUTION_DATABASE_URL", ""),
                    runtime_configuration_path=Path(planning_path),
                    migrations_path=_MIGRATIONS,
                )
            except PlanningError:
                planning_unavailable = "PLANNING_CONFIGURATION_INVALID"
        draft_profile_path = os.environ.get("DRAFT_ASSISTANCE_RUNTIME_FILE", "")
        if draft_profile_path:
            _draft_assistance_composition = build_draft_assistance_composition(
                database_url=os.environ.get("EXECUTION_DATABASE_URL", ""),
                runtime_configuration_path=Path(draft_profile_path),
                migrations_path=_MIGRATIONS,
            )
        routing_path = os.environ.get("CONVERSATION_ROUTING_RUNTIME_FILE", "")
        if routing_path:
            if _draft_assistance_composition is None:
                raise ValueError("CONVERSATION_ROUTING_REQUIRES_PRIMARY_UNDERSTANDING")
            _conversation_routing_composition = build_draft_assistance_composition(
                database_url=os.environ.get("EXECUTION_DATABASE_URL", ""),
                runtime_configuration_path=Path(routing_path),
                migrations_path=_MIGRATIONS,
            )
        adoption_path = os.environ.get("UNDERSTANDING_ADOPTION_RUNTIME_FILE", "")
        if adoption_path:
            if _conversation_routing_composition is None:
                raise ValueError("UNDERSTANDING_ADOPTION_REQUIRES_RETAINED_ROUTING")
            _understanding_adoption_composition = build_draft_assistance_composition(
                database_url=os.environ.get("EXECUTION_DATABASE_URL", ""),
                runtime_configuration_path=Path(adoption_path),
                migrations_path=_MIGRATIONS,
            )
        source_adoption_path = os.environ.get(
            "UNDERSTANDING_SOURCE_ADOPTION_RUNTIME_FILE", ""
        )
        if source_adoption_path:
            if _understanding_adoption_composition is None:
                raise ValueError("UNDERSTANDING_SOURCE_REQUIRES_RETAINED_ADOPTION")
            _understanding_source_adoption_composition = (
                build_draft_assistance_composition(
                    database_url=os.environ.get("EXECUTION_DATABASE_URL", ""),
                    runtime_configuration_path=Path(source_adoption_path),
                    migrations_path=_MIGRATIONS,
                )
            )
        typed_answer_path = os.environ.get("TYPED_QUESTION_ANSWER_RUNTIME_FILE", "")
        if typed_answer_path:
            if _understanding_source_adoption_composition is None:
                raise ValueError("TYPED_QUESTION_REQUIRES_RETAINED_SOURCE_ADOPTION")
            _typed_question_answer_composition = build_draft_assistance_composition(
                database_url=os.environ.get("EXECUTION_DATABASE_URL", ""),
                runtime_configuration_path=Path(typed_answer_path),
                migrations_path=_MIGRATIONS,
            )
        structured_path = os.environ.get("STRUCTURED_UNDERSTANDING_RUNTIME_FILE", "")
        if structured_path:
            if _typed_question_answer_composition is None:
                raise ValueError("STRUCTURED_UNDERSTANDING_REQUIRES_RETAINED_TYPED")
            _structured_understanding_composition = build_draft_assistance_composition(
                database_url=os.environ.get("EXECUTION_DATABASE_URL", ""),
                runtime_configuration_path=Path(structured_path),
                migrations_path=_MIGRATIONS,
            )
        if dialogue_configuration is not None:
            if _structured_understanding_composition is None:
                raise ValueError("DIALOGUE_REQUIRES_RETAINED_STRUCTURED")
            import json as _catalogue_json

            _is_multisource = (
                _catalogue_json.loads(dialogue_configuration[0].read_text())
                .get("adapter", {})
                .get("revision")
                == "v6-catalogue-multisource"
            )
            _catalogue_dialogue_composition = build_draft_assistance_composition(
                database_url=os.environ.get("EXECUTION_DATABASE_URL", ""),
                runtime_configuration_path=dialogue_configuration[0],
                migrations_path=_MIGRATIONS,
                catalogue_dialogue=not _is_multisource,
                catalogue_multisource=_is_multisource,
            )
            if _is_multisource:
                from agent_console.catalogue_multisource_runtime import build_binding

                dialogue_binding = build_binding(
                    _catalogue_dialogue_composition.service,
                    dialogue_configuration[1],
                    database_url=os.environ.get("EXECUTION_DATABASE_URL", ""),
                    migrations_path=_MIGRATIONS,
                    subject_templates={
                        "ROOT": _draft_assistance_composition.service,
                        "RELATION": _conversation_routing_composition.service,
                        "ADOPTION": _understanding_adoption_composition.service,
                        "SOURCE_ADOPTION": (
                            _understanding_source_adoption_composition.service
                        ),
                        "TYPED_ANSWER": _typed_question_answer_composition.service,
                        "STRUCTURED": _structured_understanding_composition.service,
                    },
                )
            else:
                dialogue_binding = CatalogueDialogueComposition(
                    _catalogue_dialogue_composition.service, dialogue_configuration[1]
                )
        prepared_coordinator = None
        prepared_resource_services = None
        if os.environ.get("PREPARED_EXECUTION_ENABLED") == "true":
            if _native_dispatch_application is None:
                raise ValueError("PREPARED_NATIVE_STORAGE_UNAVAILABLE")
            from agent_console.prepared_native_coordinator import (
                PreparedNativeCoordinator,
            )

            prepared_coordinator = PreparedNativeCoordinator(
                _native_dispatch_application.repository
            )
            # This bounded path reads the published source document, not a
            # retrieval index. Reuse the Knowledge lifecycle owner without
            # installing or pretending to configure a vector store.
            from agent_console.knowledge_lifecycle_service import (
                KnowledgeLifecycleService,
            )
            from agent_console.knowledge_postgres import PostgresKnowledgeRepository

            prepared_knowledge = PostgresKnowledgeRepository(
                os.environ.get("EXECUTION_DATABASE_URL", ""),
                migration_path=_MIGRATIONS / "0003_knowledge_operations.sql",
            )
            prepared_knowledge_pool = prepared_knowledge.pool
            prepared_knowledge.compatibility()
            prepared_resource_services = {
                "skill": skill_mcp_api.get_skill_mcp_service(),
                "runtime": runtime_profile_api.get_service(),
                "knowledge": KnowledgeLifecycleService(prepared_knowledge),
                "agent": _agent_definition_service,
            }
        from agent_console.fixed_question_startup import (
            configure as configure_questions,
        )

        fixed_question_owner = configure_questions(
            os.environ,
            tuple(
                composition.service
                for composition in (
                    _typed_question_answer_composition,
                    _structured_understanding_composition,
                )
                if composition is not None
            ),
        )
        _workbench_composition = build_workbench_composition(
            runtime_configuration_path=Path(runtime_path),
            allowed_host=allowed_host,
            allowed_origin=allowed_origin,
            owner_database_url=os.environ.get("EXECUTION_DATABASE_URL", ""),
            agent_database_url=os.environ.get("AGENT_DEFINITION_DATABASE_URL", ""),
            business_problems=_business_problem_application,
            planning_v2_enabled=os.environ.get("PLANNING_V2_ENABLED") == "true",
            planning_invocations=(
                planning_runtime.dependencies if planning_runtime else None
            ),
            planning_unavailable_reason=planning_unavailable,
            prepared_execution_coordinator=prepared_coordinator,
            prepared_resource_services=prepared_resource_services,
            sales_v2_candidate=sales_features.sales_v2,
            sales_supplement_candidate=sales_features.supplement,
            agent_definitions=_agent_definition_service.repository,
            employee_definitions=_digital_employee_assembly.employee_definitions,
            digital_employees=_digital_employee_assembly.repository,
            workflow_database_url=workflow_database_url,
            workflows=workflow_service,
            model_repository=(
                _draft_assistance_composition.model_repository
                if _draft_assistance_composition is not None
                else None
            ),
            draft_assistance=(
                _draft_assistance_composition.service
                if _draft_assistance_composition is not None
                else None
            ),
            conversation_routing=(
                _conversation_routing_composition.service
                if _conversation_routing_composition is not None
                else None
            ),
            conversation_adoption=(
                _understanding_adoption_composition.service
                if _understanding_adoption_composition is not None
                else None
            ),
            conversation_source_adoption=(
                _understanding_source_adoption_composition.service
                if _understanding_source_adoption_composition is not None
                else None
            ),
            conversation_typed_answers=(
                _typed_question_answer_composition.service
                if _typed_question_answer_composition is not None
                else None
            ),
            conversation_structured_understanding=(
                _structured_understanding_composition.service
                if _structured_understanding_composition is not None
                else None
            ),
            catalogue_dialogue_composition=dialogue_binding,
            fixed_question_composition=(
                fixed_question_owner.composition if fixed_question_owner else None
            ),
            managed_closeables=(
                (_draft_assistance_composition,)
                if _draft_assistance_composition is not None
                else ()
            )
            + (
                (_conversation_routing_composition,)
                if _conversation_routing_composition is not None
                else ()
            )
            + (
                (_understanding_adoption_composition,)
                if _understanding_adoption_composition is not None
                else ()
            )
            + (
                (_understanding_source_adoption_composition,)
                if _understanding_source_adoption_composition is not None
                else ()
            )
            + (
                (_typed_question_answer_composition,)
                if _typed_question_answer_composition is not None
                else ()
            )
            + (
                (_structured_understanding_composition,)
                if _structured_understanding_composition is not None
                else ()
            )
            + (
                (_catalogue_dialogue_composition,)
                if _catalogue_dialogue_composition is not None
                else ()
            )
            + ((dialogue_binding,) if getattr(dialogue_binding, "close", None) else ())
            + ((planning_runtime,) if planning_runtime is not None else ())
            + ((fixed_question_owner,) if fixed_question_owner is not None else ())
            + ((prepared_knowledge_pool,) if prepared_knowledge_pool else ()),
        )
        workbench_app = _workbench_composition.application
        _workbench_startup_error = ""
    except (OSError, ValueError) as error:
        close_composition_owners(
            (
                fixed_question_owner,
                prepared_knowledge_pool,
                planning_runtime,
                dialogue_binding if getattr(dialogue_binding, "close", None) else None,
                _catalogue_dialogue_composition,
                _structured_understanding_composition,
                _typed_question_answer_composition,
                _understanding_source_adoption_composition,
                _understanding_adoption_composition,
                _conversation_routing_composition,
                _draft_assistance_composition,
            ),
            original=error,
        )
        _catalogue_dialogue_composition = None
        _structured_understanding_composition = None
        _typed_question_answer_composition = None
        _understanding_source_adoption_composition = None
        _understanding_adoption_composition = None
        _conversation_routing_composition = None
        _draft_assistance_composition = None
        _workbench_startup_error = "WORKBENCH_AUTHORITY_UNAVAILABLE"


def get_workbench_app() -> FastAPI:
    if workbench_app is None:
        raise RuntimeError(_workbench_startup_error)
    return workbench_app


_configure_workbench()
