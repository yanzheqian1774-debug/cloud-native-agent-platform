"""Capability Tool references retain authoritative fixed-version semantics."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from agent_console.authority_contracts import AuthorityError
from agent_console.business_capability import (
    BindingKind,
    BusinessCapabilityError,
    CapabilityBinding,
    FixedReference,
)
from agent_console.tool_definition_postgres import ToolStorageError
from agent_console.workbench_business_capability import CapabilityReferences
from test_business_capability import capability


def setup():
    revision = replace(
        capability(),
        bindings=(
            CapabilityBinding(
                BindingKind.TOOL,
                FixedReference("tool:one", "revision:old", "a" * 64),
                "读取资料",
            ),
            *capability().bindings,
        ),
    )
    call = SimpleNamespace(
        context=SimpleNamespace(
            principal_id="human:one",
            scope=SimpleNamespace(
                tenant_id=revision.scope.namespace,
                security_domain=revision.scope.security_domain,
            ),
        ),
        connection=object(),
        authority=Mock(),
        operation="READ_CAPABILITY_REVISION",
    )
    tools = Mock()
    tools.read.return_value = {
        "toolId": "tool:one",
        "revisionId": "revision:old",
        "digest": "a" * 64,
        "publishedRevisionId": "revision:new",
        "record": {"name": "文件读取", "state": "DRAFT"},
    }
    tools.was_published.return_value = True
    reader = CapabilityReferences(None, {}, tools=tools)
    # Isolate Tool; the capability schema still requires an employee.
    revision = SimpleNamespace(
        scope=revision.scope, bindings=(revision.bindings[0],), origin=revision.origin
    )
    return reader, call, revision, tools


def test_fixed_tool_uses_authoritative_read_and_publication_receipt():
    reader, call, revision, tools = setup()
    result = reader.validate(call, revision, require_published=True)
    tools.read.assert_called_once_with(
        call.connection, revision.scope, "tool:one", "revision:old"
    )
    tools.was_published.assert_called_once_with(
        call.connection, revision.scope, "tool:one", "revision:old", "a" * 64
    )
    assert call.authority.require.call_args.args[1:] == (
        "TOOL",
        "READ",
        "tool:one:revision:old",
    )
    assert result == [
        {
            "kind": "TOOL",
            "resourceId": "tool:one",
            "revisionId": "revision:old",
            "digest": "a" * 64,
            "name": "文件读取",
        }
    ]


@pytest.mark.parametrize(
    "issue", ["missing_adapter", "denied", "missing", "digest", "tuple", "unpublished"]
)
def test_tool_reference_failures_remain_closed(issue):
    reader, call, revision, tools = setup()
    if issue == "missing_adapter":
        reader.tools = None
    elif issue == "denied":
        call.authority.require.side_effect = AuthorityError("REVOKED")
    elif issue == "missing":
        tools.read.side_effect = ToolStorageError("TOOL_NOT_FOUND")
    elif issue == "digest":
        tools.read.return_value["digest"] = "b" * 64
    elif issue == "tuple":
        tools.read.return_value["revisionId"] = "revision:new"
    elif issue == "unpublished":
        tools.was_published.return_value = False
    with pytest.raises((BusinessCapabilityError, AuthorityError)):
        reader.validate(call, revision, require_published=True)
    if issue in {"missing_adapter", "denied"}:
        tools.read.assert_not_called()


def test_draft_reference_can_be_read_without_inventing_publication():
    reader, call, revision, tools = setup()
    tools.was_published.return_value = False
    assert reader.validate(call, revision)[0]["revisionId"] == "revision:old"
    tools.was_published.assert_not_called()
