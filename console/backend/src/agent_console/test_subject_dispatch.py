"""Immutable exact-subject service selection; it never grants or changes callers."""

from dataclasses import dataclass
from types import MappingProxyType

from .conversation_catalogue_input import require
from .draft_assistance import DraftScope, draft_invocation_target
from .test_subject_identity import DOMAIN, NAMESPACE, TEST_SUBJECTS


@dataclass(frozen=True)
class SubjectServices:
    principal: str
    current: object
    root: object
    routing: object
    retained: tuple
    business: object = None
    input: object = None
    selection: object = None


class ExactSubjectServices:
    def __init__(self, leaves, *, repository):
        rows = tuple(leaves)
        require(
            all(isinstance(x, SubjectServices) for x in rows),
            "TEST_SUBJECT_TYPED_LEAF_REQUIRED",
        )
        require(
            len(rows) == 3 and {x.principal for x in rows} == set(TEST_SUBJECTS),
            "TEST_SUBJECT_EXACT_THREE_REQUIRED",
        )
        for row in rows:
            require(
                isinstance(row, SubjectServices), "TEST_SUBJECT_TYPED_LEAF_REQUIRED"
            )
            for service in (row.current, row.root, row.routing, *row.retained):
                require(
                    (
                        service.profile.scope.namespace,
                        service.profile.scope.security_domain,
                    )
                    == (NAMESPACE, DOMAIN),
                    "TEST_SUBJECT_SERVICE_DOMAIN_CHANGED",
                )
            require(
                row.current.profile == rows[0].current.profile
                and row.root.profile == rows[0].root.profile
                and row.routing.profile == rows[0].routing.profile,
                "TEST_SUBJECT_CURRENT_PROFILE_CHANGED",
            )
        self.leaves = MappingProxyType({x.principal: x for x in rows})
        self.repository = repository

    def for_context(self, context):
        require(
            (context.scope.tenant_id, context.scope.security_domain)
            == (NAMESPACE, DOMAIN),
            "TEST_SUBJECT_SCOPE_DENIED",
        )
        leaf = self.leaves.get(context.principal_id)
        require(leaf is not None, "TEST_SUBJECT_NOT_CONFIGURED")
        return leaf

    def for_invocation(self, context, identity):
        # The persisted originator is data used to select its original reader.
        # service.read still receives the real viewer for D12/current READ checks.
        require(
            (context.scope.tenant_id, context.scope.security_domain)
            == (NAMESPACE, DOMAIN),
            "TEST_SUBJECT_SCOPE_DENIED",
        )
        value = self.repository.get(DraftScope.from_context(context), identity)
        require(value is not None, "DRAFT_ASSISTANCE_NOT_FOUND")
        leaf = self.leaves.get(value.initiating_principal_id)
        require(leaf is not None, "TEST_SUBJECT_ORIGINATOR_NOT_CONFIGURED")
        candidates = []
        for service in (leaf.current, leaf.root, leaf.routing, *leaf.retained):
            if service not in candidates:
                candidates.append(service)
        matched = [
            s
            for s in candidates
            if s.profile.profile_revision_id == value.profile_revision_id
            and value.model_target
            == draft_invocation_target(
                value.context_id,
                value.turn_id,
                value.invocation_id,
                value.snapshot_candidate_id,
                s.profile.binding,
            )
            and (
                value.snapshot is None
                or (
                    s.profile.profile_digest == value.snapshot.profile_digest
                    and s.profile.adapter_revision == value.snapshot.adapter_revision
                )
            )
        ]
        require(len(matched) == 1, "TEST_SUBJECT_EXACT_READER_UNAVAILABLE")
        return matched[0]


def configured_services(app):
    value = getattr(app.state, "test_subject_services", None)
    if value is not None:
        require(
            isinstance(value, ExactSubjectServices),
            "TEST_SUBJECT_TYPED_REGISTRY_REQUIRED",
        )
    return value


def catalogue_input_for(app, context):
    registry = configured_services(app)
    return (
        registry.for_context(context).input
        if registry is not None
        else getattr(app.state, "conversation_catalogue_input", None)
    )


def selection_for(app, context):
    registry = configured_services(app)
    return (
        registry.for_context(context).selection
        if registry is not None
        else getattr(app.state, "catalogue_source_selection", None)
    )


class SubjectAdmissionOwners:
    """Exact stored originator/config/policy registration, never viewer authority."""

    def __init__(self, children, planning):
        from .context_call_admission import ContextCallAdmission

        rows = tuple(children)
        require(
            len(rows) == 3
            and {leaf.principal for leaf, _, _ in rows} == set(TEST_SUBJECTS),
            "TEST_SUBJECT_EXACT_THREE_REQUIRED",
        )
        self.entries = {}
        self.planning = planning
        self.root_digests = {}
        for leaf, chain, child in rows:
            owners = (
                *(s.authorization.context_admission for s in chain.services.values()),
                child.admission,
                *(
                    x.service.authorization.context_admission
                    for x in child.retained_compositions
                ),
            )
            require(
                all(
                    isinstance(x, ContextCallAdmission)
                    and x.experience.document.subjectId == leaf.principal
                    for x in owners
                ),
                "TEST_SUBJECT_ADMISSION_OWNERS_REQUIRED",
            )
            self.entries[leaf.principal] = owners
            self.root_digests[leaf.principal] = chain.root.experience.policy_digest
        self.entries = MappingProxyType(self.entries)
        self.root_digests = MappingProxyType(self.root_digests)

    def for_row(self, row):
        record = row["record"]
        principal = row["subject_id"]
        registered = self.entries.get(principal, ())
        if record.get("phase", "understanding") == "planning":
            if self.planning.configuration == record.get(
                "configuration"
            ) and self.root_digests.get(principal) == record.get(
                "experience_policy_digest"
            ):
                require(
                    record.get("subject_id") == principal,
                    "TEST_SUBJECT_ADMISSION_CHANGED",
                )
                return self.planning
            return None
        matches = [
            owner
            for owner in registered
            if owner.configuration == record.get("configuration")
            and owner.experience.understanding_policy_digest
            == record.get("owned_understanding_policy_digest")
        ]
        require(len(matches) <= 1, "TEST_SUBJECT_ADMISSION_AMBIGUOUS")
        if matches:
            require(
                record.get("subject_id") == principal, "TEST_SUBJECT_ADMISSION_CHANGED"
            )
            return matches[0]
        return None
