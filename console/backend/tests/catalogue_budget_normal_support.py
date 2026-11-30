"Real normal BFF/Model/budget owners; only fixture data and local TLS are synthetic."

import copy
import json
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS

from agent_console.catalogue_dialogue_protocol import DialoguePurposePolicy
from agent_console.catalogue_multisource_protocol import MultisourcePurposePolicy
from agent_console.catalogue_multisource_runtime import CatalogueMultisourceComposition
from agent_console.context_call_admission import ContextCallAdmission, request_row
from agent_console.conversation_experience_admission import (
    ConversationExperienceAdmission,
)
from agent_console.conversation_relation_admission import RelationExperience
from agent_console.draft_assistance import (
    ObservationState,
    ProviderBudgetQuote,
    ProviderObservation,
)
from agent_console.draft_assistance_authorization import (
    GrantAdministrationDraftAuthorization,
)
from agent_console.draft_assistance_bootstrap import build_draft_assistance_composition
from agent_console.draft_provider_budget_postgres import _digest
from agent_console.provider_budget_context_adoption import prepare
from agent_console.provider_budget_extension import context_limits
from agent_console.task_delegation import configured_limits
from budget_context_adoption_fixture import M, pin
from budget_context_successor_fixture import setup_successor
from test_openai_responses_draft_adapter import _credential_file
from test_owned_conversation_understanding import successor


