"""Exact current owner readbacks for the bounded synthetic Native execution."""

from .execution_preparation import ExecutionPreparationError
from .resource_use_domain import canonical_digest


def published(connection, scope, kind, ref, *, employee=None):
    tables = {
        "SKILL": ("skill_mcp_resource.resources", "resource_id"),
        "KNOWLEDGE": ("knowledge_operation.knowledge", "knowledge_id"),
        "RUNTIME": ("runtime_profile.profiles", "runtime_profile_id"),
    }
    if kind not in tables:
        raise ExecutionPreparationError("PREPARED_RESOURCE_OWNER_NOT_CONFIGURED")
    table, column = tables[kind]
    row = connection.execute(
        f"SELECT record FROM {table} WHERE namespace=%s AND security_domain=%s "
        f"AND {column}=%s"
        + (" AND kind='skill'" if kind == "SKILL" else "")
        + " FOR SHARE",
        (scope.namespace, scope.security_domain, ref.resource_id),
    ).fetchone()
    if row is None:
        raise ExecutionPreparationError("PREPARED_RESOURCE_UNAVAILABLE")
    record = row["record"]
    revision = next(
        (r for r in record.get("revisions", []) if r["revisionId"] == ref.revision_id),
        None,
    )
    from .resource_publication import eligible

    if not eligible(record, revision, ref) or (
        kind == "SKILL" and not record.get("enabled")
    ):
        if employee is not None:
            from .plan_suggestion_domain import PlanningError
            from .planning_candidates import read_employee_member

            try:
                return read_employee_member(connection, scope, employee, kind, ref)[0]
            except PlanningError as exc:
                raise ExecutionPreparationError(
                    "PREPARED_RESOURCE_REVISION_UNAVAILABLE"
                ) from exc
        raise ExecutionPreparationError("PREPARED_RESOURCE_REVISION_UNAVAILABLE")
    return revision["content"]


def validate_resources(connection, scope, preparation, participant):
    from .ontology_execution import validate_semantics

    if (
        participant.executor_id == "ontology-sales-readonly"
        and getattr(preparation, "business_semantics", None) is None
    ):
        raise ExecutionPreparationError("ONTOLOGY_PREPARATION_V2_REQUIRED")

    if (
        participant.executor_id == "native-document-review"
        and participant.executor_revision in {"4", "5", "6", "7", "8"}
    ):
        from .ontology_execution import DocumentSemanticsBinding

        if not isinstance(
            getattr(preparation, "business_semantics", None), DocumentSemanticsBinding
        ):
            raise ExecutionPreparationError("DOCUMENT_RULE_PREPARATION_V3_REQUIRED")

    validate_semantics(connection, scope, preparation, participant)
    skill = published(
        connection,
        scope,
        "SKILL",
        participant.skill.reference,
        employee=participant.definition,
    )
    from .synthetic_delivery_skill import SyntheticDeliverySkillExecutor

    if participant.executor_id == SyntheticDeliverySkillExecutor.revision.executor_id:
        from .prepared_delivery_contract import validate_delivery_mapping

        validate_delivery_mapping(
            preparation.semantics.model_dump(mode="json"), skill.get("operations", [])
        )
    operation = next(
        (
            o
            for o in skill.get("operations", [])
            if o["name"] == participant.skill.operation
        ),
        None,
    )
    if operation is None or (
        operation.get("executorId"),
        operation.get("executorRevision"),
        operation.get("executorConfigurationDigest"),
        canonical_digest(operation.get("inputSchema")),
        canonical_digest(operation.get("outputSchema")),
        operation.get("sideEffectClass"),
    ) != (
        participant.executor_id,
        participant.executor_revision,
        participant.executor_digest,
        participant.skill.input_schema_digest,
        participant.skill.output_schema_digest,
        "READ_ONLY",
    ):
        raise ExecutionPreparationError("PREPARED_SKILL_OPERATION_MISMATCH")
    from .sales_gross_profit_integration import is_v2, validate_operation

    if is_v2(
        participant.executor_id,
        participant.executor_revision,
        participant.executor_digest,
    ):
        validate_operation(operation, bounded=True)
    profile = published(
        connection,
        scope,
        "RUNTIME",
        participant.profile,
        employee=participant.definition,
    )
    if profile.get("provider") != "NATIVE_KUBERNETES":
        raise ExecutionPreparationError("PREPARED_NATIVE_PROFILE_REQUIRED")
    published(
        connection,
        scope,
        "KNOWLEDGE",
        preparation.source_snapshot,
        employee=participant.definition,
    )
    for resource in participant.resources:
        published(
            connection,
            scope,
            resource.kind,
            resource.reference,
            employee=participant.definition,
        )
    return operation


def resource_read_grants(preparation, participant):
    from .authority_contracts import ExactGrant

    grants = (
        ExactGrant(
            "KNOWLEDGE",
            "READ_RESOURCE",
            "knowledge:prepared-resource:"
            + preparation.source_snapshot.resource_id
            + ":"
            + preparation.source_snapshot.revision_id,
        ),
        ExactGrant(
            "RUNTIME_PROFILE",
            "READ_RESOURCE",
            "runtime-profile:prepared-resource:"
            + participant.profile.resource_id
            + ":"
            + participant.profile.revision_id,
        ),
    )
    binding = getattr(preparation, "business_semantics", None)
    if binding is not None:
        from .ontology_service import resource

        grants += (
            ExactGrant(
                "BUSINESS_ONTOLOGY",
                "USE",
                resource(binding.ontology.resource_id, binding.ontology.revision_id),
            ),
        )
    return grants
