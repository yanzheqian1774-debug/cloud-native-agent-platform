"""Explicit finite subject assembly over original normal owners and I/O handles."""

import json
from pathlib import Path
from types import MappingProxyType

from starlette.datastructures import State

from .catalogue_dialogue_runtime import CatalogueDialogueComposition
from .catalogue_multisource_runtime import (
    CatalogueMultisourceComposition,
    retained_version,
    subject_root_continuation,
)
from .conversation_catalogue_input import require
from .test_subject_context_chain import attach_budget_subject, build_chain
from .test_subject_dispatch import ExactSubjectServices, SubjectServices
from .test_subject_runtime_policy import PHASES, SubjectSetPolicy
from .test_subject_service_fork import BorrowedServiceComposition, fork_normal_service


class CompositionTarget:
    """State-only target for the existing owner installer, never an HTTP app."""

    def __init__(self, app):
        self.state = State()
        self.state.test_resource_read_policy = getattr(
            app.state, "test_resource_read_policy", None
        )


def load_subject_set(path):
    path = Path(path)
    require(
        path.is_absolute()
        and path.is_file()
        and not path.is_symlink()
        and not path.stat().st_mode & 0o077,
        "TEST_SUBJECT_PRIVATE_SET_REQUIRED",
    )
    value = SubjectSetPolicy.model_validate_json(path.read_text())
    for pin in (
        *value.runtimeFiles.values(),
        value.currentRuntime,
        *(
            p
            for leaf in value.leaves
            for p in (
                leaf.experiencePolicy,
                *leaf.phasePolicies.values(),
                leaf.currentPolicy,
                leaf.ownedBusinessPolicy,
                *leaf.retainedBusinessPolicies,
                *leaf.budgetPolicies.values(),
            )
        ),
    ):
        require(
            not Path(pin.path).stat().st_mode & 0o077,
            "TEST_SUBJECT_PRIVATE_PIN_REQUIRED",
        )
        pin.read()
    return value


def require_subject_root_derivation(old, new, chain):
    """Only the deterministic new V6 policy-pin closure changes a finite actor."""
    require(
        old.principal == new.principal != "human:demo323-approver"
        and old.accountId == new.accountId
        and old.retainedBusinessPolicies == new.retainedBusinessPolicies
        and {k: v for k, v in old.budgetPolicies.items() if k != "V6"}
        == {k: v for k, v in new.budgetPolicies.items() if k != "V6"},
        "TEST_SUBJECT_ROOT_PERIMETER_CHANGED",
    )
    before, after = old.experiencePolicy.read(), new.experiencePolicy.read()
    expected = dict(before)
    require(
        before.get("schemaVersion") == "f3-conversation-experience.v4-test-subjects"
        and old.budgetPolicies["V6"].sha256 in before["subjectAuthorizationDigests"],
        "TEST_SUBJECT_ROOT_ORIGINAL_AUTHORIZATION_REQUIRED",
    )
    expected["subjectAuthorizationDigests"] = [
        new.budgetPolicies["V6"].sha256 if x == old.budgetPolicies["V6"].sha256 else x
        for x in before["subjectAuthorizationDigests"]
    ]
    require(after == expected, "TEST_SUBJECT_ROOT_DERIVATION_CHANGED")
    for kind in PHASES[1:]:
        a, b = old.phasePolicies[kind].read(), new.phasePolicies[kind].read()
        allowed = {
            "predecessorUnderstandingPolicyDigest",
            "predecessorRoutingPolicyDigest",
        }
        require(
            {k: v for k, v in a.items() if k not in allowed}
            == {k: v for k, v in b.items() if k not in allowed},
            "TEST_SUBJECT_PHASE_PERIMETER_CHANGED",
        )
    before, after = old.ownedBusinessPolicy.read(), new.ownedBusinessPolicy.read()
    expected = dict(before)
    expected.update(
        rootPolicyDigest=chain.root.experience.policy_digest,
        rootUnderstandingPolicyDigest=chain.root.experience.understanding_policy_digest,
        adoptionPolicyDigest=chain.services[
            "STRUCTURED"
        ].authorization.context_admission.experience.understanding_policy_digest,
        subjectAuthorizationDigest=new.budgetPolicies["V6"].sha256,
    )
    require(after == expected, "TEST_SUBJECT_OWNED_PERIMETER_CHANGED")