def budget_services(
    e,
    tmp,
    tls,
    request,
    monkeypatch,
    *,
    extra_context_roots=None,
    planning_root=False,
    byte_cap_transition=False,
    source_model9=False,
    authorization_digest=None,
):
    _credential_file(tmp)
    (tmp / "pepper").write_text("isolated-only-pepper-not-a-production-secret")
    (tmp / "pepper").chmod(0o600)
    b = setup_successor(
        e.repo.pool.conninfo,
        tmp,
        request,
        normal_env=e,
        tls=tls,
        extra_context_roots=extra_context_roots,
        planning_root=planning_root,
        byte_cap_transition=byte_cap_transition,
        source_model9=source_model9,
        **(
            {"authorization_digest": authorization_digest}
            if authorization_digest is not None
            else {}
        ),
    )
    receipt = prepare(b.owner, b.command)
    assert receipt["schemaVersion"] == "provider-budget-context-adoption.v2"
    assert prepare(b.owner, b.command) == receipt
    monkeypatch.setenv("PROVIDER_BUDGET_EXTENSION_POLICY", str(tmp / "selector.json"))
    # Standalone budget fixture's original v4 basis was never invoked; prepare
    # its exact existing profile pricing row through the normal append owner.
    from agent_console.draft_assistance_bootstrap import _profile
    from agent_console.draft_provider_budget_postgres import PostgresProviderCallBudget
    from agent_console.provider_profile_pricing import prepare_revision

    old_profile, _, _, old_raw = _profile(
        json.loads(Path(b.original.command["oldRuntime"]["path"]).read_text())
    )
    pricing = PostgresProviderCallBudget(
        e.repo.pool.conninfo,
        migration_path=M / "0024_draft_provider_budget.sql",
        profile=old_profile,
        ledger_id=old_raw["ledgerId"],
        allowance_id=old_raw["allowanceId"],
        profile_pricing_root_digest=old_raw["profilePricingRootDigest"],
        call_cap=old_raw["callCap"],
        total_cost_cap_microusd=old_raw["totalCostCapMicrousd"],
        input_price_microusd_per_million_tokens=old_raw[
            "inputPriceMicrousdPerMillionTokens"
        ],
        output_price_microusd_per_million_tokens=old_raw[
            "outputPriceMicrousdPerMillionTokens"
        ],
    )
    request.addfinalizer(pricing.close)
    with pricing._connection() as c:
        prepare_revision(c, pricing)
    # Normal factory builds real Postgres Model/evidence/resource-use/budget owners.
    old_composition = build_draft_assistance_composition(
        database_url=e.repo.pool.conninfo,
        runtime_configuration_path=Path(b.original.command["oldRuntime"]["path"]),
        migrations_path=M,
    )
    v5_composition = build_draft_assistance_composition(
        database_url=e.repo.pool.conninfo,
        runtime_configuration_path=Path(b.original.command["newRuntime"]["path"]),
        migrations_path=M,
        catalogue_dialogue=True,
    )
    v6_composition = build_draft_assistance_composition(
        database_url=e.repo.pool.conninfo,
        runtime_configuration_path=Path(b.command["newRuntime"]["path"]),
        migrations_path=M,
        catalogue_multisource=True,
    )
    for composition in (old_composition, v5_composition, v6_composition):
        request.addfinalizer(composition.close)
    previous, old, service = (
        x.service for x in (old_composition, v5_composition, v6_composition)
    )
    root = e.admission
    root.configuration = configured_limits(
        previous.profile, previous.transport.configuration, previous.budget
    )
    assert root.configuration == b.original.old_limits
    assert (root.configuration["calls"], root.configuration["cost_microusd"]) == (
        100,
        10000000,
    )
    doc = dict(
        schemaVersion="f3-conversation-experience.v2",
        tenantId=e.context.scope.tenant_id,
        securityDomain=e.context.scope.security_domain,
        subjectId=e.context.principal_id,
        accountId="local-account:reviewer324",
        authorizationDigest=b.command["authorizationDigest"],
        conversations={"approved-conversation": "SYNTHETIC_DOCUMENT_REVIEW"},
        externalWrites=False,
        historyReadEnabled=True,
        configuration=root.configuration,
        allowanceId=service.budget.allowance_id,
    )
    root_path = Path(pin(tmp, "root-experience.json", doc)["path"])
    root.experience = ConversationExperienceAdmission(root_path, root.configuration)
    successor(e, root_path, doc)
    v4_policy = dict(
        schemaVersion="f3-conversation-relation-admission.v1",
        predecessorUnderstandingPolicyDigest=root.experience.understanding_policy_digest,
        sharedAllowanceId=service.budget.allowance_id,
        configuration=root.configuration,
        externalWrites=False,
        scopeMode="EXISTING_BUSINESS_WORK",
    )
    previous_path = Path(pin(tmp, "previous-v4.json", v4_policy)["path"])
    old_admission = ContextCallAdmission(root.delegation, root.configuration)
    old_admission.experience = RelationExperience(
        root, previous_path, root.configuration
    )
    previous.authorization = GrantAdministrationDraftAuthorization(
        root.delegation.grants, e.draft.authorization.owner_authorization
    )
    previous.authorization.context_admission = old_admission
    old_purpose = DialoguePurposePolicy(
        True,
        e.context.principal_id,
        *[e.context.scope.tenant_id, e.context.scope.security_domain],
        old.profile.profile_revision_id,
        old.profile.profile_digest,
        "e" * 64,
        datetime.now(UTC) + timedelta(minutes=20),
    )
    v5_policy = {
        **v4_policy,
        "schemaVersion": "f3-catalogue-dialogue-admission.v1",
        "scopeMode": "INITIAL_AND_UNSTARTED_GOAL_DIALOGUE",
        "configuration": configured_limits(
            old.profile, old.transport.configuration, old.budget
        ),
        "predecessorRoutingPolicyDigest": (
            old_admission.experience.understanding_policy_digest
        ),
        "metadataPurpose": {
            **asdict(old_purpose),
            "expires_at": old_purpose.expires_at.isoformat(),
        },
        "metadataPurposeDigest": old_purpose.policy_digest,
    }
    v5path = Path(pin(tmp, "dialogue.json", v5_policy)["path"])
    new_purpose = MultisourcePurposePolicy(
        True,
        e.context.principal_id,
        e.context.scope.tenant_id,
        e.context.scope.security_domain,
        service.profile.profile_revision_id,
        service.profile.profile_digest,
        "e" * 64,
        old_purpose.expires_at,
    )
    from agent_console.catalogue_dialogue_runtime import reader_spec as v5_reader_spec

    v6_policy = {
        **v5_policy,
        "schemaVersion": "f3-catalogue-multisource-admission.v1",
        "scopeMode": "INITIAL_AND_UNSTARTED_GOAL_MULTISOURCE",
        "predecessorRoutingPolicyDigest": v5_reader_spec(
            v5path
        ).experience.understanding_policy_digest,
        "configuration": configured_limits(
            service.profile, service.transport.configuration, service.budget
        ),
        "metadataPurpose": {
            **asdict(new_purpose),
            "expires_at": new_purpose.expires_at.isoformat(),
        },
        "metadataPurposeDigest": new_purpose.policy_digest,
        "retainedReaders": [
            dict(
                runtimePath=b.original.command["newRuntime"]["path"],
                runtimeSha256=b.original.command["newRuntime"]["sha256"],
                policyPath=str(v5path),
                policySha256=pin(tmp, "dialogue.json", v5_policy)["sha256"],
            )
        ],
    }
    path = Path(pin(tmp, "multisource.json", v6_policy)["path"])
    binding = CatalogueMultisourceComposition(service, path, [v5_composition])
    binding.before_routes(
        root,
        previous,
        root.delegation.grants,
        e.draft.authorization.owner_authorization,
        None,
        service.budget,
    )
    assert binding.admission.configuration == b.command["newConfiguration"]
    # Unsettled original UNKNOWN remains in the original global ledger.
    root_budget = b.original.original
    hold = NS(
        scope=root_budget.profile.scope,
        profile_revision_id=root_budget.profile.profile_revision_id,
        invocation_id="original-held-unknown",
    )
    held = root_budget.reserve(
        "original-held-unknown", hold, ProviderBudgetQuote(1, 8192, 81922)
    )
    root_budget.record_usage(
        "original-held-unknown",
        held,
        ProviderObservation(
            "original-held-unknown",
            ObservationState.UNKNOWN,
            reason_code="TRANSPORT_AMBIGUOUS",
        ),
    )
    with root_budget._connection() as c:
        protected = {
            name: copy.deepcopy(
                c.execute(
                    "SELECT * FROM draft_provider_budget." + name + " ORDER BY 1,2,3"
                ).fetchall()
            )
            for name in (
                "policies",
                "allowances",
                "extensions",
                "extension_activations",
                "extension_context_adoptions",
            )
        }
        held_rows = {
            name: copy.deepcopy(
                c.execute(
                    "SELECT * FROM draft_provider_budget."
                    + name
                    + " WHERE reservation_id=%s",
                    (held,),
                ).fetchall()
            )
            for name in ("reservations", "reservation_extension_basis")
        }
    e.combined_budget = NS(
        basis=b,
        service=service,
        receipt=receipt,
        protected=protected,
        held=held,
        held_rows=held_rows,
    )
    return previous, service, binding, (previous.budget, old.budget, service.budget)


