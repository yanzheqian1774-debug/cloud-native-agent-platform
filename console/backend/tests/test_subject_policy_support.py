"""Explicit synthetic finite policies; no deployed pins or browser authority facts."""

from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from agent_console.authority_configuration import (
    LocalAccountBinding,
    RequestabilityRule,
)
from agent_console.authority_contracts import CredentialId
from agent_console.catalogue_dialogue_protocol import DialoguePurposePolicy
from agent_console.catalogue_multisource_protocol import MultisourcePurposePolicy
from agent_console.conversation_experience_admission import (
    ConversationExperienceAdmission,
)
from agent_console.local_accounts import operate
from agent_console.provider_budget_subject_basis import (
    ACCOUNTS,
    AUTO_OWNER,
    PURPOSE,
    AutomaticSubjectPolicy,
    expected_grants,
)
from agent_console.task_delegation import configured_limits, digest
from budget_context_adoption_fixture import pin
from test_local_accounts_postgres import PASSWORD
from test_owned_conversation_understanding import successor


def add_actual_admin_account(e, grants, sessions):
    generation = grants.generation
    existing = generation.account_by_id(CredentialId("local-account:devadmin"))
    if existing is not None:
        assert existing.principal_id == "human:development-admin"
        sessions.authenticator._generation_provider = lambda: grants.generation
        return existing
    credential = replace(
        generation.credentials[0],
        credential_id=CredentialId("expired-development-admin"),
        credential_sha256="9" * 64,
        principal_id="human:development-admin",
        grants=(),
    )
    binding = LocalAccountBinding(
        CredentialId("local-account:devadmin"),
        "devadmin",
        "human:development-admin",
        credential.scope,
        credential.credential_id,
        (),
    )
    generation = replace(
        generation,
        credentials=(*generation.credentials, credential),
        local_accounts=(*generation.local_accounts, binding),
    )
    operate(
        e.repo,
        binding,
        action="CREATE",
        command_id="create-real-admin",
        operator_id="operator:isolated-test",
        now=datetime.now(UTC),
        password=PASSWORD,
    )
    grants._generation_provider = lambda: generation
    grants.authorization._generation_provider = lambda: grants.generation
    sessions.authenticator._generation_provider = lambda: grants.generation
    return binding


def automatic_policy(
    foundation,
    profile,
    configuration,
    runtime,
    tmp,
    name,
    *,
    donor=None,
    planning=False,
):
    now = datetime.now(UTC)
    if donor is None:
        matches = [
            x
            for x in foundation.extension["contextBases"]
            if x["configurationDigest"] == digest(configuration)
        ]
        assert len(matches) == 1
        source = dict(
            kind="ROOT_EXTENSION",
            rootBasis=matches[0],
            runtime=runtime,
            planning=planning,
        )
    else:
        source = dict(
            kind="ADOPTED",
            predecessor=dict(
                commandId=donor["command"]["commandId"],
                recordDigest=digest(donor),
                record=pin(tmp, name + "-donor.json", donor),
            ),
        )
    document = dict(
        schemaVersion="provider-budget-subject-basis-policy.v2",
        purpose=PURPOSE,
        namespace=foundation.scope.namespace,
        securityDomain=foundation.scope.security_domain,
        accounts=ACCOUNTS,
        selection=foundation.selection,
        activationDigest=foundation.activation["digest"],
        originalAuthorizationEvidence=foundation.command[
            "originalAuthorizationEvidence"
        ],
        rootAuthorizationDigest=foundation.command["authorizationDigest"],
        configurationDigest=digest(configuration),
        modelId=profile.binding.resource_id,
        modelRevision=profile.binding.revision_id,
        modelDigest=profile.binding.digest,
        profileRevision=profile.profile_revision_id,
        profileDigest=profile.profile_digest,
        notBefore=(now - timedelta(seconds=1)).isoformat(),
        expiresAt=foundation.command["expiresAt"],
        policyIssuer="policy:f3-conversation-experience",
        sharedCallCap=200,
        sharedCostMicrousd=20000000,
        externalWrites=False,
        grantsInvocation=False,
        doesNotAssertIndividualReview=True,
        automaticReadBindEnabled=True,
        automaticIssuerOwner=AUTO_OWNER,
        grantTTLSeconds=600,
        source=source,
    )
    parsed = AutomaticSubjectPolicy.model_validate(document)
    return pin(tmp, name + "-auto-policy.json", document), parsed


