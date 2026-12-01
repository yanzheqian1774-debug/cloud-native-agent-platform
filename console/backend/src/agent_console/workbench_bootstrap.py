"""Fail-closed production composition for the trusted Workbench BFF."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from fastapi import FastAPI

from agent_console.agent_definition_repository import AgentDefinitionRepository
from agent_console.authority_configuration import AuthorityRuntimeConfiguration
from agent_console.authority_contracts import AuthorityError
from agent_console.authority_foundation import (
    AuthorityFoundation,
    build_authority_foundation,
)
from agent_console.browser_session_application import BrowserSessionPolicy
from agent_console.business_problem_application import BusinessProblemApplication
from agent_console.business_problem_continuation import (
    BusinessProblemCreateCoordinator,
)
from agent_console.digital_employee_application import DigitalEmployeeRepository
from agent_console.digital_employee_definition import EmployeeDefinitionRepository
from agent_console.draft_assistance import DraftAssistanceService
from agent_console.draft_assistance_api import install_draft_assistance_routes
from agent_console.draft_assistance_authorization import (
    DraftAssistanceGrantTargetValidator,
    GrantAdministrationDraftAuthorization,
)
from agent_console.governed_execution_ownership import execution_database_fingerprint
from agent_console.plan_invocation_postgres import PostgresPlanningInvocations
from agent_console.plan_suggestion_api import install_planning_invocations
from agent_console.plan_suggestion_application import PlanningApplication
from agent_console.plan_suggestion_bootstrap import PlanningInvocationDependencies
from agent_console.plan_suggestion_postgres import PostgresPlanningRepository
from agent_console.provider_usage import ProviderUsageGrantTargetValidator
from agent_console.workbench_agent import agent_operations
from agent_console.workbench_bff import (
    WorkbenchBffPolicy,
    create_workbench_bff,
)
from agent_console.workbench_business_capability import capability_operations
from agent_console.workbench_business_problem import business_problem_operations
from agent_console.workbench_employee import (
    digital_employee_operations,
    employee_operations,
)
from agent_console.workbench_employee_relations import (
    operations as employee_relation_operations,
)
from agent_console.workbench_grant_targets import WorkbenchGrantTargetValidator
from agent_console.workbench_owner_authorization import WorkbenchOwnerAuthorization
from agent_console.workbench_pagination import WorkbenchCursorCodec
from agent_console.workbench_plan_suggestion import (
    PlanningGrantTargetValidator,
    planning_operations,
)
from agent_console.workbench_team import team_operations
from agent_console.workbench_workflow import workflow_operations
from agent_console.workflow_definition_service import WorkflowDefinitionService

from .native_typed_answer import settlement_reader_for_services


@dataclass(slots=True)
class WorkbenchComposition:
    application: FastAPI
    foundation: AuthorityFoundation
    managed_closeables: tuple[object, ...] = ()

    def close(self) -> None:
        from .draft_assistance_bootstrap import close_composition_owners

        close_composition_owners((self.foundation, *reversed(self.managed_closeables)))


def build_workbench_composition(
    *,
    runtime_configuration_path: Path,
    allowed_host: str,
    allowed_origin: str,
    owner_database_url: str,
    agent_database_url: str,
    business_problems: BusinessProblemApplication,
    agent_definitions: AgentDefinitionRepository,
    employee_definitions: EmployeeDefinitionRepository,
    digital_employees: DigitalEmployeeRepository,
    workflow_database_url: str = "",
    workflows: WorkflowDefinitionService | None = None,
    draft_assistance: DraftAssistanceService | None = None,
    conversation_routing: DraftAssistanceService | None = None,
    conversation_adoption: DraftAssistanceService | None = None,
    conversation_source_adoption: DraftAssistanceService | None = None,
    conversation_typed_answers: DraftAssistanceService | None = None,
    conversation_structured_understanding: DraftAssistanceService | None = None,
    catalogue_dialogue_composition=None,
    fixed_question_composition=None,
    model_grant_target_validator=None,
    model_repository=None,
    planning_v2_enabled: bool = False,
    prepared_execution_coordinator=None,
    prepared_resource_services=None,
    sales_v2_candidate: bool = False,
    sales_supplement_candidate: bool = False,
    planning_invocations: PlanningInvocationDependencies | None = None,
    planning_unavailable_reason: str = "PLANNING_NOT_CONFIGURED",
    managed_closeables: tuple[object, ...] = (),
) -> WorkbenchComposition:
    """Build only after every external authority and owner dependency is present."""
    if not runtime_configuration_path.is_absolute():
        raise AuthorityError("AUTHORITY_CONFIGURATION_INVALID")
    try:
        document = json.loads(runtime_configuration_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AuthorityError("AUTHORITY_CONFIGURATION_UNAVAILABLE") from exc
    if not isinstance(document, dict):
        raise AuthorityError("AUTHORITY_CONFIGURATION_INVALID")
    runtime = AuthorityRuntimeConfiguration.from_mapping(document)
    authority_database = execution_database_fingerprint(runtime.database_url)
    if authority_database != execution_database_fingerprint(owner_database_url):
        raise AuthorityError("OWNER_TRANSACTION_UNAVAILABLE")
    if authority_database != execution_database_fingerprint(agent_database_url):
        raise AuthorityError("OWNER_TRANSACTION_UNAVAILABLE")
    if (
        model_repository is not None
        and authority_database
        != execution_database_fingerprint(model_repository.pool.conninfo)
    ):
        raise AuthorityError("OWNER_TRANSACTION_UNAVAILABLE")
    workflow_enabled = bool(workflow_database_url or workflows)
    if workflow_enabled and not (workflow_database_url and workflows):
        raise AuthorityError("WORKFLOW_DEFINITION_STORAGE_UNAVAILABLE")
    if workflow_enabled and authority_database != execution_database_fingerprint(
        workflow_database_url
    ):
        raise AuthorityError("OWNER_TRANSACTION_UNAVAILABLE")
    if planning_invocations is not None and not planning_v2_enabled:
        raise AuthorityError("PLANNING_V2_DISABLED")
    planning = None
    if planning_v2_enabled:
        planning_repository = PostgresPlanningRepository(
            business_problems.problems.pool
        )
        planning_repository.migrate()
        planning = PlanningApplication(
            planning_repository,
            business_problems.problems,
            None,
            sales_supplement_candidate=sales_supplement_candidate,
        )
    from .workbench_prepared_execution import (
        PreparedExecutionGrantTargets,
        prepared_execution_operations,
    )

    if prepared_execution_coordinator is not None and not planning_v2_enabled:
        raise AuthorityError("PREPARED_EXECUTION_REQUIRES_PLANNING")
    if (
        prepared_execution_coordinator is not None
        and authority_database
        != execution_database_fingerprint(
            prepared_execution_coordinator.repository.pool.conninfo
        )
    ):
        raise AuthorityError("OWNER_TRANSACTION_UNAVAILABLE")
    if prepared_execution_coordinator is not None:
        from .prepared_execution_schema import migrate as migrate_prepared
        from .prepared_result_review import migrate as migrate_review
        from .resource_use_postgres import PostgresResourceUseRepository

        resource_use = PostgresResourceUseRepository(
            owner_database_url,
            migration_path=Path(__file__).parents[2]
            / "migrations/0015_resource_use_measurement.sql",
        )
        try:
            resource_use.migrate()
        finally:
            resource_use.close()

        with (
            business_problems.problems.pool.connection() as connection,
            connection.transaction(),
        ):
            migrate_prepared(connection)
            migrate_review(connection)
            if os.environ.get("PREPARED_DELIVERY_ACCEPTANCE_ENABLED") == "true":
                from .prepared_delivery_acceptance import migrate as migrate_delivery

                migrate_delivery(connection)
    from .workbench_prepared_resources import (
        PreparedResourceTargets,
        prepared_resource_operations,
    )

    if prepared_resource_services:
        prepared_resource_services = dict(prepared_resource_services)
        if "skill" in prepared_resource_services:
            prepared_resource_services.setdefault(
                "mcp", prepared_resource_services["skill"]
            )
        if prepared_execution_coordinator is None:
            raise AuthorityError("PREPARED_EXECUTION_DISABLED")
        for service in prepared_resource_services.values():
            if (
                execution_database_fingerprint(service.repository.pool.conninfo)
                != authority_database
            ):
                raise AuthorityError("OWNER_TRANSACTION_UNAVAILABLE")
    ontology_enabled = os.environ.get("BUSINESS_ONTOLOGY_ENABLED") == "1"
    ontology_operations = ()
    ontology_targets = ()
    if ontology_enabled:
        from .ontology_api import operations as build_ontology_operations
        from .ontology_authorization import OntologyPlanTargets, OntologyTargets
        from .ontology_postgres import migrate as migrate_ontology

        with (
            business_problems.problems.pool.connection() as connection,
            connection.transaction(),
        ):
            migrate_ontology(connection)
            if prepared_execution_coordinator is not None:
                from .ontology_execution import migrate as migrate_semantic_binding

                migrate_semantic_binding(connection)
        ontology_operations = build_ontology_operations(planning)
        ontology_targets = (
            OntologyPlanTargets(
                json.loads(os.environ.get("BUSINESS_ONTOLOGY_PLAN_TARGETS", "[]"))
            ),
            OntologyTargets(
                json.loads(os.environ.get("BUSINESS_ONTOLOGY_CREATION_TARGETS", "[]"))
            ),
        )
    # Explicit opt-in: deployment applies the migration separately; startup only
    # verifies it. The existing owner pool and authorization transaction are reused.
    team_repository = None
    team_targets = ()
    if os.environ.get("TEAM_DEFINITIONS_ENABLED") == "true":
        from .team_definition_postgres import PostgresTeamDefinitionRepository
        from .workbench_team import TeamTargets

        team_repository = PostgresTeamDefinitionRepository(
            business_problems.problems.pool
        )
        team_repository.compatibility(
            Path(__file__).parents[2] / "migrations/0051_team_definition.sql"
        )
        team_targets = (TeamTargets(),)

    fixed_work_path = None
    fixed_work_preview_enabled = (
        os.environ.get("FIXED_WORK_NATURAL_PREVIEW_ENABLED") == "true"
    )
    if (
        fixed_work_preview_enabled
        and os.environ.get("FIXED_WORK_AUTHORING_ENABLED") != "true"
    ):
        raise ValueError("FIXED_WORK_PREVIEW_AUTHORING_REQUIRED")
    from .workbench_fixed_work import FixedWorkAuthoringOwner
    from .workbench_fixed_work_preview import fixed_work_preview_operations

    fixed_work_activity_enabled = False
    fixed_work_activity_read_enabled = (
        os.environ.get("FIXED_WORK_ACTIVITY_READ_ENABLED") == "true"
    )
    if (
        fixed_work_activity_read_enabled
        and os.environ.get("FIXED_WORK_ACTIVITY_ENABLED") != "true"
    ):
        raise ValueError("FIXED_WORK_ACTIVITY_READ_REQUIRES_ACTIVITY")
    from .fixed_work_activity_read import fixed_work_activity_read_operations

    if (
        os.environ.get("FIXED_WORK_ACTIVITY_ENABLED") == "true"
        and os.environ.get("FIXED_WORK_AUTHORING_ENABLED") != "true"
    ):
        raise ValueError("FIXED_WORK_ACTIVITY_AUTHORING_REQUIRED")
    if os.environ.get("FIXED_WORK_AUTHORING_ENABLED") == "true":
        from .fixed_work_authoring import AuthoringPolicy
        from .fixed_work_authoring_postgres import (
            compatibility as fixed_work_compatibility,
        )
        from .workbench_fixed_work import (
            fixed_work_operations as build_fixed_work_operations,
        )

        if team_repository is None:
            raise ValueError("FIXED_WORK_TEAM_OWNER_REQUIRED")
        fixed_work_path = os.environ.get("FIXED_WORK_AUTHORING_POLICY_PATH", "")
        AuthoringPolicy.load(fixed_work_path)
        with business_problems.problems.pool.connection() as connection:
            fixed_work_compatibility(connection)
        if os.environ.get("FIXED_WORK_ACTIVITY_ENABLED") == "true":
            from .fixed_work_trigger_postgres import compatible as trigger_compatible
            from .workbench_fixed_work import FixedWorkAuthoringOwner
            from .workbench_fixed_work_activity import fixed_work_activity_operations

            with business_problems.problems.pool.connection() as connection:
                trigger_compatible(connection)
            fixed_work_activity_enabled = True

    capability_repository = None
    capability_targets = ()
    if os.environ.get("BUSINESS_CAPABILITIES_ENABLED") == "true":
        from .business_capability_postgres import PostgresBusinessCapabilityRepository
        from .workbench_business_capability import CapabilityTargets

        capability_repository = PostgresBusinessCapabilityRepository(
            business_problems.problems.pool
        )
        capability_repository.compatibility(
            Path(__file__).parents[2] / "migrations/0052_business_capability.sql"
        )
        from .business_capability_publication_postgres import (
            CapabilityPublicationRepository,
        )

        CapabilityPublicationRepository(business_problems.problems.pool).compatibility(
            Path(__file__).parents[2]
            / "migrations/0053_business_capability_publication.sql"
        )
        from .capability_catalogue_preferences import (
            compatibility as preferences_compatibility,
        )

        with business_problems.problems.pool.connection() as connection:
            preferences_compatibility(connection)
        capability_targets = (CapabilityTargets(),)

    business_process_repository = None
    business_process_targets = ()
    if os.environ.get("BUSINESS_PROCESS_DEFINITIONS_ENABLED") == "true":
        from .business_process_postgres import PostgresBusinessProcessRepository
        from .workbench_business_process import (
            BusinessProcessTargets,
            business_process_operations,
        )

        business_process_repository = PostgresBusinessProcessRepository(
            business_problems.problems.pool
        )
        business_process_repository.compatibility(
            Path(__file__).parents[2] / "migrations/0056_business_process.sql"
        )
        from .business_process_publication_postgres import (
            BusinessProcessPublicationRepository,
        )

        BusinessProcessPublicationRepository(
            business_problems.problems.pool
        ).compatibility(
            Path(__file__).parents[2]
            / "migrations/0057_business_process_publication.sql"
        )
        from .business_process_relations_postgres import (
            BusinessProcessRelationRepository,
        )

        BusinessProcessRelationRepository(
            business_problems.problems.pool
        ).compatibility(
            Path(__file__).parents[2]
            / "migrations/0058_business_capability_relations.sql"
        )
        from .business_process_relation_withdrawals import (
            BusinessRelationWithdrawalRepository,
        )

        BusinessRelationWithdrawalRepository(
            business_problems.problems.pool
        ).compatibility(
            Path(__file__).parents[2]
            / "migrations/0059_business_relation_withdrawals.sql"
        )
        business_process_targets = (BusinessProcessTargets(),)

    tool_definition_repository = None
    tool_definition_targets = ()
    if os.environ.get("TOOL_DEFINITIONS_ENABLED") == "true":
        from .tool_definition_postgres import PostgresToolDefinitionRepository
        from .workbench_tool_definitions import (
            ToolDefinitionTargets,
            tool_definition_operations,
        )

        tool_definition_repository = PostgresToolDefinitionRepository(
            business_problems.problems.pool
        )
        tool_definition_repository.compatibility(
            Path(__file__).parents[2] / "migrations/0061_tool_definitions.sql"
        )
        tool_definition_targets = (ToolDefinitionTargets(),)

    from .resource_definition_management import DefinitionTargets
    from .resource_management import ManagementTargets
    from .workbench_model_directory import ModelReadTargets
    from .workbench_workflow_authoring import (
        WorkflowAuthoringTargets,
        authoring_operations,
    )
    from .workbench_workflow_policy import policy_publication_operations

    question_targets = ()
    if fixed_question_composition is not None:
        from .fixed_question_composition import FixedQuestionComposition
        from .fixed_question_grants import QuestionGrantTargets
        from .fixed_question_store import FixedQuestionStore

        if not isinstance(fixed_question_composition, FixedQuestionComposition):
            raise ValueError("FIXED_QUESTION_COMPOSITION_REQUIRED")
        with business_problems.problems.pool.connection() as connection:
            FixedQuestionStore.compatible(connection)
        question_targets = (QuestionGrantTargets(),)

    grant_targets = WorkbenchGrantTargetValidator(
        business_problems.problems,
        agent_definitions,
        employee_definitions,
        additional=(ManagementTargets(), DefinitionTargets())
        + question_targets
        + ((WorkflowAuthoringTargets(),) if workflows is not None else ())
        + team_targets
        + capability_targets
        + business_process_targets
        + tool_definition_targets
        + (
            (ModelReadTargets(model_repository),)
            if model_repository is not None
            else ()
        )
        + ontology_targets
        + ((PreparedResourceTargets(),) if prepared_resource_services else ())
        + (
            (PreparedExecutionGrantTargets(),)
            if prepared_execution_coordinator is not None
            else ()
        )
        + (
            (
                DraftAssistanceGrantTargetValidator(
                    draft_assistance.repository,
                    model_target_validator=model_grant_target_validator,
                ),
            )
            if draft_assistance is not None
            else ()
        )
        + (
            (
                PlanningGrantTargetValidator(
                    planning_invocations.profile
                    if planning_invocations is not None
                    else None
                ),
            )
            if planning is not None
            else ()
        )
        + (
            ProviderUsageGrantTargetValidator(
                understanding=draft_assistance.repository
                if draft_assistance is not None
                else None,
                planning=PostgresPlanningInvocations(planning.repository)
                if planning_invocations is not None
                else None,
            ),
        ),
    )
    foundation = build_authority_foundation(
        runtime,
        BrowserSessionPolicy(
            login_nonce_lifetime=timedelta(minutes=5),
            idle_lifetime=timedelta(minutes=30),
            absolute_lifetime=timedelta(hours=8),
            csrf_lifetime=timedelta(minutes=10),
        ),
        target_validator=grant_targets,
    )
    try:
        authorizer = WorkbenchOwnerAuthorization(
            foundation.generation_controller,
            foundation.repository,
            foundation.grants.authorization,
        )
        if draft_assistance is not None:
            draft_assistance.authorization = GrantAdministrationDraftAuthorization(
                foundation.grants,
                authorizer,
                clock=foundation.grants.clock,
            )
        delegation_routes = ()
        task_binding = None
        delegation = planning_admission = owned_business = None
        if (
            draft_assistance is not None
            and planning_invocations is not None
            and hasattr(draft_assistance.transport, "configuration")
            and hasattr(planning_invocations.provider, "configuration")
        ):
            from .task_delegation import TaskDelegationService, configured_limits
            from .task_delegation_api import install_task_delegation_routes

            configurations = {
                "understanding": configured_limits(
                    draft_assistance.profile,
                    draft_assistance.transport.configuration,
                    draft_assistance.budget,
                ),
                "planning": configured_limits(
                    planning_invocations.provider.transport_profile,
                    planning_invocations.provider.configuration,
                    planning_invocations.budget.owner,
                    planning=True,
                ),
            }
            draft_assistance.budget.delegation_configuration = configurations[
                "understanding"
            ]
            planning_invocations.budget.owner.delegation_configuration = configurations[
                "planning"
            ]
            delegation = TaskDelegationService(
                foundation.grants,
                configurations,
                timeout_source=(
                    planning_invocations.provider.transport_profile,
                    planning_invocations.provider.configuration,
                    planning_invocations.budget.owner,
                ),
            )
            delegation.migrate()
            from dataclasses import replace

            from .task_development import prepare_planning_admission

            planning_invocations = replace(
                planning_invocations,
                admission_factory=lambda context: (
                    lambda request: prepare_planning_admission(
                        delegation, context, request
                    )
                ),
            )
            from .task_delegation import record_created_object

            task_binding = record_created_object
            delegation_routes = (install_task_delegation_routes(delegation),)
            if os.environ.get("CONTEXT_CALL_ADMISSION_ENABLED") == "true":
                from .context_call_admission import ContextCallAdmission
                from .context_call_admission_api import install_context_call_admission

                admission = ContextCallAdmission(
                    delegation, configurations["understanding"]
                )
                admission.migrate()
                experience_path = os.environ.get("F3_CONVERSATION_EXPERIENCE_POLICY")
                if experience_path:
                    from .conversation_experience_admission import (
                        ConversationExperienceAdmission,
                    )

                    admission.experience = ConversationExperienceAdmission(
                        experience_path, configurations["understanding"]
                    )
                from .planning_call_admission import (
                    BoundPlanningAdmission,
                    PlanningCallAdmission,
                )

                planning_admission = PlanningCallAdmission(
                    delegation, configurations["planning"]
                )
                planning_admission.migrate()
                if os.environ.get("F3_CONVERSATION_PLANNING_ENABLED") == "true":
                    from .conversation_planning_admission import (
                        ConversationPlanningAdmission,
                    )

                    planning_admission.conversation_experience = (
                        ConversationPlanningAdmission(
                            admission, configurations["planning"]
                        )
                    )
                    from .conversation_planning_recovery import (
                        migrate as migrate_recovery,
                    )

                    migrate_recovery(planning_admission)
                    from .conversation_work_authorization import (
                        ConversationWorkAuthorization,
                    )

                    authorizer.conversation_work_authorization = (
                        ConversationWorkAuthorization(planning_admission)
                    )
                admission.planning = planning_admission
                planning_invocations = replace(
                    planning_invocations,
                    exact_admission_factory=lambda context: BoundPlanningAdmission(
                        planning_admission, context
                    ),
                )
                from .development_draft_admission import bind_created_object as bind_d12

                task_binding = bind_d12(admission, task_binding)
                draft_assistance.authorization.context_admission = admission
                draft_assistance.budget.context_admission = admission
                if conversation_routing is not None:
                    from .conversation_relation_admission import (
                        configure as configure_routing,
                    )

                    configure_routing(
                        conversation_routing,
                        admission,
                        foundation.grants,
                        authorizer,
                        os.environ.get("F3_CONVERSATION_RELATION_POLICY", ""),
                    )
                if conversation_adoption is not None:
                    if conversation_routing is None:
                        raise ValueError("UNDERSTANDING_ADOPTION_PREDECESSOR_REQUIRED")
                    from .understanding_adoption_admission import (
                        configure as configure_adoption,
                    )
                    from .understanding_adoption_postgres import (
                        migrate as migrate_adoption,
                    )

                    configure_adoption(
                        conversation_adoption,
                        admission,
                        conversation_routing.authorization.context_admission,
                        foundation.grants,
                        authorizer,
                        os.environ.get("F3_UNDERSTANDING_ADOPTION_POLICY", ""),
                    )
                    migrate_adoption(conversation_adoption.repository)
                if conversation_source_adoption is not None:
                    if (
                        conversation_adoption is None
                        or conversation_adoption.profile.adapter_revision
                        != "v3-relation-adoption"
                        or conversation_source_adoption.profile.adapter_revision
                        != "v3-relation-adoption-source"
                    ):
                        raise ValueError("UNDERSTANDING_SOURCE_PREDECESSOR_REQUIRED")
                    configure_adoption(
                        conversation_source_adoption,
                        admission,
                        conversation_adoption.authorization.context_admission,
                        foundation.grants,
                        authorizer,
                        os.environ.get("F3_UNDERSTANDING_SOURCE_ADOPTION_POLICY", ""),
                    )
                if conversation_typed_answers is not None:
                    if (
                        conversation_source_adoption is None
                        or conversation_typed_answers.profile.adapter_revision
                        != "v3-relation-adoption-source-answers"
                    ):
                        raise ValueError("TYPED_QUESTION_PREDECESSOR_REQUIRED")
                    configure_adoption(
                        conversation_typed_answers,
                        admission,
                        conversation_source_adoption.authorization.context_admission,
                        foundation.grants,
                        authorizer,
                        os.environ.get("F3_TYPED_QUESTION_ANSWER_POLICY", ""),
                    )
                if conversation_structured_understanding is not None:
                    if (
                        conversation_typed_answers is None
                        or conversation_typed_answers.profile.adapter_revision
                        != "v3-relation-adoption-source-answers"
                        or (
                            conversation_structured_understanding.profile.adapter_revision
                            != "v4-structured-conversation"
                        )
                    ):
                        raise ValueError(
                            "STRUCTURED_UNDERSTANDING_PREDECESSOR_REQUIRED"
                        )
                    configure_adoption(
                        conversation_structured_understanding,
                        admission,
                        conversation_typed_answers.authorization.context_admission,
                        foundation.grants,
                        authorizer,
                        os.environ.get("F3_STRUCTURED_UNDERSTANDING_POLICY", ""),
                    )
                owned_business_path = os.environ.get("OWNED_BUSINESS_ADMISSION_POLICY")
                if owned_business_path:
                    from .owned_business_admission import (
                        OwnedBusinessAdmission,
                    )
                    from .owned_business_admission import (
                        bind_created_object as bind_owned_business,
                    )
                    from .owned_business_postgres import migrate as migrate_business
                    from .owned_business_retained_history import configured_paths

                    owned_business = OwnedBusinessAdmission(
                        admission,
                        owned_business_path,
                        retained_history_paths=configured_paths(
                            os.environ.get("OWNED_BUSINESS_RETAINED_HISTORY_POLICIES")
                        ),
                    )
                    if owned_business.policy.enabled:
                        migrate_business(admission.repository)
                        admission.owned_business = owned_business
                        planning_invocations.budget.owner.owned_business = (
                            owned_business.work_reader
                        )
                        task_binding = bind_owned_business(owned_business, task_binding)
                if catalogue_dialogue_composition is not None:
                    from .catalogue_dialogue_runtime import CatalogueDialogueComposition

                    if not isinstance(
                        catalogue_dialogue_composition, CatalogueDialogueComposition
                    ):
                        raise ValueError("DIALOGUE_TYPED_COMPOSITION_REQUIRED")
                    task_binding = catalogue_dialogue_composition.before_routes(
                        admission,
                        conversation_structured_understanding,
                        foundation.grants,
                        authorizer,
                        task_binding,
                        planning_invocations.budget.owner,
                    )

                from .context_admission_registry import ContextAdmissionRegistry
                from .context_readmission_plan import configured_plan
                from .conversation_history_access import install_history_access

                admission_registry = ContextAdmissionRegistry(
                    admission,
                    planning_admission,
                    (
                        conversation_routing,
                        conversation_adoption,
                        conversation_source_adoption,
                        conversation_typed_answers,
                        conversation_structured_understanding,
                        *(
                            (catalogue_dialogue_composition.service,)
                            if catalogue_dialogue_composition is not None
                            else ()
                        ),
                    ),
                    subject_owners=getattr(
                        catalogue_dialogue_composition, "subject_admission_owners", None
                    ),
                    readmission_plan=configured_plan(
                        os.environ.get("CONTEXT_CALL_READMISSION_PLAN"),
                        os.environ.get("CONTEXT_CALL_READMISSION_PLAN_SHA256"),
                    ),
                )
                delegation_routes += (
                    install_context_call_admission(admission_registry),
                    install_history_access(
                        admission,
                        authorizer,
                        catalogue=(
                            catalogue_dialogue_composition.service
                            if catalogue_dialogue_composition is not None
                            else None
                        ),
                    ),
                )

        roots_path = os.environ.get("BOUNDED_TASK_AUTHORIZATION_ROOTS")
        if roots_path:
            from .bounded_task_bootstrap import install_task_authorization
            from .task_delegation import TaskDelegationService

            if delegation is None:
                delegation = TaskDelegationService(foundation.grants, {})
                delegation.migrate()
            delegation_routes += (
                install_task_authorization(
                    roots_path, delegation, planning_admission, planning_invocations
                ),
            )

        if delegation is not None and task_binding is not None:
            creation = getattr(
                delegation.repository, "initial_case_creation_bindings", ()
            )
            if creation:
                from .initial_case_creation import bind_created_object

                task_binding = bind_created_object(
                    task_binding,
                    creation,
                    sales_supplement_enabled=sales_supplement_candidate
                    and sales_v2_candidate,
                )

        test_read_installers = ()
        test_read_path = os.environ.get("TEST_RESOURCE_READ_POLICY")
        if test_read_path:
            from .test_resource_read_access import install_test_read_access
            from .test_resource_read_policy import TestReadPolicy

            test_read_installers = (
                install_test_read_access(
                    TestReadPolicy.load(test_read_path), foundation.grants, authorizer
                ),
            )

        resource_automation = None
        resource_automation_routes = ()
        automation_path = os.environ.get("RESOURCE_PREPARATION_POLICY")
        if automation_path:
            if planning is None or not prepared_resource_services:
                raise AuthorityError("RESOURCE_POLICY_DEPENDENCIES_REQUIRED")
            from .resource_automation import (
                ResourceAutomation,
            )
            from .resource_automation import (
                migrate as migrate_automation,
            )
            from .resource_automation import (
                operations as resource_automation_operations,
            )
            from .resource_automation_policy import AutomationPolicy

            policy = AutomationPolicy.load(automation_path)
            resource_automation = ResourceAutomation(
                policy,
                foundation.grants,
                planning,
                prepared_resource_services,
                employee_definitions,
                sales_v2_candidate=sales_v2_candidate,
            )
            resource_automation.owned_business = (
                getattr(
                    getattr(draft_assistance.authorization, "context_admission", None),
                    "owned_business",
                    None,
                )
                if draft_assistance is not None
                else None
            )
            with foundation.repository.connection_scope() as c:
                migrate_automation(c)
            resource_automation_routes = resource_automation_operations(
                resource_automation
            )

        continuation_routes = ()
        continuation_path = os.environ.get("READONLY_CONTINUATION_POLICY")
        if continuation_path:
            if resource_automation is None or prepared_execution_coordinator is None:
                raise AuthorityError("READONLY_CONTINUATION_DEPENDENCIES_REQUIRED")
            from .readonly_continuation import ReadonlyContinuation
            from .readonly_continuation import operations as continuation_operations
            from .readonly_continuation_policy import ReadonlyContinuationPolicy

            continuation = ReadonlyContinuation(
                resource_automation,
                ReadonlyContinuationPolicy.load(continuation_path),
                prepared_execution_coordinator,
            )
            resource_automation.continuation = continuation
            continuation_routes = continuation_operations(continuation)

        current_work_routes = ()
        if os.environ.get("CURRENT_WORK_DIRECTORY_ENABLED") == "true":
            if prepared_execution_coordinator is None:
                raise AuthorityError("CURRENT_WORK_DIRECTORY_DEPENDENCIES_REQUIRED")
            from .workbench_current_work import operations as current_work_operations

            current_work_routes = current_work_operations(
                WorkbenchCursorCodec(foundation.continuation_owner.signing_key),
                delivery_acceptance_enabled=os.environ.get(
                    "PREPARED_DELIVERY_ACCEPTANCE_ENABLED"
                )
                == "true",
            )

        directory_routes = ()
        directory_installers = ()
        if prepared_resource_services:
            from .workbench_resource_directory import install_directory
            from .workbench_resource_directory import operations as directory_operations

            directory_installers = (
                install_directory(
                    prepared_resource_services,
                    WorkbenchCursorCodec(foundation.continuation_owner.signing_key),
                    authorizer,
                    workflows,
                ),
            )
            directory_routes = directory_operations(
                prepared_resource_services,
                WorkbenchCursorCodec(foundation.continuation_owner.signing_key),
                workflows,
            )

        definition_manager = None
        definition_path = os.environ.get("RESOURCE_DEFINITION_MANAGEMENT_POLICY")
        if definition_path:
            if not prepared_resource_services or not all(
                k in prepared_resource_services for k in ("agent", "knowledge")
            ):
                raise AuthorityError("DEFINITION_MANAGEMENT_DEPENDENCIES_REQUIRED")
            from .resource_definition_management import (
                DefinitionManagement,
                DefinitionPolicy,
                install_definitions,
            )

            definition_policy = DefinitionPolicy.model_validate_json(
                Path(definition_path).read_text()
            )
            definition_manager = DefinitionManagement(
                prepared_resource_services, definition_policy, foundation.grants
            )
            directory_installers += (
                install_definitions(definition_manager, authorizer),
            )

        maintenance_access_path = os.environ.get("CAPABILITY_TOOL_MAINTENANCE_POLICY")
        maintenance_access_pin = os.environ.get(
            "CAPABILITY_TOOL_MAINTENANCE_POLICY_SHA256"
        )
        if bool(maintenance_access_path) != bool(maintenance_access_pin):
            raise AuthorityError("MAINTENANCE_POLICY_PIN_REQUIRED")
        if maintenance_access_path:
            from hashlib import sha256

            from .capability_tool_maintenance import MaintenanceAccess
            from .capability_tool_maintenance_api import install_maintenance_access
            from .capability_tool_maintenance_policy import (
                MaintenancePolicy as AccessPolicy,
            )
            from .workbench_business_capability import CapabilityReferences

            access_path = Path(maintenance_access_path)
            if not access_path.is_absolute():
                raise AuthorityError("MAINTENANCE_POLICY_PIN_INVALID")
            access_bytes = access_path.read_bytes()
            if sha256(access_bytes).hexdigest() != maintenance_access_pin:
                raise AuthorityError("MAINTENANCE_POLICY_PIN_INVALID")
            maintenance_access_policy = AccessPolicy.model_validate_json(access_bytes)
            if maintenance_access_policy.enabled:
                if capability_repository is None or tool_definition_repository is None:
                    raise AuthorityError("MAINTENANCE_ADAPTER_DEPENDENCY_REQUIRED")
                directory_installers += (
                    install_maintenance_access(
                        MaintenanceAccess(
                            maintenance_access_policy,
                            foundation.grants,
                            tool_definition_repository,
                            capability_repository,
                            CapabilityReferences(
                                employee_definitions,
                                prepared_resource_services or {},
                                workflows,
                                tool_definition_repository,
                            ),
                        ),
                        authorizer,
                    ),
                )

        ontology_management_path = os.environ.get("BUSINESS_ONTOLOGY_MANAGEMENT_POLICY")
        if ontology_management_path:
            if not ontology_enabled:
                raise AuthorityError("ONTOLOGY_MANAGEMENT_DEPENDENCY_REQUIRED")
            from .ontology_management import OntologyManagement
            from .ontology_management_api import install_ontology_management
            from .ontology_management_policy import MaintenancePolicy

            ontology_management_policy = MaintenancePolicy.model_validate_json(
                Path(ontology_management_path).read_text()
            )
            directory_installers += (
                install_ontology_management(
                    OntologyManagement(ontology_management_policy, foundation.grants),
                    authorizer,
                ),
            )

        resource_manager = None
        selected_upgrade_routes = ()
        management_path = os.environ.get("RESOURCE_MANAGEMENT_POLICY")
        if management_path and prepared_resource_services:
            from .resource_management import (
                ManagementPolicy,
                ResourceManagement,
                install_management,
            )

            management_policy = ManagementPolicy.model_validate_json(
                Path(management_path).read_text()
            )
            resource_manager = ResourceManagement(
                prepared_resource_services,
                management_policy,
                foundation.grants,
                sales_v2_candidate=sales_v2_candidate,
                prepared_handoff_enabled=sales_supplement_candidate
                and sales_v2_candidate,
            )
            directory_installers += (install_management(resource_manager, authorizer),)

        tool_test_path = os.environ.get("MCP_PUBLISHED_TOOL_TEST_POLICY")
        if tool_test_path:
            from .mcp_tool_test_api import install as install_tool_tests
            from .mcp_tool_test_owner import ToolTestOwner
            from .mcp_tool_test_policy import ToolTestPolicy
            from .mcp_tool_test_postgres import (
                ToolTestTargets,
            )
            from .mcp_tool_test_postgres import (
                compatible as tool_tests_compatible,
            )

            tool_policy = ToolTestPolicy.load(tool_test_path)
            if tool_policy.enabled:
                if resource_manager is None:
                    raise AuthorityError("MCP_TOOL_TEST_MANAGEMENT_REQUIRED")
                with foundation.repository.connection_scope() as c:
                    tool_tests_compatible(c)
                grant_targets.additional += (ToolTestTargets(),)
                directory_installers += (
                    install_tool_tests(
                        ToolTestOwner(tool_test_path, resource_manager, authorizer)
                    ),
                )

        tool_contract_testing = None
        tool_contract_path = os.environ.get("TOOL_CONTRACT_TEST_POLICY")
        if tool_contract_path:
            from .tool_contract_testing import ToolContractTesting

            tool_contract_testing = ToolContractTesting(
                tool_contract_path, resource_manager
            )

        tool_source_testing = None
        tool_source_path = os.environ.get("TOOL_SOURCE_TEST_POLICY")
        if tool_source_path:
            from .tool_source_testing import ToolSourceTesting

            if tool_definition_repository is None:
                raise AuthorityError("TOOL_SOURCE_REPOSITORY_REQUIRED")
            tool_source_testing = ToolSourceTesting(
                tool_source_path, tool_definition_repository
            )

        if os.environ.get("SELECTED_RESOURCE_UPGRADES_ENABLED") == "true":
            if resource_manager is None or capability_repository is None:
                raise AuthorityError("SELECTED_UPGRADE_DEPENDENCIES_REQUIRED")
            from .resource_upgrade_batch_postgres import UpgradeBatchRepository
            from .resource_upgrade_coordinator import SelectedUpgradeCoordinator
            from .resource_upgrade_owners import SelectedUpgradeOwners
            from .resource_upgrade_preview import SelectedUpgradePreview
            from .workbench_business_capability import (
                CapabilityOwner,
                CapabilityReferences,
            )
            from .workbench_employee import EmployeeDefinitionCommandOwnerAdapter
            from .workbench_resource_upgrade import (
                operations as selected_upgrade_operations,
            )

            UpgradeBatchRepository(capability_repository.pool).compatibility(
                Path(__file__).parents[2] / "migrations/0060_resource_upgrade_batch.sql"
            )
            references = CapabilityReferences(
                employee_definitions, prepared_resource_services, workflows
            )
            capability_owner = CapabilityOwner(
                capability_repository,
                references,
                WorkbenchCursorCodec(foundation.continuation_owner.signing_key),
            )
            selected_upgrade_routes = selected_upgrade_operations(
                SelectedUpgradeCoordinator(
                    SelectedUpgradePreview(
                        prepared_resource_services["skill"],
                        employee_definitions,
                        capability_repository,
                        references,
                        knowledge_service=prepared_resource_services.get("knowledge")
                        if definition_manager
                        else None,
                    ),
                    SelectedUpgradeOwners(
                        resource_manager,
                        EmployeeDefinitionCommandOwnerAdapter(
                            employee_definitions, prepared_resource_reads=True
                        ),
                        capability_owner,
                        definitions=definition_manager,
                    ),
                )
            )

        source_review_routes = ()
        if os.environ.get("EXECUTION_SOURCE_REVIEW_ENABLED") == "true":
            from .execution_source_review import ReviewPolicy
            from .execution_source_review import operations as source_review_operations

            if not prepared_resource_services or prepared_execution_coordinator is None:
                raise AuthorityError("SOURCE_REVIEW_DEPENDENCIES_REQUIRED")
            source_review_routes = source_review_operations(
                prepared_resource_services,
                prepared_execution_coordinator,
                ReviewPolicy.load(os.environ.get("EXECUTION_SOURCE_REVIEW_POLICY")),
                sales_v2_candidate=sales_v2_candidate,
            )

        runtime_trace_routes = ()
        if os.environ.get("EMPLOYEE_EXECUTION_TRACE_ENABLED") == "true":
            from .employee_execution_trace import ObservationConfiguration
            from .employee_execution_trace import operations as trace_operations

            runtime_trace_routes = trace_operations(
                digital_employees,
                prepared_execution_coordinator,
                definitions=employee_definitions,
                configuration=ObservationConfiguration.load(
                    os.environ["EXECUTION_RUNTIME_OBSERVATION_CONFIGURATION"]
                ),
                sales_v2_candidate=sales_v2_candidate,
            )

        from .sales_supplement_composition import operations as supplement_operations

        sales_supplement_routes = supplement_operations(
            planning,
            prepared_resource_services,
            enabled=sales_supplement_candidate,
            sales_v2_candidate=sales_v2_candidate,
        )

        from .workbench_model_directory import operations as model_directory_operations

        if (
            conversation_routing is not None
            and getattr(conversation_routing.authorization, "context_admission", None)
            is None
        ):
            raise ValueError("CONVERSATION_ROUTING_ADMISSION_REQUIRED")
        correction_routes = ()
        correction_path = os.environ.get("OWNED_BUSINESS_ONTOLOGY_CORRECTION_POLICY")
        if correction_path:
            from .ontology_action_correction import operations as correction_operations
            from .ontology_action_correction_policy import CorrectionPolicy
            from .ontology_action_correction_postgres import (
                migrate as migrate_corrections,
            )

            CorrectionPolicy.load(correction_path)
            if owned_business is None or not owned_business.policy.enabled:
                raise ValueError("ONTOLOGY_CORRECTION_OWNED_BUSINESS_REQUIRED")
            migrate_corrections(foundation.repository)
            correction_routes = correction_operations(owned_business, correction_path)
        fixed_work_source_owner = None
        fixed_work_source_routes = ()
        if os.environ.get("FIXED_WORK_SOURCE_ENABLED") == "true":
            if (
                fixed_work_path is None
                or owned_business is None
                or not owned_business.policy.enabled
            ):
                raise ValueError("FIXED_WORK_SOURCE_OWNERS_REQUIRED")
            if os.environ.get("F3_CONVERSATION_PLANNING_ENABLED") != "true":
                raise ValueError("FIXED_WORK_SOURCE_CONVERSATION_REQUIRED")
            from .fixed_work_sources_postgres import compatible as source_compatible
            from .workbench_fixed_work_source import (
                FixedWorkSourceOwner,
                source_operations,
            )

            # Installation explicitly migrates 0073; startup only verifies it.
            with business_problems.problems.pool.connection() as connection:
                source_compatible(connection)
            fixed_work_source_owner = FixedWorkSourceOwner(
                FixedWorkAuthoringOwner(fixed_work_path, foundation.grants.clock),
                owned_business,
                business_problems.problems,
            )
            fixed_work_source_routes = source_operations(
                fixed_work_source_owner, enabled=True
            )
        if os.environ.get("FIXED_WORK_SUCCESSION_ENABLED") == "true":
            if fixed_work_source_owner is None:
                raise ValueError("FIXED_WORK_SUCCESSION_SOURCE_OWNER_REQUIRED")
            from .fixed_work_succession_postgres import (
                compatible as succession_compatible,
            )
            from .workbench_fixed_work_succession import (
                operations as succession_operations,
            )

            with business_problems.problems.pool.connection() as connection:
                succession_compatible(connection)
            fixed_work_source_routes += succession_operations(fixed_work_source_owner)
        fixed_chat_path = os.environ.get("FIXED_CHAT_READ_POLICY")
        if fixed_chat_path:
            from .fixed_chat_api import install_fixed_chat
            from .fixed_chat_read_policy import FixedChatReadPolicy

            if resource_automation is None or fixed_work_source_owner is None:
                raise ValueError("FIXED_CHAT_READ_OWNERS_REQUIRED")
            fixed_chat_policy = FixedChatReadPolicy.load(
                fixed_chat_path, os.environ.get("FIXED_CHAT_READ_POLICY_SHA256")
            )
            directory_installers += (
                install_fixed_chat(
                    fixed_chat_policy,
                    authorizer,
                    resource_automation,
                    WorkbenchCursorCodec(foundation.continuation_owner.signing_key),
                    question_composition=fixed_question_composition,
                ),
            )
        elif fixed_question_composition is not None:
            raise ValueError("FIXED_QUESTION_CHAT_READ_OWNERS_REQUIRED")
        # No policy means no management authority; self metadata/readback remain
        # session-scoped. An explicit pin is mandatory when enabling writes.
        from .account_maintenance import AccountMaintenance, ManagementPolicy
        from .account_maintenance_api import install_account_maintenance

        account_path = os.environ.get("WORKBENCH_ACCOUNT_MAINTENANCE_POLICY")
        account_sha = os.environ.get("WORKBENCH_ACCOUNT_MAINTENANCE_POLICY_SHA256")
        if bool(account_path) != bool(account_sha):
            raise AuthorityError("ACCOUNT_POLICY_INVALID")
        account_policy = (
            ManagementPolicy.load(account_path, account_sha) if account_path else None
        )
        directory_installers += (
            install_account_maintenance(
                AccountMaintenance(foundation.sessions, authorizer, account_policy)
            ),
        )
        application = create_workbench_bff(
            foundation.sessions,
            authorizer,
            WorkbenchBffPolicy(
                allowed_host,
                allowed_origin,
                route_body_limits=(
                    tuple(
                        (
                            "/api/workbench/v1/resource-management/"
                            + kind
                            + "/import-preview",
                            10 * 1024 * 1024,
                        )
                        for kind in ("skill", "mcp")
                    )
                    if management_path
                    else ()
                )
                + (
                    tuple(
                        ("/api/workbench/v1/tool-definitions/" + suffix, 200000)
                        for suffix in ("import-preview", "imports")
                    )
                    if tool_definition_repository is not None
                    else ()
                ),
            ),
            **(
                {"conversation_database_url": owner_database_url}
                if os.environ.get("PRIVATE_CONVERSATIONS_ENABLED") == "true"
                else {}
            ),
            grant_administration=foundation.grants,
            operations=(
                *(
                    model_directory_operations(
                        model_repository,
                        WorkbenchCursorCodec(foundation.continuation_owner.signing_key),
                    )
                    if model_repository is not None
                    else ()
                ),
                *sales_supplement_routes,
                *source_review_routes,
                *runtime_trace_routes,
                *resource_automation_routes,
                *continuation_routes,
                *correction_routes,
                *fixed_work_source_routes,
                *directory_routes,
                *current_work_routes,
                *ontology_operations,
                *(
                    prepared_resource_operations(
                        prepared_resource_services,
                        skill_successor_enabled=sales_supplement_candidate
                        and sales_v2_candidate,
                    )
                    if prepared_resource_services
                    else ()
                ),
                *(
                    prepared_execution_operations(
                        prepared_execution_coordinator,
                        delivery_acceptance_enabled=os.environ.get(
                            "PREPARED_DELIVERY_ACCEPTANCE_ENABLED"
                        )
                        == "true",
                        sales_v2_candidate=sales_v2_candidate,
                        typed_settlement_reader=(
                            settlement_reader_for_services(
                                conversation_typed_answers,
                                conversation_structured_understanding,
                            )
                        ),
                    )
                    if prepared_execution_coordinator is not None
                    else ()
                ),
                *(
                    planning_operations(
                        planning,
                        employee_definitions,
                        resource_automation=resource_automation,
                    )
                    if planning is not None
                    else ()
                ),
                *business_problem_operations(
                    business_problems,
                    BusinessProblemCreateCoordinator(
                        foundation.grants,
                        clock=foundation.grants.clock,
                        identity_factory=foundation.grants.identity_factory,
                    ),
                    task_binding=task_binding,
                ),
                *agent_operations(
                    agent_definitions,
                    WorkbenchCursorCodec(foundation.continuation_owner.signing_key),
                ),
                *(
                    build_fixed_work_operations(
                        fixed_work_path,
                        foundation.grants.clock,
                        WorkbenchCursorCodec(foundation.continuation_owner.signing_key),
                    )
                    if fixed_work_path is not None
                    else ()
                ),
                *(
                    fixed_work_preview_operations(
                        FixedWorkAuthoringOwner(
                            fixed_work_path,
                            foundation.grants.clock,
                            WorkbenchCursorCodec(
                                foundation.continuation_owner.signing_key
                            ),
                        ),
                        enabled=True,
                    )
                    if fixed_work_preview_enabled
                    else ()
                ),
                *(
                    fixed_work_activity_operations(
                        FixedWorkAuthoringOwner(
                            fixed_work_path, foundation.grants.clock
                        ),
                        enabled=True,
                    )
                    if fixed_work_activity_enabled
                    else ()
                ),
                *(
                    fixed_work_activity_read_operations(
                        FixedWorkAuthoringOwner(
                            fixed_work_path, foundation.grants.clock
                        ),
                        resource_automation,
                        enabled=True,
                    )
                    if fixed_work_activity_read_enabled
                    else ()
                ),
                *employee_operations(
                    employee_definitions,
                    WorkbenchCursorCodec(foundation.continuation_owner.signing_key),
                    prepared_resource_reads=prepared_resource_services is not None,
                ),
                *(
                    team_operations(
                        team_repository,
                        employee_definitions,
                        WorkbenchCursorCodec(foundation.continuation_owner.signing_key),
                    )
                    if team_repository is not None
                    else ()
                ),
                *(
                    capability_operations(
                        capability_repository,
                        employee_definitions,
                        prepared_resource_services or {},
                        WorkbenchCursorCodec(foundation.continuation_owner.signing_key),
                        workflows,
                        tools=tool_definition_repository,
                    )
                    if capability_repository is not None
                    else ()
                ),
                *(
                    business_process_operations(
                        business_process_repository,
                        WorkbenchCursorCodec(foundation.continuation_owner.signing_key),
                        employees=employee_definitions,
                        services=prepared_resource_services or {},
                        tools=tool_definition_repository,
                    )
                    if business_process_repository is not None
                    else ()
                ),
                *(
                    tool_definition_operations(
                        tool_definition_repository,
                        WorkbenchCursorCodec(foundation.continuation_owner.signing_key),
                        testing=tool_contract_testing,
                        source_testing=tool_source_testing,
                    )
                    if tool_definition_repository is not None
                    else ()
                ),
                *selected_upgrade_routes,
                *digital_employee_operations(digital_employees),
                *employee_relation_operations(
                    employee_definitions,
                    digital_employees,
                    WorkbenchCursorCodec(foundation.continuation_owner.signing_key),
                ),
                *(workflow_operations(workflows) if workflows is not None else ()),
                *(
                    authoring_operations(
                        workflows,
                        prepared_resource_services,
                        policy_publication_enabled=os.environ.get(
                            "WORKFLOW_POLICY_PUBLICATION_ENABLED"
                        )
                        == "true",
                    )
                    if workflows is not None and prepared_resource_services
                    else ()
                ),
                *(
                    policy_publication_operations(
                        workflows,
                        prepared_resource_services,
                        enabled=os.environ.get("WORKFLOW_POLICY_PUBLICATION_ENABLED")
                        == "true",
                    )
                    if workflows is not None and prepared_resource_services
                    else ()
                ),
            ),
            **(
                {
                    "route_installers": (
                        directory_installers
                        + test_read_installers
                        + delegation_routes
                        + (
                            (
                                install_draft_assistance_routes(
                                    draft_assistance,
                                    conversation_structured_understanding
                                    or conversation_typed_answers
                                    or conversation_source_adoption
                                    or conversation_adoption
                                    or conversation_routing,
                                    retained_routing_services=(
                                        conversation_typed_answers,
                                        conversation_source_adoption,
                                        conversation_adoption,
                                        conversation_routing,
                                    )
                                    if conversation_structured_understanding is not None
                                    else (
                                        conversation_source_adoption,
                                        conversation_adoption,
                                        conversation_routing,
                                    )
                                    if conversation_typed_answers is not None
                                    else (
                                        conversation_adoption,
                                        conversation_routing,
                                    )
                                    if conversation_source_adoption is not None
                                    else (conversation_routing,)
                                    if conversation_adoption is not None
                                    else (),
                                ),
                            )
                            if draft_assistance is not None
                            else ()
                        )
                        + (
                            (
                                install_planning_invocations(
                                    planning_invocations.bind(
                                        planning, foundation.grants.authorization
                                    )
                                    if planning_invocations is not None
                                    else None,
                                    planning_unavailable_reason,
                                ),
                            )
                            if planning_v2_enabled
                            else ()
                        )
                    )
                }
                if directory_installers
                or test_read_installers
                or draft_assistance is not None
                or planning_v2_enabled
                else {}
            ),
        )
        if fixed_work_source_owner is not None:
            actions = getattr(application.state, "conversation_actions", None)
            if actions is None:
                raise ValueError("FIXED_WORK_SOURCE_CONVERSATION_REQUIRED")
            fixed_work_source_owner.conversations = actions.records
            application.state.fixed_work_source_owner = fixed_work_source_owner
        if resource_automation is not None:
            resource_automation.capability_contract_reader = getattr(
                application.state, "capability_execution_contract_reader", None
            )
        if (
            planning_admission is not None
            and capability_repository is not None
            and resource_automation is not None
        ):
            from .capability_planning_admission import source_reader

            planning_admission.capability_source_reader = source_reader(
                resource_automation,
                application.state.capability_execution_contract_reader,
                authorizer,
            )
        if (
            os.environ.get("F3_CONVERSATION_PLANNING_ENABLED") == "true"
            and resource_automation is not None
            and getattr(application.state, "conversation_actions", None) is not None
        ):
            from .conversation_relation_reader import reader as relation_reader
            from .conversation_source_input import source_reader

            application.state.conversation_relation_reader = relation_reader(
                application,
                authorizer,
                business_problems,
                application.state.conversation_actions,
            )
            from .conversation_source_access import ConversationSourceAccess

            owned_source_access = ConversationSourceAccess(
                resource_automation,
                authorizer,
                application.state.conversation_actions.records,
                draft_assistance,
            )
            application.state.conversation_source_access = owned_source_access
            if catalogue_dialogue_composition is not None:
                catalogue_dialogue_composition.after_actions(
                    application,
                    resource_automation,
                    application.state.conversation_actions,
                )
                owned_business = catalogue_dialogue_composition.owner

            application.state.conversation_source_input = source_reader(
                resource_automation,
                authorizer,
                application.state.conversation_actions.records,
                owned_access=owned_source_access,
            )
            if conversation_adoption is not None:
                from .draft_assistance_api import _payload
                from .understanding_adoption_application import (
                    UnderstandingAdoptionApplication,
                )
                from .understanding_adoption_reader import reader as initial_reader

                application.state.conversation_relation_reader = initial_reader(
                    application.state.conversation_relation_reader,
                    application.state.conversation_actions.records,
                    draft_assistance,
                    conversation_structured_understanding
                    or conversation_typed_answers
                    or conversation_source_adoption
                    or conversation_adoption,
                    retained=(
                        conversation_typed_answers,
                        conversation_source_adoption,
                        conversation_adoption,
                    )
                    if conversation_structured_understanding is not None
                    else (conversation_source_adoption, conversation_adoption)
                    if conversation_typed_answers is not None
                    else (conversation_adoption,)
                    if conversation_source_adoption is not None
                    else (),
                )
                adoption_source = source_reader(
                    resource_automation,
                    authorizer,
                    application.state.conversation_actions.records,
                    adoption=True,
                    owned_access=owned_source_access,
                )
                application.state.conversation_adoption_source_input = adoption_source

                def source_metadata(ctx, conv, message, *, connection=None):
                    raw = adoption_source(ctx, conv, message, connection=connection)
                    if raw is None:
                        return None
                    value = json.loads(raw)
                    return {
                        k: value[k]
                        for k in (
                            "source",
                            "sourceContentDigest",
                            "sourceSchema",
                            "name",
                        )
                    }

                adoption_owner = UnderstandingAdoptionApplication(
                    application.state.conversation_actions,
                    draft_assistance,
                    conversation_structured_understanding
                    or conversation_typed_answers
                    or conversation_source_adoption
                    or conversation_adoption,
                    application.state.conversation_draft_service_for,
                    application.state.conversation_relation_reader,
                    source_metadata,
                    _payload,
                    source_transaction=owned_source_access.authorizer.controller.protected_request,
                    retained=(
                        conversation_typed_answers,
                        conversation_source_adoption,
                        conversation_adoption,
                    )
                    if conversation_structured_understanding is not None
                    else (conversation_source_adoption, conversation_adoption)
                    if conversation_typed_answers is not None
                    else (conversation_adoption,)
                    if conversation_source_adoption is not None
                    else (),
                )
                application.state.understanding_adoption = adoption_owner
        if owned_business is not None and owned_business.policy.enabled:
            from .owned_business_creation_read import OwnedBusinessCreationRead
            from .owned_business_criterion_read import OwnedBusinessCriterionRead
            from .owned_business_planning_start_read import (
                OwnedBusinessPlanningStartRead,
            )

            application.state.owned_business_creation_read = OwnedBusinessCreationRead(
                owned_business, authorizer, business_problems.problems
            )
            application.state.owned_business_criterion_read = (
                OwnedBusinessCriterionRead(
                    owned_business, authorizer, business_problems.problems
                )
            )
            application.state.owned_business_planning_start_read = (
                OwnedBusinessPlanningStartRead(
                    owned_business, authorizer, business_problems.problems
                )
            )
        if continuation_path:
            continuation.capability_contract_reader = getattr(
                application.state, "capability_execution_contract_reader", None
            )
        if catalogue_dialogue_composition is not None:
            catalogue_dialogue_composition.require_configured(application)
        return WorkbenchComposition(application, foundation, managed_closeables)
    except Exception as error:
        from .draft_assistance_bootstrap import close_composition_owners

        close_composition_owners(
            (foundation, *reversed(managed_closeables)), original=error
        )
        raise