def assert_budget_identity(e, result, before):
    data = e.combined_budget
    b = data.basis
    owner = data.service.budget
    with owner._connection() as c:
        row = request_row(c, result["contextId"])
        assert row["subject_id"] == e.context.principal_id
        assert row["record"]["authorization_digest"] == b.command["authorizationDigest"]
        assert (
            row["record"]["configuration"]
            == b.command["newConfiguration"]
            == owner.delegation_configuration
        )
        assert (
            row["record"]["configuration"]["calls"],
            row["record"]["configuration"]["cost_microusd"],
        ) == (100, 10000000)
        assert context_limits(c, owner, row) == (200, 20000000)
        current = c.execute(
            "SELECT * FROM draft_provider_budget.reservations WHERE invocation_id=%s",
            (result["invocationId"],),
        ).fetchall()
        assert (
            len(current) == 1
            and current[0]["ledger_id"]
            == b.original.original.ledger_id
            == owner.ledger_id
        )
        basis = c.execute(
            "SELECT record FROM draft_provider_budget.reservation_extension_basis "
            "WHERE reservation_id=%s",
            (current[0]["reservation_id"],),
        ).fetchone()["record"]
        assert basis["contextAdoption"]["digest"] == _digest(data.receipt)
        for name, expected in data.protected.items():
            assert (
                c.execute(
                    "SELECT * FROM draft_provider_budget." + name + " ORDER BY 1,2,3"
                ).fetchall()
                == expected
            )
        for name, expected in data.held_rows.items():
            assert (
                c.execute(
                    "SELECT * FROM draft_provider_budget."
                    + name
                    + " WHERE reservation_id=%s",
                    (data.held,),
                ).fetchall()
                == expected
            )
        assert (
            c.execute(
                "SELECT count(*) n FROM draft_provider_budget.settlements "
                "WHERE reservation_id=%s",
                (data.held,),
            ).fetchone()["n"]
            == 0
        )
    print(
        "NORMAL_BFF_V6_BUDGET_V2: exact context100/$10; effective200/$20; "
        "same ledger; old UNKNOWN held; one local TLS request; same-key0 additions"
    )
