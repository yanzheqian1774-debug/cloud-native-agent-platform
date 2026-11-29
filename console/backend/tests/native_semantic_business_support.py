# ruff: noqa: F401 -- Explicit reused lifecycle fixture dependencies.
"""Same-database lifecycle setup before the conversation selects any source.

Publication authority here is explicit isolated-fixture setup, never a product
approval. Admission, source selection and consumers use their real owners.
"""

from pathlib import Path
from types import SimpleNamespace as NS

from agent_console.digital_employee_definition import (
    CompositionMember,
    EmployeeRevision,
    MemberKind,
)
from agent_console.digital_employee_definition_postgres import (
    PostgresEmployeeDefinitionRepository,
)
from agent_console.execution_domain import ScopeIdentity
from agent_console.execution_postgres import PostgresExecutionAuthorityRepository
from agent_console.native_document_resource_bundle import resource_content
from agent_console.native_document_skill import (
    OPERATIONS,
    NativeRuleDocumentSkillExecutor,
)
from agent_console.native_semantic_document_skill import (
    NativeSemanticDocumentSkillExecutor,
)
from agent_console.ontology_postgres import migrate
from agent_console.ontology_service import OntologyService
from agent_console.plan_suggestion_domain import ExactReference
from agent_console.plan_suggestion_postgres import PostgresPlanningRepository
from agent_console.workbench_prepared_resources import PreparedResourceOwner
from test_document_rule_owner import rules
from test_native_document_tools import SOURCE
from test_ontology_lifecycle import ExactOntologyTestAuthority
from test_prepared_resource_owners import services

ROOT = Path(__file__).parents[1] / "migrations"


def configure_semantic_scope(e, result, policy, *, source, rule_factory):
    scope_name = next(d["scope"] for d in source["documents"] if d["role"] == "POLICY")
    refs = e.consumer_refs
    assert result["inputSource"]["source"] == refs["knowledge"].model_dump(mode="json")
    scope = e.context.scope
    employee = EmployeeRevision(
        ScopeIdentity(scope.tenant_id, scope.security_domain),
        "employee-definition:joint",
        "employee-revision:joint",
        "Synthetic document reviewer",
        ("Isolated test only",),
        tuple(
            CompositionMember(
                MemberKind("RUNTIME_PROFILE" if kind == "runtime" else kind.upper()),
                ref.resource_id,
                ref.revision_id,
                ref.digest,
            )
            for kind, ref in refs.items()
        ),
    )
    employees = PostgresEmployeeDefinitionRepository(e.repo)
    with e.repo.connection_scope() as c:
        value = employees.create_for_workbench(
            c,
            employee,
            expected_version=0,
            decision_id="isolated-setup",
            command_id="joint-employee-create",
            authorized=True,
        )
        for action in ("VALIDATE", "APPROVE", "PUBLISH"):
            value = employees.decide_for_workbench(
                c,
                employee.scope,
                employee.definition_id,
                employee.revision_id,
                employee.digest,
                action,
                expected_version=value["aggregateVersion"],
                decision_id="isolated-setup",
                command_id="joint-employee-" + action,
                authorized=True,
            )
    employee_ref = ExactReference(
        resource_id=employee.definition_id,
        revision_id=employee.revision_id,
        digest=employee.digest,
    )
    content = rule_factory(
        source=source,
        reference=refs["knowledge"].model_dump(),
        skill=refs["skill"].model_dump(),
    )
    content = content.model_copy(
        update={
            "scope": scope_name,
            "mappings": (
                content.mappings[0].model_copy(update={"code": "semantic_review"}),
            ),
            "rules": content.rules,
        }
    )
    revision = NativeSemanticDocumentSkillExecutor.revision
    content = content.model_copy(
        update={
            "actions": tuple(
                content.actions[0].model_copy(
                    update={
                        "executor_id": revision.executor_id,
                        "executor_revision": revision.executor_revision,
                        "executor_digest": revision.configuration_digest,
                        "operation": operation,
                    }
                )
                for operation in OPERATIONS
            )
        }
    )
    with e.repo.connection_scope() as c:
        migrate(c)
    digest = None
    for version, action in enumerate(
        ("CREATE", "VALIDATE", "TEST", "REVIEW", "PUBLISH")
    ):
        with e.repo.connection_scope() as c:
            owner = OntologyService(
                NS(
                    connection=c,
                    context=NS(
                        scope=scope,
                        principal_id="human:fixture-reviewer"
                        if version >= 3
                        else "human:fixture-author",
                    ),
                    authority=ExactOntologyTestAuthority(),
                )
            )
            value = owner.handle(
                action,
                "joint-rules",
                {
                    "request_key": "joint-" + action,
                    "expected_version": version,
                    "revision_id": "r1",
                    "digest": digest,
                    "content": content.model_dump(mode="json")
                    if version == 0
                    else None,
                    "reason": "Isolated setup only",
                },
            )
            if version == 0:
                digest = value["digest"]
    ontology = ExactReference(
        resource_id="joint-rules", revision_id="r1", digest=digest
    )
    selected = policy["scopes"][0]
    selected.update(
        employees=[employee_ref.model_dump()],
        agents=[refs["agent"].model_dump()],
        skills=[refs["skill"].model_dump()],
        runtimes=[refs["runtime"].model_dump()],
        operations=list(OPERATIONS),
        documentRules={
            "ontology": ontology.model_dump(),
            "mapping_code": "semantic_review",
            "source": refs["knowledge"].model_dump(),
            "scope": scope_name,
        },
    )
    e.consumer_employee, e.consumer_ontology = employee_ref, ontology
