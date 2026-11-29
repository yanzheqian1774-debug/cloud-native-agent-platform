"""Automatic command codec and transport rejection; not authority evidence."""

from types import SimpleNamespace as NS

import pytest
from agent_console.draft_assistance import DraftAssistanceError
from agent_console.provider_budget_context_adoption import parse_command
from agent_console.provider_budget_subject_basis import (
    AUTO_COMMAND,
    AUTO_OWNER,
    AutomaticBasis,
    configure_native_subject_budget,
    native_subject_binding,
)
from pydantic import ValidationError
from test_provider_budget_subject_basis import doc


def command(tmp):
    value = doc(tmp)
    return {
        **value,
        "schemaVersion": AUTO_COMMAND,
        "automaticSource": AUTO_OWNER,
        "source": {"kind": "ADOPTED", "predecessor": value["predecessor"]},
        "issuerSessionId": None,
    }


def test_automatic_command_is_explicit_version_and_has_no_issuer_session(tmp_path):
    assert isinstance(parse_command(command(tmp_path)), AutomaticBasis)


@pytest.mark.parametrize(
    "fault", ["fourth", "source", "issuer", "browser-policy", "schema"]
)
def test_automatic_command_cannot_self_assert_perimeter(tmp_path, fault):
    value = command(tmp_path)
    if fault == "fourth":
        value["subjectId"] = "human:account-maintenance-acceptance"
    elif fault == "source":
        value["source"]["kind"] = "SELF_DECLARED_ROOT"
    elif fault == "issuer":
        value["issuerSessionId"] = "browser-admin"
    elif fault == "browser-policy":
        value["configuredGeneration"] = {"generation": 36}
    else:
        value["schemaVersion"] = "provider-budget-context-adoption-command.v100"
    with pytest.raises((DraftAssistanceError, ValidationError)):
        parse_command(value)


def test_transport_mapping_never_acts_as_native_owner_proof():
    with pytest.raises(DraftAssistanceError, match="NATIVE_SUBJECT_OWNER_REQUIRED"):
        native_subject_binding(
            None,
            NS(),
            NS(native_subject_budget_call={"actor": "human:demo323-requester"}),
        )
    with pytest.raises(DraftAssistanceError, match="NATIVE_SUBJECT_OWNER_REQUIRED"):
        configure_native_subject_budget(NS(), NS(subject="human:demo323-requester"))
    assert native_subject_binding(None, NS(), NS()) is None