def configure_requestability(grants, policies):
    generation = grants.generation
    extra = tuple(
        RequestabilityRule(g.owner, g.action, g.exact_resource, PURPOSE)
        for p in policies
        for g in expected_grants(p)
    )
    generation = replace(
        generation, requestability=(*generation.requestability, *extra)
    )
    grants._generation_provider = lambda: generation
    grants.authorization._generation_provider = lambda: grants.generation


def funding_root(e, root_service, tmp):
    configuration = configured_limits(
        root_service.profile, root_service.transport.configuration, root_service.budget
    )
    original = e.admission.experience.document
    doc = original.model_dump(mode="json", exclude_none=True)
    doc.update(
        schemaVersion="f3-conversation-experience.v2", configuration=configuration
    )
    for key in (
        "ownedConversationUnderstanding",
        "predecessorSchemaVersion",
        "predecessorPolicyDigest",
    ):
        doc.pop(key, None)
    path = Path(pin(tmp, "actual-root-funding.json", doc)["path"])
    e.admission.configuration = configuration
    e.admission.experience = ConversationExperienceAdmission(path, configuration)
    document = successor(e, path, doc)
    return document, dict(
        path=str(path),
        sha256=__import__("hashlib").sha256(path.read_bytes()).hexdigest(),
    )


