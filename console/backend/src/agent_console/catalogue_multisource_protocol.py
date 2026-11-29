"""Explicit16 metadata contract; old8 frame and purpose remain unchanged."""

import copy
import json
from dataclasses import dataclass
from types import SimpleNamespace

from .catalogue_dialogue_protocol import project as project_one
from .catalogue_dialogue_protocol import validate_frame as validate_one
from .conversation_catalogue_input import CataloguePurposePolicy, require
from .private_conversation import digest

REVISION = "v6-catalogue-multisource"
WIRE = "conversation-understanding-wire.v6-multisource"
PROTOCOL = "catalogue-multisource.v1"
KIND = "SERVER_AUTHORIZED_SOURCE_CANDIDATES_V3_MULTISOURCE"
PURPOSE = "INITIAL_OR_UNSTARTED_GOAL_MULTISOURCE_METADATA"
MAX_CANDIDATES = 16
MAX_FRAME_BYTES = 24000
MAX_DEPENDENCIES = 48
SCOPE = "FULL_AUTHORIZED_REGISTERED_SYNTHETIC_KNOWLEDGE_SCOPE"
AVAILABILITY = {"CURRENT_VERIFIED", "UNAVAILABLE"}


@dataclass(frozen=True)
class MultisourcePurposePolicy(CataloguePurposePolicy):
    purpose: str = PURPOSE
    maximum_candidates: int = MAX_CANDIDATES
    maximum_frame_bytes: int = MAX_FRAME_BYTES
    maximum_scan_rows: int = 64

    def __post_init__(self):
        require(self.purpose == PURPOSE, "MULTISOURCE_PURPOSE_REQUIRED")
        require(1 <= self.maximum_candidates <= MAX_CANDIDATES)
        require(1024 <= self.maximum_frame_bytes <= MAX_FRAME_BYTES)
        require(16 <= self.maximum_scan_rows <= 128)
        # Reuse only the original identity/expiry/statement bounds; its8/12KB
        # disclosure permission and original policy digest are never reused.
        CataloguePurposePolicy(
            **{
                **{k: v for k, v in self.__dict__.items() if k != "maximum_scan_rows"},
                "purpose": "FIRST_CONVERSATION_UNDERSTANDING_METADATA",
                "maximum_candidates": min(self.maximum_candidates, 8),
                "maximum_frame_bytes": min(self.maximum_frame_bytes, 12000),
            }
        )


