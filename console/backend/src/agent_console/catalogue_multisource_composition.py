"""Explicit v6 descriptor parser; no profile/model registration or app enablement."""

from dataclasses import replace

from .catalogue_multisource_protocol import REVISION, WIRE
from .catalogue_multisource_wire import codec_contract
from .conversation_catalogue_input import require
from .draft_assistance_policy import policy_for


def policy_digest():
    return codec_contract()["policyDigest"]


def parse_registered_profile(document, *, allow_local_https_mock=False):
    """Validate the exact new public codec identity before structural transport parsing.

    This does not accept v5 documents as v6, register a model, approve a purpose,
    inherit a budget basis or read any credential. v4 is reused only for the
    unchanged common transport structure; the returned actual profile stays v6.
    """
    from .draft_assistance_bootstrap import _profile

    require(
        document.get("adapter")
        == {"id": "openai-responses-draft", "revision": REVISION},
        "MULTISOURCE_PROFILE_REQUIRED",
    )
    require(
        document.get("outputSchemaVersion") == WIRE
        and document.get("policyDigest") == policy_digest(),
        "DRAFT_POLICY_MISMATCH",
    )
    projected = {
        **document,
        "adapter": {
            "id": "openai-responses-draft",
            "revision": "v4-structured-conversation",
        },
        "outputSchemaVersion": "conversation-understanding-wire.v4",
        "policyDigest": policy_for(
            "v4-structured-conversation", "conversation-understanding-wire.v4"
        ).digest,
    }
    profile, pepper, configuration, budget = _profile(
        projected, allow_local_https_mock=allow_local_https_mock
    )
    return (
        replace(profile, adapter_revision=REVISION, output_schema_version=WIRE),
        pepper,
        configuration,
        budget,
    )