class SubjectHistoricalBusinessRead:
    """Expose only same-actor history reads from a real original work reader."""

    def __init__(self, reader):
        self._reader = reader

    @property
    def policy(self):
        return self._reader.policy

    @property
    def path(self):
        return self._reader.path

    @property
    def retained_read_only(self):
        return True

    def work(self, c, context, problem, **kwargs):
        require(kwargs.get("history") is True, "HISTORY_ONLY")
        require(
            context.principal_id == self.policy.subjectId
            and (context.scope.tenant_id, context.scope.security_domain)
            == (self.policy.tenantId, self.policy.securityDomain),
            "OWNED_BUSINESS_SCOPE_DENIED",
        )
        return self._reader.work(c, context, problem, **kwargs)

    def planning_basis(self, *_args, **_kwargs):
        require(False, "HISTORY_ONLY")


def attach_historical_business_reader(child, chain):
    """Exact old same-actor Owned history, without compatibility override."""
    from .catalogue_business_work_reader import CatalogueBusinessWorkReader
    from .owned_business_policy import OwnedBusinessPolicy
    from .task_delegation import digest

    historical = getattr(child, "historical_chain", None)
    if historical is None:
        return
    old_leaf = historical.leaf
    current = child.owner.work_reader
    old_leaf.ownedBusinessPolicy.read()
    old_policy = OwnedBusinessPolicy.load(old_leaf.ownedBusinessPolicy.path)
    require(
        old_policy.rootPolicyDigest == historical.root.experience.policy_digest
        and old_policy.rootUnderstandingPolicyDigest
        == historical.root.experience.understanding_policy_digest
        and old_policy.adoptionPolicyDigest
        == historical.services[
            "STRUCTURED"
        ].authorization.context_admission.experience.understanding_policy_digest
        and old_policy.subjectAuthorizationDigest
        == old_leaf.budgetPolicies["V6"].sha256,
        "TEST_SUBJECT_HISTORICAL_BUSINESS_POLICY_CHANGED",
    )
    require(
        old_leaf.principal == chain.leaf.principal == current.policy.subjectId
        and old_leaf.accountId == chain.leaf.accountId == current.policy.accountId
        and not current.retained_history
        and old_policy.subjectId == old_leaf.principal
        and old_policy.accountId == old_leaf.accountId,
        "TEST_SUBJECT_HISTORICAL_BUSINESS_IDENTITY_CHANGED",
    )
    expected = old_policy.model_dump(mode="json")
    expected.update(
        rootPolicyDigest=chain.root.experience.policy_digest,
        rootUnderstandingPolicyDigest=chain.root.experience.understanding_policy_digest,
        adoptionPolicyDigest=chain.services[
            "STRUCTURED"
        ].authorization.context_admission.experience.understanding_policy_digest,
        subjectAuthorizationDigest=chain.leaf.budgetPolicies["V6"].sha256,
    )
    require(
        current.policy.model_dump(mode="json") == expected,
        "TEST_SUBJECT_HISTORICAL_BUSINESS_PERIMETER_CHANGED",
    )
    original = [
        c.service.authorization.context_admission
        for c in child.retained_compositions
        if c.service.profile.adapter_revision == "v6-catalogue-multisource"
    ]
    require(
        len(original) == 1
        and original[0].experience.root is historical.root
        and original[0].experience.understanding_policy_digest
        == digest(old_leaf.currentPolicy.read()),
        "TEST_SUBJECT_HISTORICAL_BUSINESS_ROOT_CHANGED",
    )
    retained = CatalogueBusinessWorkReader(
        old_leaf.ownedBusinessPolicy.path,
        current.authorization,
        current.generation,
        current.recovery_epoch,
        catalogue_admission=original[0],
        selection=current.selection,
        _retained_read_only=True,
        environment=current.environment,
    )
    require(
        retained.policy == old_policy and retained.retained_read_only,
        "TEST_SUBJECT_HISTORICAL_BUSINESS_READER_CHANGED",
    )
    # Existing work(history=True) selects by the saved exact policyDigest and
    # performs all original current-account/READ/revocation/source/Plan checks.
    # Neither compatible_history nor any immutable policy is altered.
    current.retained_history[old_policy.digest] = SubjectHistoricalBusinessRead(
        retained
    )


