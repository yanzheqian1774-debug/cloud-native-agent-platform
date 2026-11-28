# ruff: noqa: F403,F405 -- Reuse exact isolated publication setup symbols.
"""Fixture-only selected business source; not a model input/source-body claim."""

from owned_business_consumer_support import *


def configure_scope_for_business_selection(e, selected_business_source, policy):
    refs = e.consumer_refs
    assert selected_business_source["source"] == refs["knowledge"].model_dump(
        mode="json"
    )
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
    content = rules(
        source=SOURCE,
        reference=refs["knowledge"].model_dump(),
        skill=refs["skill"].model_dump(),
    )
    content = content.model_copy(
        update={
            "scope": "production",
            "mappings": (
                content.mappings[0].model_copy(update={"code": "production"}),
            ),
            "rules": (content.rules[-1],),
        }
    )
    revision = NativeRuleDocumentSkillExecutor.revision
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
            "mapping_code": "production",
            "source": refs["knowledge"].model_dump(),
            "scope": "production",
        },
    )
    e.consumer_employee, e.consumer_ontology = employee_ref, ontology
