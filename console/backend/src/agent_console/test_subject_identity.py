"""Closed private test-account composition identities; not role authorization."""

from types import MappingProxyType

NAMESPACE = "s5-323-demo"
DOMAIN = "isolated-real-demo"
TEST_SUBJECTS = MappingProxyType(
    {
        "human:demo323-requester": "local-account:demo324",
        "human:demo323-approver": "local-account:reviewer324",
        "human:development-admin": "local-account:devadmin",
    }
)


def exact_test_identity(tenant, domain, principal, account):
    return (tenant, domain) == (NAMESPACE, DOMAIN) and TEST_SUBJECTS.get(
        principal
    ) == account
