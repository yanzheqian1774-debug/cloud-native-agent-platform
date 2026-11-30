"""Normal exact request + independent POLICY issuer; no lifecycle execution."""

import json
from dataclasses import replace
from types import SimpleNamespace

from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .authority_contracts import AuthorityError, ExactGrant
from .capability_tool_maintenance_policy import Action, Kind
from .execution_domain import ScopeIdentity
from .read_access_recovery import current
from .resource_automation import ResourceAutomation, bound_grants
from .resource_use_domain import canonical_digest
from .test_resource_read_access import was_denied

SCHEMA = "capability-tool-maintenance-access.v1"
PREFIX = "capability-tool-access:"


class PrepareAccess(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: Kind
    action: Action
    commandKey: str = Field(min_length=8, max_length=120)
    identity: str | None = Field(default=None, min_length=1, max_length=200)
    revision: str | None = Field(default=None, min_length=1, max_length=200)
    digest: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    expectedVersion: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def exact_selection(self):
        fields = (self.identity, self.revision, self.digest, self.expectedVersion)
        if self.action in {"IMPORT", "CREATE"}:
            expected = {
                ("TOOL", "IMPORT"): "tool:collection",
                ("CAPABILITY", "CREATE"): "business-capability:collection",
            }
            if (
                expected.get((self.kind, self.action)) is None
                or self.identity != expected.get((self.kind, self.action))
                or any(
                    v is not None
                    for v in (self.revision, self.digest, self.expectedVersion)
                )
            ):
                raise ValueError("MAINTENANCE_COLLECTION_SELECTION_REQUIRED")
            return self
        if (self.action == "LIST" and any(v is not None for v in fields)) or (
            self.action != "LIST" and any(v is None for v in fields)
        ):
            raise ValueError("MAINTENANCE_EXACT_SELECTION_REQUIRED")
        return self


class ProbeAccess(PrepareAccess):
    # Internal conversion reuses exact selection validation; no public key input.
    commandKey: str = "read-only-probe"

    @model_validator(mode="before")
    @classmethod
    def no_client_command_key(cls, value):
        if isinstance(value, dict) and "commandKey" in value:
            raise ValueError("MAINTENANCE_PROBE_KEY_NOT_ALLOWED")
        return value


class ReadMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: Kind
    identity: str = Field(min_length=1, max_length=200)
    revision: str = Field(min_length=1, max_length=200)
    expectedDigest: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class DiscoveryQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: Kind
    pageSize: int = Field(default=25, ge=1, le=50)
    after: str = Field(default="", max_length=200)


def targets(cmd):
    if cmd.action in {"IMPORT", "CREATE"}:
        owner = "TOOL" if cmd.kind == "TOOL" else "BUSINESS_CAPABILITY"
        return (ExactGrant(owner, cmd.action, cmd.identity),)
    if cmd.kind == "TOOL":
        resource = (
            "tool:collection"
            if cmd.action == "LIST"
            else f"{cmd.identity}:{cmd.revision}"
            if cmd.action == "READ"
            else f"{cmd.identity}:aggregate"
        )
        primary = ExactGrant("TOOL", cmd.action, resource)
        read = ExactGrant("TOOL", "READ", f"{cmd.identity}:{cmd.revision}")
    else:
        resource = (
            "business-capability:collection"
            if cmd.action == "LIST"
            else f"business-capability:{cmd.identity}:aggregate"
            if cmd.action == "REVISE"
            else f"business-capability:{cmd.identity}:{cmd.revision}"
        )
        primary = ExactGrant("BUSINESS_CAPABILITY", cmd.action, resource)
        read = ExactGrant(
            "BUSINESS_CAPABILITY",
            "READ",
            f"business-capability:{cmd.identity}:{cmd.revision}",
        )
    return (primary,) if cmd.action in {"READ", "LIST"} else (read, primary)


class MaintenanceAccess:
    def __init__(self, policy, grants, tools, capabilities, references=None):
        self.policy, self.grants = policy, grants
        self.tools, self.capabilities = tools, capabilities
        self.references = references

    def selected(self, call, cmd, *, require_current_version=True):
        if cmd.action in {"LIST", "IMPORT", "CREATE"}:
            return dict(
                identity=cmd.identity or "",
                creator=None,
                original_name="",
                published=False,
            )
        c = call.connection
        scope = ScopeIdentity(
            call.context.scope.tenant_id, call.context.scope.security_domain
        )
        key = (scope.namespace, scope.security_domain, cmd.identity)
        if cmd.kind == "TOOL":
            if self.tools is None:
                raise AuthorityError("MAINTENANCE_ADAPTER_UNAVAILABLE")
            c.execute(
                "SELECT tool_id FROM tool_definition.definitions WHERE namespace=%s "
                "AND security_domain=%s AND tool_id=%s FOR SHARE",
                key,
            ).fetchone()
            # The owner verifies immutable record digest and exact revision.
            value = self.tools.read(c, scope, cmd.identity, cmd.revision)
            actual_digest, version = value["digest"], value["aggregateVersion"]
            rows = c.execute(
                "SELECT actor_id,result FROM tool_definition.receipts "
                "WHERE namespace=%s "
                "AND security_domain=%s AND result->>'commandKind'='IMPORT' AND "
                "EXISTS(SELECT 1 FROM jsonb_array_elements(result->'items') i WHERE "
                "i->>'toolId'=%s AND i->>'aggregateVersion'='1' AND "
                "i->>'existing'='false') ORDER BY command_id LIMIT 2",
                key,
            ).fetchall()
            creator, name = None, ""
            if len(rows) == 1:
                receipt = rows[0]
                items = [
                    i for i in receipt["result"]["items"] if i["toolId"] == cmd.identity
                ]
                if len(items) != 1:
                    raise AuthorityError("MAINTENANCE_CREATOR_AMBIGUOUS")
                original = self.tools.read(
                    c, scope, cmd.identity, items[0]["revisionId"]
                )
                if (
                    original["digest"] != items[0]["digest"]
                    or original["sourceDigest"] != receipt["result"]["sourceDigest"]
                    or original["sourceDigest"] != value["sourceDigest"]
                ):
                    raise AuthorityError("MAINTENANCE_CREATOR_PROOF_INVALID")
                creator, name = receipt["actor_id"], original["record"]["name"]
            elif rows:
                raise AuthorityError("MAINTENANCE_CREATOR_AMBIGUOUS")
            published = self.tools.was_published(
                c, scope, cmd.identity, cmd.revision, cmd.digest
            )
            operation = value["record"]["operation"]
            if cmd.action in {"TEST", "PUBLISH"} and (
                operation.get("sideEffect") != "read-only"
                or operation.get("source", {}).get("kind") != "API"
                or operation.get("source", {}).get("method") != "GET"
            ):
                raise AuthorityError("MAINTENANCE_TOOL_EFFECT_DENIED")
        else:
            if self.capabilities is None:
                raise AuthorityError("MAINTENANCE_ADAPTER_UNAVAILABLE")
            value = self.capabilities.read(c, scope, cmd.identity, cmd.revision)
            actual_digest = value.content_digest
            head = c.execute(
                "SELECT aggregate_version FROM business_capability.definitions "
                "WHERE namespace=%s AND security_domain=%s "
                "AND capability_id=%s FOR SHARE",
                key,
            ).fetchone()
            version = head["aggregate_version"]
            rows = c.execute(
                "SELECT r.actor_id,v.revision_id FROM business_capability.receipts r "
                "JOIN business_capability.revisions v "
                "USING(namespace,security_domain,capability_id,revision_id) "
                "WHERE r.namespace=%s AND r.security_domain=%s AND r.capability_id=%s "
                "AND r.aggregate_version=1 "
                "AND v.predecessor_revision_id IS NULL LIMIT 2",
                key,
            ).fetchall()
            if len(rows) > 1:
                raise AuthorityError("MAINTENANCE_CREATOR_AMBIGUOUS")
            creator, name = None, ""
            if rows:
                original = self.capabilities.read(
                    c, scope, cmd.identity, rows[0]["revision_id"]
                )
                creator, name = rows[0]["actor_id"], original.title
            published = (
                c.execute(
                    "SELECT 1 FROM business_capability.publications WHERE namespace=%s "
                    "AND security_domain=%s AND capability_id=%s AND revision_id=%s "
                    "AND revision_digest=%s",
                    (*key, cmd.revision, cmd.digest),
                ).fetchone()
                is not None
            )
        if actual_digest != cmd.digest or (
            require_current_version and version != cmd.expectedVersion
        ):
            raise AuthorityError("MAINTENANCE_EXACT_VERSION_CONFLICT")
        return dict(
            identity=cmd.identity,
            creator=creator,
            original_name=name,
            published=published,
        )

    def dependency_grants(self, call, cmd, work):
        if (
            cmd.kind != "CAPABILITY"
            or cmd.action in {"LIST", "CREATE"}
            or not work.prepareSelectedDependencyReads
        ):
            return ()
        from .ontology_service import resource
        from .workbench_resource_directory import target

        scope = ScopeIdentity(
            call.context.scope.tenant_id, call.context.scope.security_domain
        )
        revision = self.capabilities.read(
            call.connection, scope, cmd.identity, cmd.revision
        )
        result = []
        for binding in revision.bindings:
            ref = binding.reference
            if binding.kind.value == "EMPLOYEE":
                grant = ExactGrant(
                    "EMPLOYEE", "READ", f"employee:{ref.resource_id}:{ref.revision_id}"
                )
            elif binding.kind.value == "TOOL":
                grant = ExactGrant(
                    "TOOL", "READ", f"{ref.resource_id}:{ref.revision_id}"
                )
            elif binding.kind.value == "ONTOLOGY":
                grant = ExactGrant(
                    "BUSINESS_ONTOLOGY",
                    "READ",
                    resource(ref.resource_id, ref.revision_id),
                )
            else:
                kind = {
                    "SKILL": "skill",
                    "MCP": "mcp",
                    "KNOWLEDGE": "knowledge",
                    "RUNTIME_PROFILE": "runtime",
                }.get(binding.kind.value)
                if kind is None:
                    raise AuthorityError("MAINTENANCE_DEPENDENCY_UNSUPPORTED")
                grant = target(kind, ref.resource_id, ref.revision_id)
            result.append(grant)
        return tuple(result)

    def validate_dependencies(self, call, cmd):
        if cmd.kind != "CAPABILITY" or cmd.action in {"LIST", "CREATE"}:
            return
        if self.references is None:
            raise AuthorityError("MAINTENANCE_DEPENDENCY_ADAPTER_REQUIRED")
        scope = ScopeIdentity(
            call.context.scope.tenant_id, call.context.scope.security_domain
        )
        revision = self.capabilities.read(
            call.connection, scope, cmd.identity, cmd.revision
        )
        self.references.validate(
            call, revision, require_published=cmd.action == "REVIEW_PUBLISH"
        )

    def check_grants(self, call, grants, members):
        credential_id, _states = (
            grants.authorization.read_linearized_authorization_states(
                call.context,
                members,
                now=grants.clock(),
                generation=grants.generation.generation,
                recovery_epoch=grants.recovery_epoch,
                connection=call.connection,
                configure_transaction=False,
            )
        )
        credential = grants.generation.credential_by_id(
            credential_id
        ) or grants.generation.account_by_id(credential_id)
        if credential_id is None or credential is None:
            raise AuthorityError("MAINTENANCE_AUTHORIZATION_UNAVAILABLE")
        sources = {credential_id, getattr(credential, "grant_source_id", credential_id)}
        for grant in members:
            if (
                current(grants, call.context, (grant,)) in {"REVOKED", "UNAVAILABLE"}
                or was_denied(call.connection, call.context, grant)
                or any(
                    (source, grant)
                    in grants.generation.static_grant_revocation_tombstones
                    for source in sources
                )
            ):
                raise AuthorityError("MAINTENANCE_ACCESS_DENIED")

    def read_metadata(self, call):
        from .business_capability import BusinessCapabilityError
        from .development_administrator import for_call
        from .tool_definition_postgres import ToolStorageError

        request = ReadMetadata.model_validate(call.payload)
        result = dict(
            schemaVersion="capability-tool-maintenance-read-metadata.v1",
            available=False,
            resolvedSelection=None,
            requestedSelection=request.model_dump(mode="json"),
            intendedAction="READ",
            actor=call.context.principal_id,
            scope=[call.context.scope.tenant_id, call.context.scope.security_domain],
            generation=call.policy_generation,
            policyId=self.policy.policyId,
            policyVersion=self.policy.policyVersion,
            policyDigest=self.policy.digest,
            reasonCode="MAINTENANCE_READ_METADATA_UNAVAILABLE",
            executionAuthorized=False,
        )
        if self.grants.generation.generation != call.policy_generation:
            result["reasonCode"] = "MAINTENANCE_GENERATION_CHANGED"
            return result
        try:
            if for_call(call):
                raise AuthorityError("MAINTENANCE_ORDINARY_SUBJECT_REQUIRED")
            self.policy.metadata_candidates(
                call.context, request.kind, self.grants.clock()
            )
            self.policy.authenticate(self.grants, call.context)
            scope = ScopeIdentity(
                call.context.scope.tenant_id, call.context.scope.security_domain
            )
            key = (scope.namespace, scope.security_domain, request.identity)
            if request.kind == "TOOL":
                if self.tools is None:
                    raise AuthorityError("MAINTENANCE_ADAPTER_UNAVAILABLE")
                call.connection.execute(
                    "SELECT tool_id FROM tool_definition.definitions "
                    "WHERE namespace=%s AND security_domain=%s "
                    "AND tool_id=%s FOR SHARE",
                    key,
                ).fetchone()
                value = self.tools.read(
                    call.connection, scope, request.identity, request.revision
                )
                digest, version = value["digest"], value["aggregateVersion"]
            else:
                if self.capabilities is None:
                    raise AuthorityError("MAINTENANCE_ADAPTER_UNAVAILABLE")
                head = call.connection.execute(
                    "SELECT aggregate_version FROM business_capability.definitions "
                    "WHERE namespace=%s AND security_domain=%s "
                    "AND capability_id=%s FOR SHARE",
                    key,
                ).fetchone()
                if head is None:
                    raise AuthorityError("MAINTENANCE_READ_METADATA_NOT_FOUND")
                value = self.capabilities.read(
                    call.connection, scope, request.identity, request.revision
                )
                digest, version = value.content_digest, head["aggregate_version"]
            # Server-owned exact lookup remains the requested immutable revision;
            # the aggregate is current object CAS metadata, never a latest-rev swap.
            cmd = PrepareAccess(
                kind=request.kind,
                action="READ",
                commandKey="read-metadata-only",
                identity=request.identity,
                revision=request.revision,
                digest=digest,
                expectedVersion=version,
            )
            selected = self.selected(call, cmd)
            work = self.policy.work(
                call.context, request.kind, "READ", self.grants.clock(), **selected
            )
            if not work.allowReadMetadataResolution:
                raise AuthorityError("MAINTENANCE_READ_METADATA_NOT_ALLOWED")
            self.check_grants(
                call, bound_grants(self.grants, call.connection), targets(cmd)
            )
            if request.expectedDigest is not None and request.expectedDigest != digest:
                raise AuthorityError("MAINTENANCE_REQUESTED_DIGEST_MISMATCH")
            result.update(
                available=True,
                resolvedSelection=cmd.model_dump(mode="json", exclude={"commandKey"}),
                reasonCode="READ_METADATA_RESOLVED",
            )
        except AuthorityError as error:
            result["reasonCode"] = str(error)
        except (BusinessCapabilityError, ToolStorageError) as error:
            result["reasonCode"] = (
                "MAINTENANCE_READ_METADATA_NOT_FOUND"
                if str(error).endswith("NOT_FOUND")
                else "MAINTENANCE_READ_METADATA_UNAVAILABLE"
            )
        except OSError:
            result["reasonCode"] = "MAINTENANCE_POLICY_UNAVAILABLE"
        return result

    def discovery(self, call):
        """Eligible metadata only; normal LIST never becomes resource-body READ."""
        from .business_capability_publication_postgres import (
            CapabilityPublicationRepository,
        )
        from .development_administrator import for_call

        query = DiscoveryQuery.model_validate(call.payload)
        result = dict(
            schemaVersion="capability-tool-maintenance-discovery.v1",
            available=False,
            reasonCode="MAINTENANCE_DISCOVERY_UNAVAILABLE",
            actor=call.context.principal_id,
            scope=[call.context.scope.tenant_id, call.context.scope.security_domain],
            generation=call.policy_generation,
            policyId=self.policy.policyId,
            policyVersion=self.policy.policyVersion,
            policyDigest=self.policy.digest,
            items=[],
            scannedCount=0,
            nextAfter=None,
            pageScanComplete=False,
            executionAuthorized=False,
        )
        if self.grants.generation.generation != call.policy_generation:
            result["reasonCode"] = "MAINTENANCE_GENERATION_CHANGED"
            return result
        try:
            if for_call(call):
                raise AuthorityError("MAINTENANCE_ORDINARY_SUBJECT_REQUIRED")
            self.policy.metadata_candidates(
                call.context, query.kind, self.grants.clock()
            )
            self.policy.authenticate(self.grants, call.context)
            grants = bound_grants(self.grants, call.connection)
            collection = PrepareAccess(
                kind=query.kind, action="LIST", commandKey="discovery-list-only"
            )
            required = targets(collection)
            self.check_grants(call, grants, required)
            if current(grants, call.context, required) != "EFFECTIVE":
                raise AuthorityError("AUTHORIZATION_NOT_FOUND")
            scope = ScopeIdentity(
                call.context.scope.tenant_id, call.context.scope.security_domain
            )
            if query.kind == "TOOL":
                table, identity = "tool_definition.definitions", "tool_id"
            else:
                table, identity = "business_capability.definitions", "capability_id"
            # Fixed server identifiers; pagination is a scan bound, never a permission.
            rows = call.connection.execute(
                f"SELECT {identity} AS identity FROM {table} WHERE namespace=%s "
                f'AND security_domain=%s AND {identity} COLLATE "C">%s '
                f'ORDER BY {identity} COLLATE "C" LIMIT %s',
                (
                    scope.namespace,
                    scope.security_domain,
                    query.after,
                    query.pageSize + 1,
                ),
            ).fetchall()
            for row in rows[: query.pageSize]:
                resource_id = row["identity"]
                if query.kind == "TOOL":
                    value = self.tools.read(call.connection, scope, resource_id)
                    published, draft = (
                        value["publishedRevisionId"],
                        value["draftRevisionId"],
                    )
                    candidates = tuple(
                        dict.fromkeys(x for x in (draft, published) if x)
                    )
                else:
                    head = call.connection.execute(
                        "SELECT head_revision_id FROM business_capability.definitions "
                        "WHERE namespace=%s AND security_domain=%s "
                        "AND capability_id=%s",
                        (scope.namespace, scope.security_domain, resource_id),
                    ).fetchone()
                    latest = CapabilityPublicationRepository.latest(
                        call.connection, scope, resource_id
                    )
                    published = latest["revision_id"] if latest else None
                    draft = (
                        head["head_revision_id"]
                        if head["head_revision_id"] != published
                        else None
                    )
                    candidates = tuple(
                        dict.fromkeys(x for x in (published, draft) if x)
                    )
                for revision in candidates:
                    metadata = self.read_metadata(
                        replace(
                            call,
                            payload=dict(
                                kind=query.kind, identity=resource_id, revision=revision
                            ),
                        )
                    )
                    if not metadata["available"]:
                        continue
                    selection = metadata["resolvedSelection"]
                    offered = self.probe(replace(call, payload=selection))
                    if not offered["available"]:
                        continue
                    # Titles are projected only after the exact READ preparation offer.
                    if query.kind == "TOOL":
                        title = self.tools.read(
                            call.connection, scope, resource_id, revision
                        )["record"]["name"]
                    else:
                        title = self.capabilities.read(
                            call.connection, scope, resource_id, revision
                        ).title
                    result["items"].append(
                        dict(
                            selection=selection,
                            name=title,
                            publishedRevisionId=published
                            if revision == published
                            else None,
                            draftRevisionId=draft if revision == draft else None,
                            preparationAvailable=True,
                        )
                    )
                    break
            result.update(
                available=True,
                reasonCode=(
                    "ELIGIBLE_METADATA_DISCOVERED"
                    if result["items"]
                    else "NO_ELIGIBLE_METADATA_ON_PAGE"
                    if rows
                    else "DISCOVERY_EMPTY"
                ),
                scannedCount=min(len(rows), query.pageSize),
                nextAfter=rows[query.pageSize - 1]["identity"]
                if len(rows) > query.pageSize
                else None,
                pageScanComplete=len(rows) <= query.pageSize,
            )
        except AuthorityError as error:
            result.update(
                available=False,
                reasonCode=str(error),
                items=[],
                nextAfter=None,
                pageScanComplete=False,
            )
        except OSError:
            result.update(
                available=False, reasonCode="MAINTENANCE_POLICY_UNAVAILABLE", items=[]
            )
        return result

    def probe(self, call):
        cmd = ProbeAccess.model_validate(call.payload)
        selection = cmd.model_dump(mode="json", exclude={"commandKey"})
        result = dict(
            schemaVersion="capability-tool-maintenance-capabilities.v1",
            available=False,
            authorized=False,
            selection=selection,
            intendedAction=cmd.action,
            actor=call.context.principal_id,
            scope=[call.context.scope.tenant_id, call.context.scope.security_domain],
            generation=call.policy_generation,
            policyId=self.policy.policyId,
            policyVersion=self.policy.policyVersion,
            policyDigest=self.policy.digest,
            workExpiresAt=None,
            reasonCode="MAINTENANCE_UNAVAILABLE",
            executionAuthorized=False,
        )
        from .development_administrator import for_call

        if self.grants.generation.generation != call.policy_generation:
            result["reasonCode"] = "MAINTENANCE_GENERATION_CHANGED"
            return result
        grants = bound_grants(self.grants, call.connection)
        try:
            selected = self.selected(call, cmd)
            # These are all owner READ dependencies, never caller-selected targets.
            required = tuple(
                set(
                    (
                        *targets(cmd),
                        *self.dependency_grants(
                            call,
                            cmd,
                            SimpleNamespace(prepareSelectedDependencyReads=True),
                        ),
                    )
                )
            )
            self.check_grants(call, grants, required)
            result["authorized"] = (
                current(grants, call.context, required) == "EFFECTIVE"
            )
            if result["authorized"]:
                self.validate_dependencies(call, cmd)
            if for_call(call):
                raise AuthorityError("MAINTENANCE_ORDINARY_SUBJECT_REQUIRED")
            self.policy.authenticate(self.grants, call.context)
            work = self.policy.work(
                call.context, cmd.kind, cmd.action, self.grants.clock(), **selected
            )
            offered = tuple(
                set((*targets(cmd), *self.dependency_grants(call, cmd, work)))
            )
            if len(offered) > 32:
                raise AuthorityError("MAINTENANCE_TOO_MANY_DEPENDENCIES")
            for purpose, group in (
                (
                    self.policy.readPurpose,
                    tuple(
                        g
                        for g in offered
                        if g.action
                        in {"READ", "LIST", "READ_RESOURCE", "READ_DEFINITION"}
                    ),
                ),
                (
                    self.policy.maintenancePurpose,
                    tuple(
                        g
                        for g in offered
                        if g.action
                        not in {"READ", "LIST", "READ_RESOURCE", "READ_DEFINITION"}
                    ),
                ),
            ):
                if group:
                    grants._validate_requestable(purpose, group)
            if grants.target_validator is None or not all(
                grants.target_validator.is_known_exact_target(
                    call.context, grant, connection=call.connection
                )
                for grant in offered
            ):
                raise AuthorityError("MAINTENANCE_REFERENCE_UNAVAILABLE")
            # A policy that does not offer dependency READ cannot claim it can
            # repair a missing dependency lease for an otherwise valid object.
            omitted = tuple(g for g in required if g not in offered)
            if omitted and current(grants, call.context, omitted) != "EFFECTIVE":
                raise AuthorityError("MAINTENANCE_DEPENDENCY_AUTHORIZATION_REQUIRED")
            result.update(
                available=True,
                workExpiresAt=work.expiresAt.isoformat(),
                reasonCode="ALREADY_AUTHORIZED"
                if result["authorized"]
                else "PREPARATION_AVAILABLE",
            )
        except AuthorityError as error:
            result["reasonCode"] = str(error)
            # Explicit denial/revocation/unavailable storage can never offer a
            # permission repair, regardless of any earlier partial checks.
            if str(error) in {
                "MAINTENANCE_ACCESS_DENIED",
                "MAINTENANCE_AUTHORIZATION_UNAVAILABLE",
            }:
                result["authorized"] = False
        except OSError:
            result["reasonCode"] = "MAINTENANCE_POLICY_UNAVAILABLE"
        return result

    @staticmethod
    def verify_record(call, cmd, row):
        record = row["result"]
        if (
            row["digest"] != canonical_digest(cmd.model_dump(mode="json"))
            or record.get("schemaVersion") != SCHEMA
            or record.get("selection") != cmd.model_dump(mode="json")
            or record.get("actor") != call.context.principal_id
            or record.get("scope")
            != [call.context.scope.tenant_id, call.context.scope.security_domain]
        ):
            raise AuthorityError("MAINTENANCE_COMMAND_CONFLICT")

    def prepare(self, call):
        cmd = PrepareAccess.model_validate(call.payload)
        from .development_administrator import for_call

        if for_call(call):
            raise AuthorityError("MAINTENANCE_ORDINARY_SUBJECT_REQUIRED")
        issuer = self.policy.authenticate(self.grants, call.context)
        if self.grants.generation.generation != call.policy_generation:
            raise AuthorityError("MAINTENANCE_GENERATION_CHANGED")
        scope = (call.context.scope.tenant_id, call.context.scope.security_domain)
        key = PREFIX + canonical_digest(cmd.commandKey)
        payload_digest = canonical_digest(cmd.model_dump(mode="json"))
        for lock in sorted(
            (
                [*scope, call.context.principal_id, key],
                [*scope, cmd.kind, cmd.identity or "collection"],
            )
        ):
            call.connection.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                (json.dumps(lock),),
            )
        selected = self.selected(call, cmd)
        work = self.policy.work(
            call.context, cmd.kind, cmd.action, self.grants.clock(), **selected
        )
        members = tuple(
            sorted(
                set((*targets(cmd), *self.dependency_grants(call, cmd, work))),
                key=lambda g: (g.owner, g.action, g.exact_resource),
            )
        )
        if len(members) > 32:
            raise AuthorityError("MAINTENANCE_TOO_MANY_DEPENDENCIES")
        grants = bound_grants(self.grants, call.connection)
        self.check_grants(call, grants, members)
        old = self.row(call, key)
        if old:
            self.verify_record(call, cmd, old)
            # Re-reading a receipt never silently renews an expired decision.
            if current(grants, call.context, members) != "EFFECTIVE":
                raise AuthorityError("MAINTENANCE_RECEIPT_NOT_EFFECTIVE")
            self.validate_dependencies(call, cmd)
            return old["result"]
        proofs = []
        for purpose, selected_members in (
            (
                self.policy.readPurpose,
                tuple(
                    g
                    for g in members
                    if g.action in {"READ", "LIST", "READ_RESOURCE", "READ_DEFINITION"}
                ),
            ),
            (
                self.policy.maintenancePurpose,
                tuple(
                    g
                    for g in members
                    if g.action
                    not in {"READ", "LIST", "READ_RESOURCE", "READ_DEFINITION"}
                ),
            ),
        ):
            if not selected_members:
                continue
            proofs.append(
                ResourceAutomation.decide(
                    SimpleNamespace(policy=self.policy, grants=grants),
                    call,
                    selected_members,
                    key + ":" + payload_digest + ":" + purpose,
                    work,
                    issuer,
                    purpose=purpose,
                )
            )
        self.validate_dependencies(call, cmd)
        result = dict(
            schemaVersion=SCHEMA,
            commandKey=cmd.commandKey,
            selection=cmd.model_dump(mode="json"),
            actor=call.context.principal_id,
            scope=list(scope),
            policyId=self.policy.policyId,
            policyVersion=self.policy.policyVersion,
            policyDigest=self.policy.digest,
            policyDecisionIds=[p.decision_id for p in proofs],
            issuer=issuer.principal_id,
            workDigest=canonical_digest(work.model_dump(mode="json")),
            generation=call.policy_generation,
            workExpiresAt=work.expiresAt.isoformat(),
            executionAuthorized=False,
        )
        call.connection.execute(
            "INSERT INTO execution_authority.prepared_resource_commands "
            "(namespace,security_domain,actor_id,command_key,digest,result) "
            "VALUES(%s,%s,%s,%s,%s,%s)",
            (*scope, call.context.principal_id, key, payload_digest, Jsonb(result)),
        )
        return result

    @staticmethod
    def row(call, key):
        return call.connection.execute(
            "SELECT digest,result FROM execution_authority.prepared_resource_commands "
            "WHERE namespace=%s AND security_domain=%s "
            "AND actor_id=%s AND command_key=%s",
            (
                call.context.scope.tenant_id,
                call.context.scope.security_domain,
                call.context.principal_id,
                key,
            ),
        ).fetchone()

    def receipt(self, call, command_key):
        row = self.row(call, PREFIX + canonical_digest(command_key))
        if not row:
            raise AuthorityError("MAINTENANCE_RECEIPT_NOT_FOUND")
        # Same qualification and current authorization; GET never submits a request.
        cmd = PrepareAccess.model_validate(row["result"]["selection"])
        if (
            cmd.commandKey != command_key
            or row["result"].get("schemaVersion") != SCHEMA
        ):
            raise AuthorityError("MAINTENANCE_COMMAND_CONFLICT")
        selected = self.selected(call, cmd, require_current_version=False)
        self.policy.authenticate(self.grants, call.context)
        if self.grants.generation.generation != call.policy_generation:
            raise AuthorityError("MAINTENANCE_GENERATION_CHANGED")
        work = self.policy.work(
            call.context, cmd.kind, cmd.action, self.grants.clock(), **selected
        )
        members = tuple(set((*targets(cmd), *self.dependency_grants(call, cmd, work))))
        grants = bound_grants(self.grants, call.connection)
        self.check_grants(call, grants, members)
        if current(grants, call.context, members) != "EFFECTIVE":
            raise AuthorityError("MAINTENANCE_RECEIPT_NOT_EFFECTIVE")
        self.validate_dependencies(call, cmd)
        return row["result"]
