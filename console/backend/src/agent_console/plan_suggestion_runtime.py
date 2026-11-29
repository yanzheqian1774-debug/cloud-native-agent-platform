"""Explicit planning composition, with no synthetic fallback or import-time IO."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

from .business_problem_domain import canonical_bytes
from .draft_assistance import (
    DraftAssistanceError,
    DraftScope,
    PreparedProviderRequest,
    ProviderBudgetQuote,
)
from .openai_responses_draft_adapter import (
    ExactFileOpenAICredentialResolver,
    OpenAIResponsesConfiguration,
    OpenAIResponsesDraftTransport,
)
from .plan_suggestion_domain import ExactReference, PlanningError
from .plan_suggestion_invocation import PlanningProfile
from .plan_suggestion_policy import (
    INSTRUCTIONS,
    V2_INSTRUCTIONS,
    ZH_INSTRUCTIONS,
    output_schema,
)

if TYPE_CHECKING:
    from .plan_suggestion_bootstrap import PlanningInvocationDependencies


def project_business_context(target, policy_echo, business_context):
    """Deduplicate equal transport facts without changing original observations."""
    projected = dict(business_context)
    if projected.get("target") == target:
        projected.pop("target")
    if policy_echo and projected.get("planning_policy") == policy_echo.get(
        "planning_policy"
    ):
        projected.pop("planning_policy")
    return projected


def planning_transport(configuration):
    from .kimi_responses_draft_adapter import (
        KimiResponsesConfiguration,
        KimiResponsesDraftTransport,
    )

    return (
        KimiResponsesDraftTransport(configuration)
        if isinstance(configuration, KimiResponsesConfiguration)
        else OpenAIResponsesDraftTransport(configuration)
    )


def planning_credentials(configuration, profile):
    from .kimi_responses_draft_adapter import (
        ExactFileKimiCredentialResolver,
        KimiResponsesConfiguration,
    )

    resolver = (
        ExactFileKimiCredentialResolver
        if isinstance(configuration, KimiResponsesConfiguration)
        else ExactFileOpenAICredentialResolver
    )
    return resolver(
        configuration,
        expected_profile_revision_id=profile.profile_revision_id,
        expected_connection_profile_id=profile.connection_profile_id,
        expected_connection_profile_revision_id=profile.connection_profile_revision_id,
    )


class PlanningProviderFailure(PlanningError):
    """Only a fixed disclosure-safe reason is retained, never provider bodies."""


class PlanningResponsesProvider:
    def __init__(self, configuration, transport_profile, credentials):
        self.configuration = configuration
        self.transport_profile = transport_profile
        self.credentials = credentials
        self.transport = planning_transport(configuration)
        if not hasattr(self.transport, "progress"):
            self.transport.progress = lambda _stage: None
        from .kimi_responses_draft_adapter import KimiResponsesConfiguration

        self.protocol = (
            "KIMI_RESPONSES_V1"
            if isinstance(configuration, KimiResponsesConfiguration)
            else "OPENAI_RESPONSES_V1"
        )
        self.gpt61_policy = (
            isinstance(configuration, OpenAIResponsesConfiguration)
            and configuration.planning_model_policy is not None
        )
        self.isolation_enabled = True
        self.cleanup_failed = False
        self.synthetic = configuration.execution_class == "LOCAL_HTTPS_MOCK"
        self.diagnostics = {
            "protocol": self.protocol,
            "configured_model": configuration.native_model_id,
            "execution_class": configuration.execution_class,
            "connect_timeout_seconds": configuration.connect_timeout_seconds,
            "read_timeout_seconds": configuration.read_timeout_seconds,
            "total_timeout_seconds": configuration.total_timeout_seconds,
            "maximum_output_tokens": configuration.maximum_output_tokens,
        }

    def suggest(self, request, binding, profile, business_context):
        del binding  # Already exact-resolved and checked by the governed resolver.
        from .responses_deadline import ResponsesBoundaryError, supervise
        from .responses_jobs import PlanningResponsesJob

        if self.cleanup_failed:
            raise ConnectionError("LOCAL_CLEANUP_BLOCKED")
        if not self.isolation_enabled:  # Explicit in-process unit-test seam only.
            return self._suggest_once(request, profile, business_context)
        try:
            result, diagnostic = supervise(
                PlanningResponsesJob(
                    self.configuration,
                    self.transport_profile,
                    request,
                    profile,
                    business_context,
                ),
                self.configuration,
            )
            failure = result.pop("transport_failure", None)
            if failure is not None:
                diagnostic["exception_category"] = failure["category"]
                diagnostic["reason"] = "TRANSPORT_FAILURE"
            result["deadline"] = diagnostic
            return result
        except ResponsesBoundaryError as exc:
            self.cleanup_failed = (
                self.cleanup_failed or exc.diagnostic["reason"] == "CLEANUP_FAILURE"
            )
            return {
                "text": None,
                "failure": "PROVIDER_OUTCOME_UNKNOWN",
                "measurement": {},
                "deadline": exc.diagnostic,
            }

    def _suggest_once(self, request, profile, business_context):
        invocation_id = business_context["planning_context"]["invocation_id"]
        policy_echo = (
            {"planning_policy": request.policy.model_dump(mode="json")}
            if request.policy is not None
            else {}
        )
        target = request.target.model_dump(mode="json")
        transmitted_context = project_business_context(
            target, policy_echo, business_context
        )
        document = {
            "model": self.configuration.native_model_id,
            "instructions": ZH_INSTRUCTIONS
            if request.output_language
            else (V2_INSTRUCTIONS if request.policy else INSTRUCTIONS),
            "input": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "input_text",
                            "text": canonical_bytes(
                                {
                                    "target": target,
                                    "answers": request.answers,
                                    **policy_echo,
                                    "context": transmitted_context,
                                }
                            ).decode(),
                        }
                    ],
                }
            ],
            "background": False,
            "stream": True,
            "store": False,
            "max_output_tokens": profile.maximum_output_tokens,
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "plan_suggestion_output",
                    "strict": True,
                    "schema": output_schema(modern=request.policy is not None),
                }
            },
        }
        if self.protocol == "KIMI_RESPONSES_V1":
            document["reasoning"] = {"effort": self.configuration.reasoning_effort}
        if self.gpt61_policy:
            document["reasoning"] = {"effort": "low"}
            document["service_tier"] = "default"
            document["prompt_cache_options"] = {"mode": "explicit", "ttl": "30m"}
        layer = business_context.get("diagnostic_layer")
        if layer is not None:
            from .planning_diagnostics import diagnostic_document

            document = diagnostic_document(document, layer)
        payload = canonical_bytes(document)
        # Byte count is a conservative token admission bound, including schema.
        if len(payload) > self.configuration.maximum_input_tokens:
            raise PlanningProviderFailure("PLANNING_PROVIDER_INPUT_TOO_LARGE")
        prepared = PreparedProviderRequest(payload, budget_quote(self.configuration))
        try:
            self.transport.progress("CREDENTIAL")
            credential = self.credentials.resolve(self.transport_profile, invocation_id)
            status, body, correlation, latency = self.transport.exchange(
                invocation_id=invocation_id,
                request=prepared,
                credential=credential,
                **(
                    {
                        "connected": lambda: self.transport.progress("SEND_REQUEST"),
                        "progress": self.transport.progress,
                    }
                    if self.protocol == "KIMI_RESPONSES_V1"
                    else {}
                ),
            )
        except (OSError, TimeoutError) as exc:
            from .kimi_deadline import exception_category

            return {
                "text": None,
                "failure": "PROVIDER_OUTCOME_UNKNOWN",
                "measurement": {},
                "transport_failure": {"category": exception_category(exc)},
            }
        except DraftAssistanceError as exc:
            if str(exc) == "TRANSPORT_AMBIGUOUS":
                from .kimi_deadline import exception_category

                return {
                    "text": None,
                    "failure": "PROVIDER_OUTCOME_UNKNOWN",
                    "measurement": {},
                    "transport_failure": {"category": exception_category(exc)},
                }
            raise PlanningProviderFailure("PLANNING_CREDENTIAL_UNAVAILABLE") from None
        from .plan_suggestion_invocation import (
            FlexiblePlanningProviderResult,
            PlanningProviderResult,
        )
        from .planning_measurement import measurement

        receipt = {
            "local_request_id": invocation_id,
            "provider_request_id": None,
            "provider_response_id": None,
            "usage": None,
            "configured_model": self.configuration.native_model_id,
            "metering": self.protocol,
            "latency_ms": latency,
        }

        def failed(reason):
            return {"text": None, "failure": reason, "measurement": receipt}

        if len(body) > self.configuration.maximum_response_bytes:
            return failed("PLANNING_PROVIDER_RESPONSE_TOO_LARGE")
        try:
            response = json.loads(body)
            receipt = measurement(
                response,
                correlation,
                invocation_id,
                latency,
                self.configuration,
                protocol=self.protocol,
            )
            if not 200 <= status < 300:
                receipt["settleable"] = False
                return failed("PLANNING_PROVIDER_HTTP_REJECTED")
            if response["model"] != self.configuration.native_model_id:
                return failed("PLANNING_PROVIDER_RESPONSE_INVALID")
            if response["status"] in {"queued", "in_progress"}:
                return failed("PROVIDER_OUTCOME_UNKNOWN")
            if response["status"] != "completed":
                return failed("PLANNING_PROVIDER_RESPONSE_INVALID")
            output = response["output"]
            if self.protocol == "KIMI_RESPONSES_V1" or self.gpt61_policy:
                if not isinstance(output, list) or any(
                    not isinstance(item, dict)
                    or item.get("type") not in {"reasoning", "message"}
                    for item in output
                ):
                    raise ValueError
                output = [item for item in output if item.get("type") == "message"]
            if len(output) != 1 or output[0]["type"] != "message":
                raise ValueError
            content = output[0]["content"]
            if len(content) != 1 or content[0]["type"] != "output_text":
                raise ValueError
            text = content[0]["text"]
            if not isinstance(text, str):
                raise ValueError
        except (KeyError, TypeError, ValueError, IndexError):
            return failed("PLANNING_PROVIDER_RESPONSE_INVALID")
        if layer is not None:
            from .planning_diagnostics import validate_diagnostic

            return {
                "text": None,
                "failure": None,
                "measurement": receipt,
                "diagnostic_passed": validate_diagnostic(layer, text),
            }
        from pydantic import ValidationError

        from .planning_output_diagnostics import diagnostic

        validation = None
        try:
            parsed = (
                FlexiblePlanningProviderResult
                if request.policy
                else PlanningProviderResult
            ).model_validate_json(text)
        except ValidationError as exc:
            validation = diagnostic(text, "SCHEMA_OR_CONTRACT", exc)
        else:
            if (
                parsed.semantics is not None
                and parsed.semantics.target != request.target
            ):
                validation = diagnostic(text, "TARGET_MISMATCH")
            elif (
                parsed.semantics is not None
                and request.policy
                and parsed.semantics.policy != request.policy
            ):
                validation = diagnostic(text, "POLICY_MISMATCH")
                validation["mismatched_fields"] = [
                    name
                    for name in type(request.policy).model_fields
                    if getattr(parsed.semantics.policy, name)
                    != getattr(request.policy, name)
                ]
        if validation is not None:
            return {
                "text": None,
                "failure": "PLANNING_OUTPUT_SCHEMA_INVALID",
                "measurement": receipt,
                "validation_diagnostic": validation,
            }
        return {"text": text, "failure": None, "measurement": receipt}


def budget_quote(configuration):
    def cost(tokens, price):
        return math.ceil(tokens * price / 1_000_000)

    return ProviderBudgetQuote(
        configuration.maximum_input_tokens,
        configuration.maximum_output_tokens,
        cost(
            configuration.maximum_input_tokens,
            configuration.input_price_microusd_per_million_tokens,
        )
        + cost(
            configuration.maximum_output_tokens,
            configuration.output_price_microusd_per_million_tokens,
        ),
    )


class PlanningModelResolver:
    def __init__(self, repository, configuration, profile):
        from .draft_assistance_bootstrap import GovernedProfileModelResolver

        self.resolver = GovernedProfileModelResolver(repository, configuration)
        self.profile = profile

    def resolve_exact(self, scope, binding):
        p = self.profile
        if (scope.namespace, scope.security_domain) != (
            p.scope.namespace,
            p.scope.security_domain,
        ) or binding != p.binding:
            raise PlanningError("PLANNING_MODEL_SCOPE_MISMATCH")
        resolved = self.resolver.resolve_exact(p, SimpleNamespace(binding=binding))
        # The model owner resolves all immutable provider references; the profile
        # must not substitute a different endpoint/connection under the same model.
        for ref, expected in (
            (
                resolved.provider,
                (p.provider_id, p.provider_revision_id, p.provider_digest),
            ),
            (
                resolved.endpoint,
                (p.endpoint_id, p.endpoint_revision_id, p.endpoint_digest),
            ),
            (
                resolved.connection_profile,
                (
                    p.connection_profile_id,
                    p.connection_profile_revision_id,
                    p.connection_profile_digest,
                ),
            ),
        ):
            identity = getattr(
                ref,
                "provider_id",
                getattr(ref, "endpoint_id", getattr(ref, "profile_id", None)),
            )
            if (identity, ref.revision_id, ref.digest) != expected:
                raise PlanningError("PLANNING_MODEL_PROFILE_MISMATCH")
        return resolved


class PlanningBudget:
    def __init__(self, owner):
        self.owner = owner

    def reserve(self, key, identity, quote):
        # Existing ledger compares the scope type as well as its values.
        normalized = SimpleNamespace(
            scope=DraftScope(identity.scope.namespace, identity.scope.security_domain),
            invocation_id=identity.invocation_id,
            profile_revision_id=identity.profile_revision_id,
        )
        if getattr(identity, "service_budget_call", None) is not None:
            normalized.service_budget_call = identity.service_budget_call
        if getattr(identity, "native_subject_budget_call", None) is not None:
            normalized.native_subject_budget_call = identity.native_subject_budget_call
        return self.owner.reserve(key, normalized, quote)

    def dispatch_guard(self, identity, quote, *, connection=None):
        normalized = SimpleNamespace(
            scope=DraftScope(identity.scope.namespace, identity.scope.security_domain),
            invocation_id=identity.invocation_id,
            profile_revision_id=identity.profile_revision_id,
        )
        if getattr(identity, "service_budget_call", None) is not None:
            normalized.service_budget_call = identity.service_budget_call
        if getattr(identity, "native_subject_budget_call", None) is not None:
            normalized.native_subject_budget_call = identity.native_subject_budget_call
        from contextlib import nullcontext

        guard = getattr(self.owner, "dispatch_guard", None)
        if connection is not None and guard is not None:
            return guard(normalized, quote, connection=connection)
        return guard(normalized, quote) if guard else nullcontext()

    def require_diagnostic(self, principal, request):
        from .planning_diagnostics import require_diagnostic

        with self.owner._connection() as connection:
            require_diagnostic(connection, self.owner, principal, request)

    def pricing(self):
        from .draft_provider_budget_postgres import PostgresProviderCallBudget

        return PostgresProviderCallBudget.pricing(self.owner)

    def historical_settlement(self, invocation_id, receipt, *, scope):
        from .provider_profile_pricing import historical_settlement

        try:
            if (scope.namespace, scope.security_domain) != (
                self.owner.profile.scope.namespace,
                self.owner.profile.scope.security_domain,
            ):
                raise DraftAssistanceError(
                    "PROVIDER_BUDGET_RESERVATION_PROFILE_MISMATCH"
                )
            return historical_settlement(self.owner, invocation_id, receipt)
        except DraftAssistanceError:
            from .plan_suggestion_domain import PlanningConflict

            raise PlanningConflict("PLANNING_PRICE_VERSION_CONFLICT") from None

    def settle(self, invocation_id, reservation_id, observation):
        self.owner.record_usage(
            invocation_id + ":usage:v1", reservation_id, observation
        )
        return self.owner.read_settlement(reservation_id)


@dataclass
class PlanningRuntime:
    dependencies: PlanningInvocationDependencies
    model_repository: object
    budget: object
    closed: bool = False

    def close(self):
        if not self.closed:
            self.closed = True
            self.budget.close()
            self.model_repository.close()


def create_model_repository(*args, **kwargs):
    from .model_governance_postgres import PostgresModelGovernanceRepository

    return PostgresModelGovernanceRepository(*args, **kwargs)


def create_provider_budget(*args, **kwargs):
    from .draft_provider_budget_postgres import PostgresProviderCallBudget

    return PostgresProviderCallBudget(*args, **kwargs)


def build_planning_runtime(
    *,
    database_url,
    runtime_configuration_path,
    migrations_path,
    allow_local_https_mock=False,
    environment=None,
):
    """Called by app's formal startup. Tests may explicitly allow loopback HTTPS."""
    # Database and app assembly imports belong to the parent, not spawned transport.
    from psycopg import Error as PsycopgError
    from psycopg_pool import PoolTimeout

    from .draft_assistance_bootstrap import _profile
    from .model_governance import ModelGovernanceError
    from .plan_suggestion_bootstrap import PlanningInvocationDependencies

    model_repository = budget = None
    try:
        path = Path(runtime_configuration_path)
        if not path.is_absolute():
            raise ValueError
        document = json.loads(path.read_text())
        if (
            not isinstance(document, dict)
            or document.get("transportKind") != "REAL_PROVIDER"
        ):
            raise ValueError
        profile, pepper_path, configuration, budget_config = _profile(
            document, planning=True, allow_local_https_mock=allow_local_https_mock
        )
        from .kimi_responses_draft_adapter import KimiResponsesConfiguration

        if not isinstance(
            configuration, (OpenAIResponsesConfiguration, KimiResponsesConfiguration)
        ):
            raise ValueError
        commitment = pepper_path.read_bytes()
        if len(commitment) < 32:
            raise ValueError
        model_repository = create_model_repository(
            database_url, migration_path=migrations_path / "0019_model_governance.sql"
        )
        model_repository.migrate()
        budget = create_provider_budget(
            database_url,
            migration_path=migrations_path / "0024_draft_provider_budget.sql",
            profile=profile,
            ledger_id=budget_config["ledgerId"],
            call_cap=budget_config["callCap"],
            total_cost_cap_microusd=budget_config["totalCostCapMicrousd"],
            input_price_microusd_per_million_tokens=budget_config[
                "inputPriceMicrousdPerMillionTokens"
            ],
            output_price_microusd_per_million_tokens=budget_config[
                "outputPriceMicrousdPerMillionTokens"
            ],
        )
        budget.allowance_id = budget_config.get("allowanceId")
        budget.profile_pricing_root_digest = budget_config.get(
            "profilePricingRootDigest"
        )
        budget.migrate_and_configure()
        from .provider_budget_extension import configure_from_environment

        if environment is None:
            configure_from_environment(budget)
        else:
            configure_from_environment(budget, environment)
        from .service_local_budget import configure_from_environment as service_budget

        service_budget(budget, environment)
        credentials = planning_credentials(configuration, profile)
        dependencies = PlanningInvocationDependencies(
            profile=PlanningProfile(
                profile_revision_id=profile.profile_revision_id,
                profile_digest=profile.profile_digest,
                model=ExactReference(
                    resource_id=profile.binding.resource_id,
                    revision_id=profile.binding.revision_id,
                    digest=profile.binding.digest,
                ),
                adapter_id=profile.adapter_id,
                adapter_revision=profile.adapter_revision,
                maximum_output_tokens=profile.maximum_output_tokens,
                maximum_input_bytes=profile.maximum_input_bytes,
                real_calls_enabled=document["realCallsEnabled"],
            ),
            model_resolver=PlanningModelResolver(
                model_repository, configuration, profile
            ),
            budget=PlanningBudget(budget),
            quote=budget_quote(configuration),
            provider=PlanningResponsesProvider(configuration, profile, credentials),
            commitment_key=commitment,
            prepare_resources=lambda *_: None,
        )
        return PlanningRuntime(dependencies, model_repository, budget)
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        DraftAssistanceError,
        ModelGovernanceError,
        PsycopgError,
        PoolTimeout,
    ):
        if budget is not None:
            budget.close()
        if model_repository is not None:
            model_repository.close()
        raise PlanningError("PLANNING_CONFIGURATION_INVALID") from None
