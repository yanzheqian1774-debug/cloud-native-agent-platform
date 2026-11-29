"""Private V3 deployment shape only; no authority activation or owner execution."""

import hashlib
from pathlib import Path

import pytest
from agent_console.test_subject_identity import DOMAIN, NAMESPACE, TEST_SUBJECTS
from agent_operator.native_host_policy_set import (
    V2,
    V3,
    DiscoveryLeaf,
    LeafKind,
    PolicySetDiscovery,
)
from agent_operator.native_host_policy_set_config import (
    DI_SOURCES,
    PolicySetConfiguration,
)
from agent_operator.native_host_service_state import write
from test_native_host_policy_set import ControlledDiscovery


def humans():
    leaves = []
    for principal in TEST_SUBJECTS:
        discovery = ControlledDiscovery(principal)
        discovery.scope = (NAMESPACE, DOMAIN, principal)
        discovery.item.update(namespace=NAMESPACE, securityDomain=DOMAIN)
        leaves.append(DiscoveryLeaf(LeafKind.HUMAN_OWNED, discovery))
    return leaves


def test_three_human_routing_keeps_each_owner_and_no_service_fallback():
    leaves = humans()
    router = PolicySetDiscovery(leaves, version=V3)
    assert len(router.page()) == 3
    for leaf in leaves:
        assert router.current(leaf.discovery.item) is leaf.discovery.item
        assert router.maintain(leaf.discovery.item, {}) is leaf.discovery.item
    for _ in range(3):
        assert len(router.page(1)) == 1
    assert all(sum(c == ("page", 1) for c in x.discovery.calls) == 1 for x in leaves)
    with pytest.raises(ValueError, match="NO_MATCH"):
        router.current({**leaves[0].discovery.item, "principalId": "service:old"})
    leaves[0].discovery.failure = True
    before = [list(x.discovery.calls) for x in leaves[1:]]
    with pytest.raises(ValueError, match="revoked"):
        router.current(leaves[0].discovery.item)
    assert [x.discovery.calls for x in leaves[1:]] == before


@pytest.mark.parametrize(
    "fault", ["missing", "duplicate", "outsider", "domain", "service", "v2", "unknown"]
)
def test_human_only_never_generalizes_actor_or_rewrites_v2(fault):
    leaves = humans()
    version = V3
    if fault == "missing":
        leaves.pop()
    elif fault == "duplicate":
        leaves[1] = leaves[0]
    elif fault == "outsider":
        leaves[0].discovery.scope = (
            NAMESPACE,
            DOMAIN,
            "human:account-maintenance-acceptance",
        )
    elif fault == "domain":
        leaves[0].discovery.scope = (NAMESPACE, "other", leaves[0].discovery.scope[2])
    elif fault == "service":
        discovery = ControlledDiscovery("service:old", service=True)
        discovery.scope = (NAMESPACE, DOMAIN, "service:old")
        leaves[0] = DiscoveryLeaf(LeafKind.BOUND_SERVICE, discovery)
    else:
        version = V2 if fault == "v2" else "future"
    with pytest.raises(ValueError):
        PolicySetDiscovery(leaves, version=version)