class SubjectBusinessDispatcher:
    """Only methods already taking the real authenticated context are dispatched."""

    def __init__(self, registry):
        self.registry = registry
        self.work_reader = self

    def for_context(self, context):
        return self.registry.for_context(context).business

    def supports(self, c, context, invocation_id):
        return self.for_context(context).supports(c, context, invocation_id)

    def bound_source(self, c, context, problem):
        return self.for_context(context).bound_source(c, context, problem)

    def work(self, c, context, problem, **kwargs):
        return self.for_context(context).work(c, context, problem, **kwargs)

    def planning_basis(self, c, row, source):
        # A persisted planning row, never an HTTP actor field, fixes the owner.
        principal = row.get("subject_id")
        leaf = self.registry.leaves.get(principal)
        require(leaf is not None, "TEST_SUBJECT_PLANNING_OWNER_UNAVAILABLE")
        return leaf.business.work_reader.planning_basis(c, row, source)


class TestSubjectComposition(CatalogueDialogueComposition):
    """Default-absent private v1 composition. Public commands are unchanged."""

    def __init__(
        self,
        service,
        path,
        templates,
        retained_templates,
        *,
        allow_local_https_mock=False,
    ):
        self.service, self.policy_path = service, Path(path)
        self.policy = load_subject_set(path)
        self.templates = MappingProxyType(dict(templates))
        self.retained_templates = tuple(retained_templates)
        require(set(self.templates) == set(PHASES), "TEST_SUBJECT_FULL_PHASES_REQUIRED")
        from .catalogue_multisource_composition import parse_registered_profile
        from .draft_assistance_bootstrap import _profile

        for key, original in self.templates.items():
            profile, _, configuration, _ = _profile(
                self.policy.runtimeFiles[key].read(),
                allow_local_https_mock=allow_local_https_mock,
            )
            require(
                original.profile == profile
                and original.transport.configuration == configuration,
                "TEST_SUBJECT_RUNTIME_CHANGED",
            )
        profile, _, configuration, _ = parse_registered_profile(
            self.policy.currentRuntime.read(),
            allow_local_https_mock=allow_local_https_mock,
        )
        require(
            service.profile == profile
            and service.transport.configuration == configuration,
            "TEST_SUBJECT_CURRENT_RUNTIME_CHANGED",
        )
        require(
            all(
                template.budget.budget_extension == service.budget.budget_extension
                for template in (*self.templates.values(), *self.retained_templates)
            ),
            "TEST_SUBJECT_SHARED_FUNDING_CHANGED",
        )
        self.allow_local_https_mock = allow_local_https_mock
        self.owner = self.registry = None
        self.children = []

    def close(self):
        # Only templates created by this owner are closed; forks borrow pools.
        from .draft_assistance_bootstrap import close_composition_owners

        close_composition_owners(getattr(self, "owned_retained_compositions", ()))

    def before_routes(
        self,
        root,
        previous_service,
        grants,
        authorizer,
        legacy_binding,
        planning_budget_owner,
    ):
        self.authorizer = authorizer
        self.planning_budget_owner = planning_budget_owner
        self.bindings = {}
        self.chains = {}
        for leaf in self.policy.leaves:
            chain = build_chain(leaf, self.templates, root, authorizer)
            current = fork_normal_service(self.service)
            retained = tuple(
                BorrowedServiceComposition(fork_normal_service(x))
                for x in self.retained_templates
            )
            child = CatalogueMultisourceComposition(
                current,
                leaf.currentPolicy.path,
                retained,
                allow_local_https_mock=self.allow_local_https_mock,
            )
            continuity = subject_root_continuation(child.policy)
            historical_chain = None
            if continuity is not None:
                old_group = load_subject_set(continuity.oldSubjectSet.path)
                require(
                    old_group.runtimeFiles == self.policy.runtimeFiles
                    and continuity.principal == leaf.principal
                    and continuity.accountId == leaf.accountId
                    and continuity.newExperiencePolicy == leaf.experiencePolicy
                    and continuity.newPhasePolicies == leaf.phasePolicies
                    and continuity.newOwnedBusinessPolicy == leaf.ownedBusinessPolicy,
                    "TEST_SUBJECT_HISTORICAL_CONTINUITY_CHANGED",
                )
                originals = [
                    x for x in old_group.leaves if x.principal == leaf.principal
                ]
                require(
                    len(originals) == 1, "TEST_SUBJECT_HISTORICAL_ORIGINATOR_REQUIRED"
                )
                old_leaf = originals[0]
                require(
                    old_leaf.accountId == leaf.accountId,
                    "TEST_SUBJECT_HISTORICAL_ACCOUNT_CHANGED",
                )
                old_readers = [
                    x
                    for x in child.policy.retainedReaders
                    if retained_version(x) == "v6"
                ]
                require(
                    len(old_readers) == 1
                    and str(old_readers[0].runtimePath) == old_group.currentRuntime.path
                    and old_readers[0].runtimeSha256 == old_group.currentRuntime.sha256
                    and str(old_readers[0].policyPath) == old_leaf.currentPolicy.path
                    and old_readers[0].policySha256 == old_leaf.currentPolicy.sha256,
                    "TEST_SUBJECT_HISTORICAL_EXACT_READER_REQUIRED",
                )
                require_subject_root_derivation(old_leaf, leaf, chain)
                historical_chain = build_chain(
                    old_leaf, self.templates, root, authorizer
                )
                child.historical_chain = historical_chain
            # The byte-cap gate must see this exact actor's trusted V6 budget
            # policy, never the shared construction template's reviewer donor.
            from .provider_budget_subject_basis import configure_subject_basis
            from .task_delegation import configured_limits

            current.budget.delegation_configuration = configured_limits(
                current.profile, current.transport.configuration, current.budget
            )
            configure_subject_basis(
                current.budget,
                leaf.budgetPolicies["V6"],
                grants.generation,
                grants.authorization,
                grant_service=grants,
            )
            # Ref pins are checked by the original constructor/before_routes.
            arguments = (
                chain.root,
                chain.services["STRUCTURED"],
                grants,
                authorizer,
                legacy_binding,
                planning_budget_owner,
            )
            if historical_chain is None:
                bind = child.before_routes(*arguments)
            else:
                bind = child.before_routes(
                    *arguments, historical_chain=historical_chain
                )
            attach_budget_subject(
                child.admission,
                current.budget,
                leaf.budgetPolicies["V6"],
                grants,
            )
            for old in retained:
                if old.service.profile.adapter_revision == "v6-catalogue-multisource":
                    # Historical exact reader only: never issue V5 or new-V6 rights.
                    continue
                attach_budget_subject(
                    old.service.authorization.context_admission,
                    old.service.budget,
                    (
                        historical_chain.leaf if historical_chain is not None else leaf
                    ).budgetPolicies["V5"],
                    grants,
                )
            self.children.append((leaf, chain, child))
            self.chains[leaf.principal] = chain
            self.bindings[leaf.principal] = bind

        # The normal bootstrap registers this handle before request-bound leaf
        # dispatch exists. Anchor it to a real, normally configured current owner;
        # the unconfigured construction template is never a runtime read/admission.
        self.service = configured_representative(self.service, self.children)
        from .test_subject_planning import SubjectPlanningExperience

        planning = root.planning
        require(planning is not None, "TEST_SUBJECT_PLANNING_OWNER_REQUIRED")
        pins = {leaf.budgetPolicies["PLANNING"].sha256 for leaf in self.policy.leaves}
        require(len(pins) == 1, "TEST_SUBJECT_SHARED_PLANNING_POLICY_REQUIRED")
        require(
            planning_budget_owner.ledger_id == root.configuration["ledger_id"]
            and planning_budget_owner.allowance_id
            == root.experience.document.allowanceId
            and planning_budget_owner.budget_extension
            == self.service.budget.budget_extension,
            "TEST_SUBJECT_SHARED_FUNDING_CHANGED",
        )
        planning_budget_owner.delegation_configuration = planning.configuration
        attach_budget_subject(
            planning,
            planning_budget_owner,
            self.policy.leaves[0].budgetPolicies["PLANNING"],
            grants,
        )
        planning.conversation_experience = SubjectPlanningExperience(
            self.chains,
            planning.configuration,
        )
        from .test_subject_planning import SubjectWorkAuthorization

        authorizer.conversation_work_authorization = SubjectWorkAuthorization(
            planning,
            planning.conversation_experience,
        )
        for chain in self.chains.values():
            chain.root.planning = planning
        from .test_subject_dispatch import SubjectAdmissionOwners

        self.subject_admission_owners = SubjectAdmissionOwners(self.children, planning)

        def bind(c, context, kind, result, **kwargs):
            require(self.registry is not None, "TEST_SUBJECT_COMPOSITION_INCOMPLETE")
            self.registry.for_context(context)
            return self.bindings[context.principal_id](
                c, context, kind, result, **kwargs
            )

        return bind

    def after_actions(self, app, automation, actions):
        require(self.registry is None, "TEST_SUBJECT_ALREADY_CONFIGURED")
        require(
            load_subject_set(self.policy_path) == self.policy,
            "TEST_SUBJECT_CONFIGURATION_CHANGED",
        )
        rows = []
        for leaf, chain, child in self.children:
            target = CompositionTarget(app)
            # Child installer only assigns this slot, so restore it until all
            # exact leaves have passed original normal owner construction.
            old = getattr(automation, "owned_business", None)
            try:
                child.after_actions(
                    target,
                    automation,
                    actions,
                    environment={
                        "OWNED_BUSINESS_ADMISSION_POLICY": str(
                            leaf.ownedBusinessPolicy.path
                        ),
                        "OWNED_BUSINESS_RETAINED_HISTORY_POLICIES": json.dumps(
                            [str(pin.path) for pin in leaf.retainedBusinessPolicies]
                        ),
                    },
                )
            finally:
                automation.owned_business = old
            attach_historical_business_reader(child, chain)
            rows.append(
                SubjectServices(
                    leaf.principal,
                    child.service,
                    chain.services["ROOT"],
                    chain.services["STRUCTURED"],
                    tuple(chain.services[k] for k in PHASES[1:-1])
                    + tuple(c.service for c in child.retained_compositions),
                    child.owner,
                    child.service.catalogue_input,
                    child.owner.selection,
                )
            )
        registry = ExactSubjectServices(rows, repository=self.service.repository)
        self.registry = registry
        self.business_dispatcher = SubjectBusinessDispatcher(registry)
        # Existing historical/correction setup retains its real reviewer owner;
        # request-bound automation and reads use exact typed leaf selection.
        self.owner = registry.leaves["human:demo323-approver"].business
        automation.owned_business = self.business_dispatcher
        self.planning_budget_owner.owned_business = self.business_dispatcher
        app.state.test_subject_services = registry

    def require_configured(self, app):
        require(
            self.registry is not None
            and getattr(app.state, "test_subject_services", None) is self.registry,
            "TEST_SUBJECT_COMPOSITION_INCOMPLETE",
        )
        for name in (
            "owned_business_creation_read",
            "owned_business_criterion_read",
            "owned_business_planning_start_read",
        ):
            original = getattr(app.state, name, None)
            require(original is not None, "TEST_SUBJECT_BUSINESS_READERS_REQUIRED")
            setattr(app.state, name, SubjectBusinessRead(self.registry, original))


class SubjectBusinessRead:
    def __init__(self, registry, original):
        self.registry = registry
        self.readers = MappingProxyType(
            {
                principal: type(original)(
                    leaf.business, original.authorizer, original.problems
                )
                for principal, leaf in registry.leaves.items()
            }
        )

    def read(self, context, *args, **kwargs):
        self.registry.for_context(context)
        return self.readers[context.principal_id].read(context, *args, **kwargs)


def configured_representative(template, children):
    representative = next(
        child.service
        for leaf, _chain, child in children
        if leaf.principal == "human:demo323-approver"
    )
    require(
        representative.profile == template.profile
        and representative.transport.configuration == template.transport.configuration
        and representative.budget.pool is template.budget.pool
        and representative.repository is template.repository,
        "TEST_SUBJECT_REPRESENTATIVE_CHANGED",
    )
    return representative
