"""Explicit bounded managed-Skill composition for the existing Native worker."""

from datetime import UTC, datetime

from .authority_contracts import (
    AuthenticationSource,
    AuthorityError,
    AuthorityScope,
    ExactGrant,
    TrustedRequestContext,
)
from .ontology_execution import parse_preparation
from .prepared_execution_lineage import prepared_attempt
from .prepared_native_skill import PreparedNativeSkillCaller
from .resource_use_domain import canonical_digest
from .skill_executor import SkillExecutorRegistry
from .skill_invocation_application import FixedReadOnlyPolicyAuthority
from .skill_invocation_composition import compose_governed_skill_invocation
from .skill_invocation_domain import SideEffectClass, SideEffectPolicy
from .synthetic_cost_skill import SyntheticCostSkillExecutor

POLICY = SideEffectPolicy(
    "synthetic-cost-readonly",
    "1",
    canonical_digest(
        {
            "policyId": "synthetic-cost-readonly",
            "policyRevision": "1",
            "allowedClass": "READ_ONLY",
        }
    ),
    SideEffectClass.READ_ONLY,
)


def compose(
    pool,
    database_url,
    migrations,
    reader,
    generation,
    authorization_check,
    *,
    mode="synthetic-cost-v1",
    native_loop_path=None,
    durable_wait_path=None,
    authorization_bundle_check=None,
    environment=None,
    subject_grant_service=None,
):
    if mode == "ontology-sales-v1":
        from .sales_ontology_executor import SalesOntologyExecutor

        executor = SalesOntologyExecutor()
    elif mode == "sales-gross-profit-v2-candidate":
        from .sales_gross_profit_skill import SalesGrossProfitSkillExecutor

        executor = SalesGrossProfitSkillExecutor()
    elif mode == "sales-diagnostic-v1":
        from .sales_diagnostic_skill import SalesDiagnosticSkillExecutor

        executor = SalesDiagnosticSkillExecutor()
    elif mode == "synthetic-delivery-v1":
        from .synthetic_delivery_skill import SyntheticDeliverySkillExecutor

        executor = SyntheticDeliverySkillExecutor()
    elif mode in {"synthetic-cost-v1", "registered-readonly-v1"}:
        executor = SyntheticCostSkillExecutor()
    else:
        raise ValueError("PREPARED_SKILL_CONFIGURATION_INVALID")
    executors = (executor,)
    if mode in {"registered-readonly-v1", "sales-gross-profit-v2-candidate"}:
        from .sales_diagnostic_skill import SalesDiagnosticSkillExecutor
        from .synthetic_delivery_skill import SyntheticDeliverySkillExecutor
        from .synthetic_delivery_skill_v2 import SyntheticDeliverySkillExecutorV2
        from .tabular_diagnostic_skill import TabularDiagnosticSkillExecutor

        executors = (
            TabularDiagnosticSkillExecutor(),
            SyntheticCostSkillExecutor(),
            SalesDiagnosticSkillExecutor(),
            SyntheticDeliverySkillExecutor(),
            SyntheticDeliverySkillExecutorV2(),
        )
        if mode == "sales-gross-profit-v2-candidate":
            executors += (executor,)
    from .native_document_skill import (
        NativeDefinitionQuerySkillExecutor,
        NativeDocumentSkillExecutor,
        NativeEmployeeDocumentSkillExecutor,
        NativeRuleDocumentSkillExecutor,
        NativeUserScopeDocumentSkillExecutor,
    )

    native_runtime = []
    if native_loop_path:
        from .native_loop_skill import (
            NativeLoopSkillExecutor,
            NativeValidatedLoopSkillExecutor,
        )

        executors += tuple(
            executor_type(
                lambda identity, output, timeout: native_runtime[0].run(
                    identity, output, timeout
                )
            )
            for executor_type in (
                NativeDocumentSkillExecutor,
                NativeEmployeeDocumentSkillExecutor,
                NativeUserScopeDocumentSkillExecutor,
                NativeRuleDocumentSkillExecutor,
                NativeDefinitionQuerySkillExecutor,
                NativeLoopSkillExecutor,
                NativeValidatedLoopSkillExecutor,
            )
        )
        import json
        from pathlib import Path

        from .native_data_adapters import configured
        from .native_data_skill import NativeDataSkillExecutor

        executors += tuple(
            NativeDataSkillExecutor(
                adapter,
                lambda identity, output, timeout: native_runtime[0].run(
                    identity, output, timeout
                ),
            )
            for adapter in configured(json.loads(Path(native_loop_path).read_text()))
        )
    if durable_wait_path:
        if not native_loop_path:
            raise ValueError("NATIVE_WAIT_LOOP_REQUIRED")
        import json
        from pathlib import Path

        from agent_runtime.native_loop import digest

        from .native_document_skill import NativeDurableDocumentSkillExecutor
        from .native_wait_configuration import DurableWaitConfiguration

        wait_config = DurableWaitConfiguration.load(
            durable_wait_path, digest(json.loads(Path(native_loop_path).read_text()))
        )
        from .native_wait_configuration import LoadedWaitSet

        wait_configs = (
            wait_config.configurations()
            if isinstance(wait_config, LoadedWaitSet)
            else (wait_config,)
        )
        for configured_wait in wait_configs:
            wait_executor = NativeDurableDocumentSkillExecutor
            if getattr(configured_wait, "typedQuestions", False):
                from .native_typed_document_skill import (
                    NativeTypedQuestionDocumentSkillExecutor,
                )

                wait_executor = NativeTypedQuestionDocumentSkillExecutor
            if getattr(configured_wait, "semanticAdvice", None) is not None:
                from .native_semantic_document_skill import (
                    NativeSemanticDocumentSkillExecutor,
                )

                wait_executor = NativeSemanticDocumentSkillExecutor
            executors += (
                wait_executor(
                    lambda identity, output, timeout: native_runtime[0].run(
                        identity, output, timeout
                    )
                ),
            )
    composition = compose_governed_skill_invocation(
        database_url,
        migrations,
        None,
        FixedReadOnlyPolicyAuthority(POLICY),
        SkillExecutorRegistry(executors),
    )

    def skill_grants(connection, command):
        row = prepared_attempt(connection, command.scope, command.attempt_id)
        if row is None:
            raise AuthorityError("AUTHORIZATION_NOT_FOUND")
        p = parse_preparation(row["preparation"])
        resource = (
            f"skill-invocation:prepared:{p.digest}:"
            f"{row['task_id']}:{row['attempt_ordinal']}"
        )
        grant = ExactGrant("SKILL", "INVOKE_SKILL", resource)
        grants = (grant,)
        binding = getattr(p, "business_semantics", None)
        if binding is not None:
            from .ontology_service import resource as ontology_resource

            grants += (
                ExactGrant(
                    "BUSINESS_ONTOLOGY",
                    "USE",
                    ontology_resource(
                        binding.ontology.resource_id, binding.ontology.revision_id
                    ),
                ),
            )
        return resource, grants

    def authorize(connection, command):
        if not authorization_check(connection, command):
            raise AuthorityError("AUTHORIZATION_NOT_FOUND")
        resource, grants = skill_grants(connection, command)
        context = TrustedRequestContext(
            command.principal_id,
            AuthorityScope(command.scope.namespace, command.scope.security_domain),
            command.credential_id,
            AuthenticationSource(command.authentication_source),
            generation.policy_version,
        )
        if not all(
            reader.has_current_grants(
                context,
                grants,
                now=datetime.now(UTC),
                generation=command.authority_generation.value,
                recovery_epoch=command.recovery_epoch.value,
                connection=connection,
                configure_transaction=False,
            )
        ):
            raise AuthorityError("AUTHORIZATION_NOT_FOUND")
        return "prepared-skill-authorization:" + canonical_digest(
            {
                "principal": command.principal_id,
                "credential": command.credential_id,
                "namespace": command.scope.namespace,
                "securityDomain": command.scope.security_domain,
                "resource": resource,
                "generation": command.authority_generation.value,
                "recoveryEpoch": command.recovery_epoch.value,
            }
        )

    def authorize_native(connection, command):
        from .development_administrator import GRANT, PRINCIPAL, SCOPE

        if (
            not native_runtime
            or command.principal_id != native_runtime[0].subject
            or (command.scope.namespace, command.scope.security_domain) != SCOPE
        ):
            return False
        _, grants = skill_grants(connection, command)
        if command.principal_id == PRINCIPAL:
            grants = (*grants, GRANT)
        return authorization_bundle_check(connection, command, grants)

    if native_loop_path:
        from .native_loop_runtime import NativeLoopRuntime

        native_runtime.append(
            NativeLoopRuntime(
                native_loop_path,
                pool,
                database_url,
                migrations,
                reader,
                generation,
                authorize,
                durable_wait_path=durable_wait_path,
                **({"environment": environment} if environment is not None else {}),
                skill_repository=composition.invocation_repository,
                **(
                    {"subject_grant_service": subject_grant_service}
                    if subject_grant_service is not None
                    else {}
                ),
                authorize_current=authorize_native
                if authorization_bundle_check
                else None,
            )
        )
        composition.closeables = tuple(native_runtime)

    caller = PreparedNativeSkillCaller(
        pool,
        composition,
        authorize,
        sales_v2_candidate=mode == "sales-gross-profit-v2-candidate",
    )
    caller.runtime = native_runtime[0] if native_runtime else None
    return caller, composition