def encoded(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()


def token(binding, candidate, policy_digest):
    return digest(
        {
            "version": KIND,
            "binding": binding,
            "candidate": candidate,
            "purposePolicyDigest": policy_digest,
        }
    )


def _one(item, binding, policy_digest):
    return project_one(
        [item],
        binding,
        SimpleNamespace(
            maximum_candidates=8,
            maximum_frame_bytes=12000,
            policy_digest=policy_digest,
        ),
        complete=True,
    )


def project(
    items,
    binding,
    policy,
    *,
    scan_complete=False,
    authority_state="UNAVAILABLE",
    status="AVAILABLE",
    scope_basis=None,
    enumeration_coverage=None,
    truncation_reasons=(),
):
    require(authority_state in AVAILABILITY, "MULTISOURCE_AVAILABILITY_INVALID")
    candidates, truncated = [], False
    for raw in items:
        if len(candidates) >= policy.maximum_candidates:
            truncated = True
            break
        single = _one(raw, binding, policy.policy_digest)
        truncated |= single["truncated"]
        if not single["candidates"]:
            continue
        item = single["candidates"][0]
        item["token"] = token(
            binding,
            {k: v for k, v in item.items() if k != "token"},
            policy.policy_digest,
        )
        candidates.append(item)
    frame = dict(
        kind=KIND,
        purpose=PURPOSE,
        purposePolicyDigest=policy.policy_digest,
        binding=binding,
        status=status
        if candidates or status != "AVAILABLE"
        else "EMPTY_OR_NOT_READABLE",
        coverage="AUTHORIZED_REGISTERED_SYNTHETIC_KNOWLEDGE_ONLY",
        scope=SCOPE,
        scopeBasis=scope_basis or {"kind": "CURRENT_READ_REGISTERED_KNOWLEDGE"},
        enumerationCoverage=enumeration_coverage or {"observedCount": len(items)},
        truncationReasons=list(truncation_reasons),
        authorityState=authority_state,
        truncated=truncated,
        complete=False,
        candidates=candidates,
        executionStarted=False,
    )
    # Byte truncation is visible and can never manufacture semantic uniqueness.
    while (
        len(encoded({**frame, "frameDigest": "0" * 64})) > policy.maximum_frame_bytes
        and candidates
    ):
        candidates.pop()
        frame["truncated"] = True
    if frame["truncated"]:
        frame["truncationReasons"].append("FRAME_CANDIDATE_OR_BYTE_LIMIT")
    frame["complete"] = bool(
        scan_complete
        and authority_state == "CURRENT_VERIFIED"
        and not frame["truncated"]
        and status == "AVAILABLE"
    )
    frame["frameDigest"] = digest(frame)
    return validate_frame(frame)


def validate_frame(frame):
    require(
        isinstance(frame, dict)
        and set(frame)
        == {
            "kind",
            "purpose",
            "purposePolicyDigest",
            "binding",
            "status",
            "coverage",
            "scope",
            "scopeBasis",
            "enumerationCoverage",
            "truncationReasons",
            "authorityState",
            "truncated",
            "complete",
            "candidates",
            "executionStarted",
            "frameDigest",
        },
        "MULTISOURCE_FRAME_INVALID",
    )
    require(
        frame["kind"] == KIND
        and frame["purpose"] == PURPOSE
        and frame["scope"] == SCOPE
        and frame["authorityState"] in AVAILABILITY
        and type(frame["complete"]) is bool
        and type(frame["truncated"]) is bool
        and frame["executionStarted"] is False,
        "MULTISOURCE_FRAME_INVALID",
    )
    require(
        frame["frameDigest"]
        == digest({k: v for k, v in frame.items() if k != "frameDigest"}),
        "MULTISOURCE_FRAME_INVALID",
    )
    require(
        isinstance(frame["candidates"], list)
        and len(frame["candidates"]) <= MAX_CANDIDATES,
        "MULTISOURCE_FRAME_INVALID",
    )
    require(
        not frame["complete"]
        or (
            frame["authorityState"] == "CURRENT_VERIFIED"
            and not frame["truncated"]
            and frame["status"] in {"AVAILABLE", "EMPTY_OR_NOT_READABLE"}
        ),
        "MULTISOURCE_FRAME_INVALID",
    )
    require(
        frame["coverage"] == "AUTHORIZED_REGISTERED_SYNTHETIC_KNOWLEDGE_ONLY"
        and frame["status"]
        in {"AVAILABLE", "EMPTY_OR_NOT_READABLE", "UNAVAILABLE", "PURPOSE_NOT_ADMITTED"}
        and (frame["status"] == "AVAILABLE" or not frame["candidates"]),
        "MULTISOURCE_FRAME_INVALID",
    )
    validate_scope(frame)
    seen = set()
    for item in frame["candidates"]:
        require(
            item["token"]
            == token(
                frame["binding"],
                {k: v for k, v in item.items() if k != "token"},
                frame["purposePolicyDigest"],
            ),
            "MULTISOURCE_FRAME_INVALID",
        )
        key = tuple(item["source"][k] for k in ("resource_id", "revision_id", "digest"))
        require(key not in seen, "MULTISOURCE_DUPLICATE_SOURCE")
        seen.add(key)
        # Exact metadata whitelist/roles/limits are the already-reviewed original
        # structural validator, applied to each item; no subset is used for AUTO.
        old = _one(
            {**copy.deepcopy(item), "synthetic": True},
            frame["binding"],
            frame["purposePolicyDigest"],
        )
        require(
            not old["truncated"] and len(old["candidates"]) == 1,
            "MULTISOURCE_FRAME_INVALID",
        )
        require(
            {k: v for k, v in old["candidates"][0].items() if k != "token"}
            == {k: v for k, v in item.items() if k != "token"},
            "MULTISOURCE_FRAME_INVALID",
        )
        validate_one(old)
    require(len(encoded(frame)) <= MAX_FRAME_BYTES, "MULTISOURCE_FRAME_INVALID")
    return frame


def validate_scope(value):
    basis, coverage, reasons = (
        value[k] for k in ("scopeBasis", "enumerationCoverage", "truncationReasons")
    )
    require(
        isinstance(basis, dict)
        and isinstance(coverage, dict)
        and all(type(v) is int and v >= 0 for v in coverage.values()),
        "MULTISOURCE_SCOPE_INVALID",
    )
    if basis.get("kind") == "CURRENT_STATIC_TEST_READ_KNOWLEDGE_TARGETS":
        require(
            set(basis) == {"kind", "policyDigest"}
            and isinstance(basis["policyDigest"], str)
            and len(basis["policyDigest"]) == 64
            and all(c in "0123456789abcdef" for c in basis["policyDigest"])
            and set(coverage)
            == {"configuredCount", "inspectedCount", "currentHeadCount"}
            and coverage["currentHeadCount"]
            <= coverage["inspectedCount"]
            <= coverage["configuredCount"],
            "MULTISOURCE_SCOPE_INVALID",
        )
    else:
        require(
            basis == {"kind": "CURRENT_READ_REGISTERED_KNOWLEDGE"}
            and set(coverage) == {"observedCount"},
            "MULTISOURCE_SCOPE_INVALID",
        )
    require(
        isinstance(reasons, list)
        and len(reasons) == len(set(reasons))
        and all(
            v
            in {
                "FRAME_CANDIDATE_OR_BYTE_LIMIT",
                "CONFIGURED_ENUMERATION_LIMIT",
                "CONFIGURED_HEAD_UNAVAILABLE",
                "READ_ELIGIBILITY_UNKNOWN",
                "AUTHORITY_UNAVAILABLE",
                "SOURCE_UNAVAILABLE",
            }
            for v in reasons
        )
        and (not value["complete"] or not reasons),
        "MULTISOURCE_SCOPE_INVALID",
    )
    return value
