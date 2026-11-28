"""Explicit final-profile protocol; v5-catalogue/v3/v4 remain separate codecs."""

import copy
from dataclasses import dataclass

from .conversation_catalogue_input import (
    KIND as OLD_KIND,
)
from .conversation_catalogue_input import (
    PURPOSE as OLD_PURPOSE,
)
from .conversation_catalogue_input import (
    CataloguePurposePolicy,
    require,
)
from .conversation_catalogue_input import (
    project as old_project,
)
from .conversation_catalogue_input import (
    token_for as old_token,
)
from .conversation_catalogue_input import (
    validate_frame as old_validate,
)
from .private_conversation import digest

REVISION = "v5-catalogue-dialogue"
WIRE = "conversation-understanding-wire.v5-dialogue"
PROTOCOL = "catalogue-dialogue.v1"
KIND = "SERVER_AUTHORIZED_SOURCE_CANDIDATES_V2_DIALOGUE"
PURPOSE = "INITIAL_OR_UNSTARTED_GOAL_METADATA"


@dataclass(frozen=True)
class DialoguePurposePolicy(CataloguePurposePolicy):
    purpose: str = PURPOSE
    maximum_scan_rows: int = 64

    def __post_init__(self):
        require(self.purpose == PURPOSE, "DIALOGUE_PURPOSE_REQUIRED")
        # Validate unchanged bounds/identity without admitting this new purpose
        # under the predecessor. Actual permits/digest stay this exact policy.
        require(8 <= self.maximum_scan_rows <= 128, "DIALOGUE_SCAN_BOUND_INVALID")
        CataloguePurposePolicy(
            **{
                **{k: v for k, v in self.__dict__.items() if k != "maximum_scan_rows"},
                "purpose": OLD_PURPOSE,
            }
        )


def token(binding, candidate, policy_digest):
    return digest(
        {
            "version": KIND,
            "binding": binding,
            "candidate": candidate,
            "purposePolicyDigest": policy_digest,
        }
    )


def project(items, binding, policy, *, status="AVAILABLE", complete=False):
    frame = old_project(items, binding, policy, status=status)
    by_source = {
        tuple(item["source"][k] for k in ("resource_id", "revision_id", "digest")): item
        for item in items
    }
    for candidate in frame["candidates"]:
        raw = by_source[
            tuple(
                candidate["source"][k] for k in ("resource_id", "revision_id", "digest")
            )
        ]
        title = raw.get("sourceTitle")
        if isinstance(title, str) and 0 < len(title) <= 400:
            candidate["sourceTitle"] = title
        elif title:
            frame["truncated"] = True
        docs = raw.get("documentMetadata")
        if isinstance(docs, list):
            projected = []
            for d in docs[:4]:
                if (
                    not isinstance(d, dict)
                    or d.get("role") not in {"SUBMISSION", "POLICY"}
                    or not all(
                        isinstance(d.get(k), str) and 0 < len(d[k]) <= 400
                        for k in ("id", "title")
                    )
                    or (
                        "scope" in d
                        and (
                            not isinstance(d["scope"], str)
                            or not 0 < len(d["scope"]) <= 200
                        )
                    )
                ):
                    frame["truncated"] = True
                    continue
                projected.append(
                    {k: d[k] for k in ("id", "title", "role", "scope") if k in d}
                )
            if projected:
                import json

                accepted = []
                for entry in projected:
                    candidate["documentMetadata"] = [*accepted, entry]
                    if (
                        len(json.dumps(frame, ensure_ascii=False).encode())
                        > policy.maximum_frame_bytes - 512
                    ):
                        frame["truncated"] = True
                        break
                    accepted.append(entry)
                if accepted:
                    candidate["documentMetadata"] = accepted
                else:
                    candidate.pop("documentMetadata", None)
                projected = accepted
            frame["truncated"] |= len(projected) != len(docs)
    frame.update(
        kind=KIND,
        purpose=PURPOSE,
        complete=bool(
            complete and not frame["truncated"] and frame["status"] == "AVAILABLE"
        ),
    )
    for item in frame["candidates"]:
        item["token"] = token(
            binding,
            {k: v for k, v in item.items() if k != "token"},
            policy.policy_digest,
        )
    frame["frameDigest"] = digest(
        {k: v for k, v in frame.items() if k != "frameDigest"}
    )
    return validate_frame(frame)


def validate_frame(frame):
    require(
        isinstance(frame, dict)
        and frame.get("kind") == KIND
        and frame.get("purpose") == PURPOSE
        and type(frame.get("complete")) is bool,
        "DIALOGUE_FRAME_INVALID",
    )
    require(
        frame.get("frameDigest")
        == digest({k: v for k, v in frame.items() if k != "frameDigest"}),
        "DIALOGUE_FRAME_INVALID",
    )
    require(
        not frame["complete"]
        or (frame["status"] == "AVAILABLE" and not frame["truncated"]),
        "DIALOGUE_FRAME_INVALID",
    )
    for item in frame["candidates"]:
        require(
            item["token"]
            == token(
                frame["binding"],
                {k: v for k, v in item.items() if k != "token"},
                frame["purposePolicyDigest"],
            ),
            "DIALOGUE_FRAME_INVALID",
        )
    # Reuse the complete predecessor whitelist/tuple/bounds validator only for
    # structural data checking. No legacy token or purpose is used for authority.
    legacy = copy.deepcopy(frame)
    legacy.pop("complete")
    legacy.update(kind=OLD_KIND, purpose=OLD_PURPOSE)
    for item in legacy["candidates"]:
        title = item.pop("sourceTitle", None)
        require(
            title is None or (isinstance(title, str) and 0 < len(title) <= 400),
            "DIALOGUE_FRAME_INVALID",
        )
        docs = item.pop("documentMetadata", None)
        if docs is not None:
            require(
                isinstance(docs, list) and 1 <= len(docs) <= 4, "DIALOGUE_FRAME_INVALID"
            )
            for d in docs:
                require(
                    isinstance(d, dict)
                    and set(d) <= {"id", "title", "role", "scope"}
                    and d.get("role") in {"SUBMISSION", "POLICY"}
                    and all(
                        isinstance(d.get(k), str) and 0 < len(d[k]) <= 400
                        for k in ("id", "title")
                    )
                    and (
                        "scope" not in d
                        or (isinstance(d["scope"], str) and 0 < len(d["scope"]) <= 200)
                    ),
                    "DIALOGUE_FRAME_INVALID",
                )
        item["token"] = old_token(
            legacy["binding"],
            {k: v for k, v in item.items() if k != "token"},
            legacy["purposePolicyDigest"],
        )
    legacy["frameDigest"] = digest(
        {k: v for k, v in legacy.items() if k != "frameDigest"}
    )
    old_validate(legacy)
    import json

    require(
        len(json.dumps(frame, ensure_ascii=False).encode()) <= 12000,
        "DIALOGUE_FRAME_INVALID",
    )
    return frame