def owner_authority_factory(reader, generation, authorization_check):
    """Reconstruct only the original saved principal; every new grant is rechecked."""
    from types import SimpleNamespace

    def factory(connection, command):
        if not authorization_check(connection, command):
            raise AuthorityError("AUTHORIZATION_NOT_FOUND")
        context = TrustedRequestContext(
            command.principal_id,
            AuthorityScope(command.scope.namespace, command.scope.security_domain),
            command.credential_id,
            AuthenticationSource(command.authentication_source),
            generation.policy_version,
        )

        class CurrentAuthority:
            def require(self, principal, owner, action, resource):
                if (
                    principal.principal_id,
                    principal.tenant_id,
                    principal.security_domain,
                ) != (
                    context.principal_id,
                    context.scope.tenant_id,
                    context.scope.security_domain,
                ):
                    raise AuthorityError("AUTHORIZATION_NOT_FOUND")
                from .authority_configuration import validate_registered_grant

                grant = ExactGrant(owner, action, resource)
                validate_registered_grant(grant, allow_meta=False)
                if not reader.has_current_grants(
                    context,
                    (grant,),
                    now=datetime.now(UTC),
                    generation=command.authority_generation.value,
                    recovery_epoch=command.recovery_epoch.value,
                    connection=connection,
                    configure_transaction=False,
                )[0]:
                    raise AuthorityError("AUTHORIZATION_NOT_FOUND")
                return SimpleNamespace(
                    decision_id="prepared-native-owner:"
                    + canonical_digest(
                        {
                            "principal": context.principal_id,
                            "namespace": context.scope.tenant_id,
                            "securityDomain": context.scope.security_domain,
                            "owner": owner,
                            "action": action,
                            "resource": resource,
                            "generation": command.authority_generation.value,
                        }
                    )
                )

        return context, CurrentAuthority()

    return factory
