"""Reuse original normal context owners for one real test subject; no new grants API."""

from dataclasses import dataclass

from .context_call_admission import ContextCallAdmission
from .conversation_catalogue_input import require
from .conversation_experience_admission import ConversationExperienceAdmission
from .conversation_relation_admission import configure as configure_relation
from .draft_assistance_authorization import GrantAdministrationDraftAuthorization
from .owned_business_policy import OwnedBusinessPolicy
from .task_delegation import configured_limits
from .test_subject_experience import SubjectExperienceAdmission, SubjectExperiencePolicy
from .test_subject_runtime_policy import PHASES
from .test_subject_service_fork import fork_normal_service
from .understanding_adoption_admission import configure as configure_adoption


@dataclass(frozen=True)
class SubjectContextChain:
    leaf: object
    root: ContextCallAdmission
    services: dict


def attach_budget_subject(admission, budget, pin, grants):
    from .provider_budget_subject_basis import configure_subject_basis

    configure_subject_basis(
        budget, pin, grants.generation, grants.authorization, grant_service=grants
    )
    require(
        getattr(budget, "delegation_configuration", None) == admission.configuration,
        "TEST_SUBJECT_BUDGET_CONFIGURATION_CHANGED",
    )
    admission.subject_basis_budget_owner = budget
    admission.subject_basis_policy_digest = pin.sha256


def build_chain(leaf, templates, original_root, authorizer):
    require(set(templates) == set(PHASES), "TEST_SUBJECT_FULL_PHASES_REQUIRED")
    document = leaf.experiencePolicy.read()
    require(
        leaf.principal != "human:demo323-approver"
        or document.get("schemaVersion")
        != "f3-conversation-experience.v4-test-subjects",
        "TEST_SUBJECT_REVIEWER_ROOT_MUST_REMAIN_LEGACY",
    )
    services = {kind: fork_normal_service(templates[kind]) for kind in PHASES}
    primary = services["ROOT"]
    cfg = configured_limits(
        primary.profile, primary.transport.configuration, primary.budget
    )
    require(
        cfg == original_root.configuration, "TEST_SUBJECT_ROOT_CONFIGURATION_CHANGED"
    )
    root = ContextCallAdmission(original_root.delegation, cfg)
    if document.get("schemaVersion") == "f3-conversation-experience.v4-test-subjects":
        root.experience = SubjectExperienceAdmission(leaf.experiencePolicy.path, cfg)
        require(
            set(root.experience.document.subjectAuthorizationDigests)
            == {p.sha256 for p in leaf.budgetPolicies.values()},
            "TEST_SUBJECT_AUTHORIZATION_PINS_CHANGED",
        )
    else:
        require(
            leaf.principal == "human:demo323-approver"
            and leaf.experiencePolicy.path == str(original_root.experience.path),
            "TEST_SUBJECT_LEGACY_ROOT_FORBIDDEN",
        )
        root.experience = ConversationExperienceAdmission(
            leaf.experiencePolicy.path, cfg
        )
        require(
            root.experience.policy_digest == original_root.experience.policy_digest
            and root.experience.understanding_policy_digest
            == original_root.experience.understanding_policy_digest,
            "TEST_SUBJECT_REVIEWER_ROOT_CHANGED",
        )
    require(
        (root.experience.document.subjectId, root.experience.document.accountId)
        == (leaf.principal, leaf.accountId),
        "TEST_SUBJECT_ROOT_IDENTITY_CHANGED",
    )
    grants = root.delegation.grants
    primary.authorization = GrantAdministrationDraftAuthorization(
        grants, authorizer, clock=grants.clock
    )
    primary.authorization.context_admission = root
    primary.budget.context_admission = root
    primary.budget.delegation_configuration = cfg
    attach_budget_subject(root, primary.budget, leaf.budgetPolicies["ROOT"], grants)
    previous = configure_relation(
        services["RELATION"],
        root,
        grants,
        authorizer,
        leaf.phasePolicies["RELATION"].path,
    )
    attach_budget_subject(
        previous, services["RELATION"].budget, leaf.budgetPolicies["RELATION"], grants
    )
    for kind in PHASES[2:]:
        actual = configure_adoption(
            services[kind],
            root,
            previous,
            grants,
            authorizer,
            leaf.phasePolicies[kind].path,
        )
        attach_budget_subject(
            actual, services[kind].budget, leaf.budgetPolicies[kind], grants
        )
        previous = actual
    owned = OwnedBusinessPolicy.load(leaf.ownedBusinessPolicy.path)
    require(
        (owned.subjectId, owned.accountId) == (leaf.principal, leaf.accountId),
        "TEST_SUBJECT_BUSINESS_IDENTITY_CHANGED",
    )
    if isinstance(root.experience.document, SubjectExperiencePolicy):
        require(
            owned.schemaVersion == "owned-business-admission.v5-test-subjects"
            and owned.subjectAuthorizationDigest == leaf.budgetPolicies["V6"].sha256,
            "TEST_SUBJECT_BUSINESS_BASIS_CHANGED",
        )
    return SubjectContextChain(leaf, root, services)
