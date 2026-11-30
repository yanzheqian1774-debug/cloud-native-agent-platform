"""Exact test data derivation; real policy owners, no permission result stubs."""

import json
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

from budget_context_adoption_fixture import pin


class _Files:
    @staticmethod
    def need(value, code):
        if not value:
            raise ValueError(code)

    @staticmethod
    def read(reference):
        path = Path(reference["path"])
        assert sha256(path.read_bytes()).hexdigest() == reference["sha256"]
        return json.loads(path.read_bytes())

    @staticmethod
    def write(path, value):
        return pin(path.parent, path.name, value)


files = _Files()


def derive_subject_metadata(leaf, old_group, new_budget, out):
    """Only demo/admin's exact nine-pin dependency closure; no new rights."""
    from dataclasses import replace
    from types import SimpleNamespace as NS

    from agent_console.catalogue_dialogue_runtime import DialogueExperience
    from agent_console.catalogue_dialogue_runtime import load as old_load
    from agent_console.context_call_admission import ContextCallAdmission
    from agent_console.conversation_relation_admission import RelationExperience
    from agent_console.owned_business_policy import OwnedBusinessPolicy
    from agent_console.test_subject_experience import SubjectExperienceAdmission
    from agent_console.understanding_adoption_admission import AdoptionExperience

    changed = deepcopy(leaf)
    changed["budgetPolicies"]["V6"] = new_budget
    if leaf["principal"] == "human:demo323-approver":
        return changed, None, None, None
    before = files.read(leaf["experiencePolicy"])
    files.need(
        before["schemaVersion"] == "f3-conversation-experience.v4-test-subjects",
        "EXPLICIT_SUBJECT_ROOT_REQUIRED",
    )
    old_sha = leaf["budgetPolicies"]["V6"]["sha256"]
    files.need(
        old_sha in before["subjectAuthorizationDigests"], "ORIGINAL_NINE_PINS_REQUIRED"
    )
    experience = deepcopy(before)
    experience["subjectAuthorizationDigests"] = [
        new_budget["sha256"] if x == old_sha else x
        for x in before["subjectAuthorizationDigests"]
    ]
    prefix = leaf["accountId"].split(":")[-1]
    changed["experiencePolicy"] = files.write(
        out / (prefix + "-experience.json"), experience
    )
    root = ContextCallAdmission(NS(repository=None), experience["configuration"])
    root.experience = SubjectExperienceAdmission(
        changed["experiencePolicy"]["path"], experience["configuration"]
    )
    previous = None
    for kind in (
        "RELATION",
        "ADOPTION",
        "SOURCE_ADOPTION",
        "TYPED_ANSWER",
        "STRUCTURED",
    ):
        document = deepcopy(files.read(leaf["phasePolicies"][kind]))
        document["predecessorUnderstandingPolicyDigest"] = (
            root.experience.understanding_policy_digest
        )
        if previous is not None:
            document["predecessorRoutingPolicyDigest"] = (
                previous.experience.understanding_policy_digest
            )
        ref = files.write(out / (prefix + "-" + kind + ".json"), document)
        changed["phasePolicies"][kind] = ref
        entry = ContextCallAdmission(root.delegation, document["configuration"])
        entry.experience = (
            RelationExperience(root, ref["path"], document["configuration"])
            if previous is None
            else AdoptionExperience(
                root, previous, ref["path"], document["configuration"]
            )
        )
        previous = entry
    old_policy = files.read(leaf["currentPolicy"])
    v5 = [
        r
        for r in old_policy["retainedReaders"]
        if files.read({"path": r["runtimePath"], "sha256": r["runtimeSha256"]})[
            "adapter"
        ]["revision"]
        == "v5-catalogue-dialogue"
    ]
    files.need(len(v5) == 1, "EXACT_ORIGINAL_V5_REQUIRED")
    ref = {"path": v5[0]["policyPath"], "sha256": v5[0]["policySha256"]}
    document = deepcopy(files.read(ref))
    purpose = old_load(ref["path"]).purpose()
    files.need(
        purpose.authorization_reference_digest == leaf["experiencePolicy"]["sha256"],
        "ORIGINAL_PURPOSE_ROOT_FILE_REQUIRED",
    )
    purpose = replace(
        purpose, authorization_reference_digest=changed["experiencePolicy"]["sha256"]
    )
    document.update(
        predecessorUnderstandingPolicyDigest=root.experience.understanding_policy_digest,
        predecessorRoutingPolicyDigest=previous.experience.understanding_policy_digest,
        metadataPurpose={
            **document["metadataPurpose"],
            "authorization_reference_digest": changed["experiencePolicy"]["sha256"],
        },
        metadataPurposeDigest=purpose.policy_digest,
    )
    predecessor = files.write(out / (prefix + "-current-v5-predecessor.json"), document)
    current_v5 = ContextCallAdmission(root.delegation, document["configuration"])
    current_v5.experience = DialogueExperience(
        root, previous, predecessor["path"], document["configuration"]
    )
    owned = deepcopy(files.read(leaf["ownedBusinessPolicy"]))
    owned.update(
        rootPolicyDigest=root.experience.policy_digest,
        rootUnderstandingPolicyDigest=root.experience.understanding_policy_digest,
        adoptionPolicyDigest=previous.experience.understanding_policy_digest,
        subjectAuthorizationDigest=new_budget["sha256"],
    )
    changed["ownedBusinessPolicy"] = files.write(
        out / (prefix + "-owned-business.json"), owned
    )
    OwnedBusinessPolicy.load(changed["ownedBusinessPolicy"]["path"])
    continuity = files.write(
        out / (prefix + "-root-continuity.json"),
        dict(
            schemaVersion="same-v6-subject-root-continuity.v1",
            oldSubjectSet=old_group,
            principal=leaf["principal"],
            accountId=leaf["accountId"],
            newExperiencePolicy=changed["experiencePolicy"],
            newPhasePolicies=changed["phasePolicies"],
            newOwnedBusinessPolicy=changed["ownedBusinessPolicy"],
            currentPredecessorPolicy=predecessor,
        ),
    )
    return (
        changed,
        continuity,
        root.experience.understanding_policy_digest,
        current_v5.experience.understanding_policy_digest,
    )