def leaf_files(
    principal,
    funding,
    funding_pin,
    services,
    runtime_pins,
    current,
    v5,
    budget_pins,
    selected,
    e,
    tmp,
):
    from agent_console.catalogue_dialogue_runtime import DialogueAdmissionPolicy
    from agent_console.catalogue_multisource_runtime import MultisourceAdmissionPolicy
    from agent_console.conversation_relation_admission import RelationPolicy
    from agent_console.test_subject_experience import SubjectExperienceAdmission
    from agent_console.understanding_adoption_admission import AdoptionPolicy
    from catalogue_business_fixture import configure_scope_for_business_selection
    from test_owned_business_policy import document

    base = dict(funding)
    if principal != "human:demo323-approver":
        base.update(
            schemaVersion="f3-conversation-experience.v4-test-subjects",
            subjectId=principal,
            accountId=ACCOUNTS[principal],
            predecessorSchemaVersion=None,
            predecessorPolicyDigest=None,
            fundingRootPolicy=funding_pin,
            subjectAuthorizationDigests=sorted(
                {p["sha256"] for p in budget_pins.values()}
            ),
        )
    root_pin = (
        funding_pin
        if principal == "human:demo323-approver"
        else pin(tmp, principal.replace(":", "-") + "-root.json", base)
    )
    root_type = (
        ConversationExperienceAdmission
        if principal == "human:demo323-approver"
        else SubjectExperienceAdmission
    )
    root = root_type(
        root_pin["path"],
        configured_limits(
            services["ROOT"].profile,
            services["ROOT"].transport.configuration,
            services["ROOT"].budget,
        ),
    )
    root_digest = root.understanding_policy_digest
    phase_pins = {}
    previous = None
    for kind in (
        "RELATION",
        "ADOPTION",
        "SOURCE_ADOPTION",
        "TYPED_ANSWER",
        "STRUCTURED",
    ):
        cfg = configured_limits(
            services[kind].profile,
            services[kind].transport.configuration,
            services[kind].budget,
        )
        raw = dict(
            schemaVersion="f3-conversation-relation-admission.v1",
            predecessorUnderstandingPolicyDigest=root_digest,
            sharedAllowanceId=root.document.allowanceId,
            configuration=cfg,
            externalWrites=False,
            scopeMode="EXISTING_BUSINESS_WORK",
        )
        cls = RelationPolicy
        if previous is not None:
            cls = AdoptionPolicy
            raw.update(
                schemaVersion="f3-conversation-relation-admission.v2",
                scopeMode="EXISTING_WORK_AND_INITIAL_UNDERSTANDING",
                predecessorRoutingPolicyDigest=previous,
            )
        raw = cls.model_validate(raw).model_dump(mode="json")
        phase_pins[kind] = pin(
            tmp, principal.replace(":", "-") + "-" + kind + ".json", raw
        )
        previous = digest(raw)
    purpose = DialoguePurposePolicy(
        True,
        principal,
        e.context.scope.tenant_id,
        e.context.scope.security_domain,
        v5.profile.profile_revision_id,
        v5.profile.profile_digest,
        "e" * 64,
        datetime.now(UTC) + timedelta(minutes=15),
    )
    old = dict(
        schemaVersion="f3-catalogue-dialogue-admission.v1",
        predecessorUnderstandingPolicyDigest=root_digest,
        sharedAllowanceId=root.document.allowanceId,
        configuration=configured_limits(
            v5.profile, v5.transport.configuration, v5.budget
        ),
        externalWrites=False,
        scopeMode="INITIAL_AND_UNSTARTED_GOAL_DIALOGUE",
        predecessorRoutingPolicyDigest=previous,
        metadataPurpose={
            **asdict(purpose),
            "expires_at": purpose.expires_at.isoformat(),
        },
        metadataPurposeDigest=purpose.policy_digest,
    )
    old = DialogueAdmissionPolicy.model_validate(old).model_dump(mode="json")
    old_pin = pin(tmp, principal.replace(":", "-") + "-v5.json", old)
    new_purpose = MultisourcePurposePolicy(
        True,
        principal,
        e.context.scope.tenant_id,
        e.context.scope.security_domain,
        current.profile.profile_revision_id,
        current.profile.profile_digest,
        "e" * 64,
        purpose.expires_at,
    )
    new = {
        **old,
        "schemaVersion": "f3-catalogue-multisource-admission.v1",
        "scopeMode": "INITIAL_AND_UNSTARTED_GOAL_MULTISOURCE",
        "configuration": configured_limits(
            current.profile, current.transport.configuration, current.budget
        ),
        "predecessorRoutingPolicyDigest": digest(old),
        "metadataPurpose": {
            **asdict(new_purpose),
            "expires_at": new_purpose.expires_at.isoformat(),
        },
        "metadataPurposeDigest": new_purpose.policy_digest,
        "retainedReaders": [
            dict(
                runtimePath=runtime_pins["V5"]["path"],
                runtimeSha256=runtime_pins["V5"]["sha256"],
                policyPath=old_pin["path"],
                policySha256=old_pin["sha256"],
            )
        ],
    }
    new = MultisourceAdmissionPolicy.model_validate(new).model_dump(mode="json")
    current_pin = pin(tmp, principal.replace(":", "-") + "-v6.json", new)
    raw = document()
    raw.update(
        enabled=True,
        subjectId=principal,
        accountId=ACCOUNTS[principal],
        rootPolicyDigest=root.policy_digest,
        rootUnderstandingPolicyDigest=root_digest,
        adoptionPolicyDigest=previous,
        allowanceId=root.document.allowanceId,
        expiresAt=purpose.expires_at.isoformat(),
        retainedReadPolicyDigests=[],
        independentGoalProfile=dict(
            profileRevisionId=services["STRUCTURED"].profile.profile_revision_id,
            profileDigest=services["STRUCTURED"].profile.profile_digest,
            adapterRevision="v4-structured-conversation",
        ),
        schemaVersion="owned-business-admission.v4",
    )
    raw["scopes"][0].update(
        source=selected["source"], sourceContentDigest=selected["sourceContentDigest"]
    )
    raw["scopes"][0]["documentRules"]["source"] = selected["source"]
    if not hasattr(e, "subject_shared_scope"):
        configure_scope_for_business_selection(e, selected, raw)
        e.subject_shared_scope = __import__("copy").deepcopy(raw["scopes"])
    else:
        raw["scopes"] = __import__("copy").deepcopy(e.subject_shared_scope)
    if principal != "human:demo323-approver":
        raw.update(
            schemaVersion="owned-business-admission.v5-test-subjects",
            subjectAuthorizationDigest=budget_pins["V6"]["sha256"],
        )
    owned_pin = pin(tmp, principal.replace(":", "-") + "-owned.json", raw)
    return dict(
        principal=principal,
        accountId=ACCOUNTS[principal],
        experiencePolicy=root_pin,
        phasePolicies=phase_pins,
        currentPolicy=current_pin,
        ownedBusinessPolicy=owned_pin,
        retainedBusinessPolicies=[],
        budgetPolicies=budget_pins,
    )
