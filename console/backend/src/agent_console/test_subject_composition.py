"""Explicit finite subject assembly over original normal owners and I/O handles."""

import json
from pathlib import Path
from types import MappingProxyType

from starlette.datastructures import State

from .catalogue_dialogue_runtime import CatalogueDialogueComposition
from .catalogue_multisource_runtime import CatalogueMultisourceComposition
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
            bind = child.before_routes(
                chain.root,
                chain.services["STRUCTURED"],
                grants,
                authorizer,
                legacy_binding,
                planning_budget_owner,
            )
            attach_budget_subject(
                child.admission,
                current.budget,
                leaf.budgetPolicies["V6"],
                grants,
            )
            for old in retained:
                attach_budget_subject(
                    old.service.authorization.context_admission,
                    old.service.budget,
                    leaf.budgetPolicies["V5"],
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