@pytest.fixture
def pinned_humans(tmp_path):
    import agent_operator.native_host_service_config as config_module

    root = Path(config_module.__file__).resolve().parents[3]
    names = (
        set(DI_SOURCES)
        | {
            "operator/src/agent_operator/" + name
            for name in (
                "native_host_service.py",
                "native_host_service_config.py",
                "native_host_service_discovery.py",
                "native_host_service_state.py",
                "native_host_service_child.py",
                "native_dispatch_host.py",
            )
        }
        | {
            "console/backend/src/agent_console/test_subject_identity.py",
            "console/backend/src/agent_console/test_subject_owned_policy.py",
        }
    )

    def digest(p):
        return hashlib.sha256(p.read_bytes()).hexdigest()

    manifest = tmp_path / "manifest.json"
    write(
        manifest,
        {"source": str(root), "sourceHashes": {n: digest(root / n) for n in names}},
    )
    authority, continuation = (
        tmp_path / "authority.json",
        tmp_path / "continuation.json",
    )
    write(authority, {"synthetic": True})
    write(continuation, {"synthetic": True})
    runtime = tmp_path / "runtime.json"
    write(runtime, {"tls": {"caFile": None}, "synthetic": True})
    ref = dict(
        resource_id="synthetic:resource",
        revision_id="synthetic:revision",
        digest="a" * 64,
    )
    scope = dict(
        scopeId="synthetic-scope",
        authorizationBasisDigest="a" * 64,
        source=ref,
        sourceContentDigest="b" * 64,
        case="sales",
        employees=[ref],
        agents=[ref],
        skills=[ref],
        runtimes=[ref],
        nativeAgentName="synthetic",
        operations=["READ_DATA"],
        effectPolicy="READ_ONLY",
        externalWrites=False,
    )
    leaves = []
    files = []
    for index, (principal, account) in enumerate(TEST_SUBJECTS.items()):
        policy = tmp_path / f"owned-{index}.json"
        write(
            policy,
            dict(
                schemaVersion="owned-business-admission.v5-test-subjects",
                policyId="synthetic",
                policyVersion="v1",
                enabled=True,
                tenantId=NAMESPACE,
                securityDomain=DOMAIN,
                subjectId=principal,
                accountId=account,
                rootPolicyDigest="a" * 64,
                rootUnderstandingPolicyDigest="a" * 64,
                adoptionPolicyDigest="a" * 64,
                ledgerId="ledger:f3-main-experience:20261112",
                allowanceId="synthetic",
                expiresAt="2050-01-01T00:00:00+00:00",
                externalWrites=False,
                scopes=[scope],
                retainedReadPolicyDigests=[],
                subjectAuthorizationDigest="c" * 64,
                independentGoalProfile=dict(
                    profileRevisionId="synthetic",
                    profileDigest="d" * 64,
                    adapterRevision="v4-structured-conversation",
                ),
            ),
        )
        loop = tmp_path / f"loop-{index}.json"
        write(
            loop,
            dict(
                subject=principal,
                authorizationMode="EXACT_ORIGINAL_SUBJECT",
                modelRuntimeFile=str(runtime),
                modelRuntimeDigest=digest(runtime),
            ),
        )
        env = {
            "NATIVE_DISPATCH_DATABASE_URL": "postgresql://postgres@127.0.0.1:1/synthetic",
            "NATIVE_DISPATCH_PREPARED_SKILL": "registered-readonly-v1",
            "NATIVE_DISPATCH_AUTHORITY_CONFIGURATION": str(authority),
            "NATIVE_DISPATCH_CONTINUATION_POLICY": str(continuation),
            "OWNED_BUSINESS_ADMISSION_POLICY": str(policy),
            "NATIVE_LOOP_RUNTIME_FILE": str(loop),
        }
        cfg = dict(
            enabled=True,
            namespace=NAMESPACE,
            securityDomain=DOMAIN,
            principalId=principal,
            stateDirectory=str(tmp_path / "state"),
            manifestPath=str(manifest),
            manifestDigest=digest(manifest),
            policyFiles={
                k: digest(Path(v))
                for k, v in env.items()
                if k
                not in {
                    "NATIVE_DISPATCH_DATABASE_URL",
                    "NATIVE_DISPATCH_PREPARED_SKILL",
                }
            },
            maxHosts=2,
            maxRestarts=3,
            pollSeconds=1,
            readinessSeconds=2,
            shutdownSeconds=2,
        )
        cfg_path, env_path = (
            tmp_path / f"config-{index}.json",
            tmp_path / f"env-{index}.json",
        )
        write(cfg_path, cfg)
        write(env_path, env)
        leaves.append(
            dict(
                kind="HUMAN_OWNED",
                configurationPath=str(cfg_path),
                configurationDigest=digest(cfg_path),
                environmentPath=str(env_path),
                environmentDigest=digest(env_path),
            )
        )
        files.append((cfg_path, cfg, env_path, env, loop))
    target = tmp_path / "human-set.json"
    value = dict(schema=V3, enabled=True, leaves=leaves)
    write(target, value)
    return target, value, files, manifest


def test_real_configuration_pins_three_humans_global_limit_and_source(pinned_humans):
    path, _, _files, manifest = pinned_humans
    config = PolicySetConfiguration(path, environment={})
    assert config.version == V3 and len(config.leaves) == 3
    assert config.value["maxHosts"] == 2
    assert all(kind is LeafKind.HUMAN_OWNED for kind, _ in config.leaves.values())
    for principal in TEST_SUBJECTS:
        assert (
            config.for_candidate(
                dict(namespace=NAMESPACE, securityDomain=DOMAIN, principalId=principal)
            ).value["principalId"]
            == principal
        )
    config.verify()
    manifest.write_bytes(manifest.read_bytes() + b" ")
    with pytest.raises(ValueError, match="HOST_SERVICE_PINNED_SOURCE_CHANGED"):
        config.verify()


@pytest.mark.parametrize(
    "fault",
    [
        "wrong-hash",
        "other-actor",
        "global-limit",
        "missing-source",
        "loop-subject",
        "service-env",
    ],
)
def test_real_configuration_rejects_mismatch_not_just_shape(pinned_humans, fault):
    import json

    path, value, files, manifest = pinned_humans

    def digest(p):
        return hashlib.sha256(p.read_bytes()).hexdigest()

    cfg_path, cfg, env_path, env, loop = files[0]
    if fault == "wrong-hash":
        value["leaves"][0]["configurationDigest"] = "0" * 64
    elif fault == "other-actor":
        cfg["principalId"] = "human:other"
    elif fault == "global-limit":
        cfg["maxHosts"] = 3
    elif fault == "missing-source":
        doc = json.loads(manifest.read_bytes())
        doc["sourceHashes"].pop(
            "console/backend/src/agent_console/test_subject_identity.py"
        )
        write(manifest, doc)
        for cpath, c, *_ in files:
            c["manifestDigest"] = digest(manifest)
            write(cpath, c)
        for leaf in value["leaves"]:
            leaf["configurationDigest"] = digest(Path(leaf["configurationPath"]))
    elif fault == "loop-subject":
        doc = json.loads(loop.read_bytes())
        doc["subject"] = "human:other"
        write(loop, doc)
        cfg["policyFiles"]["NATIVE_LOOP_RUNTIME_FILE"] = digest(loop)
    else:
        env["NATIVE_BOUND_SERVICE_EXECUTION_POLICY"] = str(loop)
        write(env_path, env)
        value["leaves"][0]["environmentDigest"] = digest(env_path)
    if fault not in {"wrong-hash", "missing-source"}:
        write(cfg_path, cfg)
        value["leaves"][0]["configurationDigest"] = digest(cfg_path)
    write(path, value)
    with pytest.raises(ValueError):
        PolicySetConfiguration(path, environment={})
