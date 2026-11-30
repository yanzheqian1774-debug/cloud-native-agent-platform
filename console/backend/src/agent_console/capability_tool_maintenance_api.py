"""Optional owner access preparation. No browser-provided grants or issuer."""

from dataclasses import replace

from fastapi import Request
from pydantic import ValidationError

from .business_capability import BusinessCapabilityError
from .capability_tool_maintenance import (
    DiscoveryQuery,
    PrepareAccess,
    ProbeAccess,
    ReadMetadata,
)
from .tool_definition_postgres import ToolStorageError
from .workbench_bff import PREFIX, WorkbenchBoundaryError
from .workbench_owner_authorization import (
    AuthorizedOwnerAuthority,
    AuthorizedOwnerCall,
    WorkbenchOwnerError,
)


def install_maintenance_access(manager, authorizer):
    def install(app, authenticate, require_csrf, policy):
        def run(request, operation, *, allow_query=False):
            if request.query_params and not allow_query:
                raise WorkbenchBoundaryError("REQUEST_INVALID", 422)
            with (
                authorizer.controller.protected_request() as generation,
                authorizer.repository.connection_scope() as connection,
            ):
                session, context = authenticate(request)
                if request.method != "GET":
                    require_csrf(request, session)
                connection.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
                authority = AuthorizedOwnerAuthority(
                    authorizer, context, connection, generation.generation, ()
                )
                call = AuthorizedOwnerCall(
                    "CAPABILITY_TOOL_MAINTENANCE_ACCESS",
                    context,
                    connection,
                    {},
                    {},
                    {},
                    (),
                    authority,
                    generation.generation,
                    authorizer.controller.readiness.recovery_epoch,
                )
                try:
                    return {
                        "schemaVersion": "workbench-operation.v1",
                        "result": operation(call),
                    }
                except (BusinessCapabilityError, ToolStorageError) as exc:
                    raise WorkbenchOwnerError(
                        "MAINTENANCE_REFERENCE_UNAVAILABLE", 409
                    ) from exc

        @app.get(PREFIX + "/capability-tool-maintenance/discovery")
        def discovery(request: Request):
            if len(request.query_params.multi_items()) != len(request.query_params):
                raise WorkbenchBoundaryError("REQUEST_INVALID", 422)
            try:
                body = DiscoveryQuery.model_validate(dict(request.query_params))
            except ValidationError as exc:
                raise WorkbenchBoundaryError("REQUEST_INVALID", 422) from exc
            return run(
                request,
                lambda call: manager.discovery(
                    replace(call, payload=body.model_dump(mode="json"))
                ),
                allow_query=True,
            )

        @app.get(PREFIX + "/capability-tool-maintenance/capabilities")
        def capabilities(request: Request):
            if len(request.query_params.multi_items()) != len(request.query_params):
                raise WorkbenchBoundaryError("REQUEST_INVALID", 422)
            try:
                body = ProbeAccess.model_validate(dict(request.query_params))
            except ValidationError as exc:
                raise WorkbenchBoundaryError("REQUEST_INVALID", 422) from exc
            return run(
                request,
                lambda call: manager.probe(
                    replace(
                        call,
                        payload=body.model_dump(mode="json", exclude={"commandKey"}),
                    )
                ),
                allow_query=True,
            )

        @app.get(PREFIX + "/capability-tool-maintenance/read-metadata")
        def read_metadata(request: Request):
            if len(request.query_params.multi_items()) != len(request.query_params):
                raise WorkbenchBoundaryError("REQUEST_INVALID", 422)
            try:
                body = ReadMetadata.model_validate(dict(request.query_params))
            except ValidationError as exc:
                raise WorkbenchBoundaryError("REQUEST_INVALID", 422) from exc
            return run(
                request,
                lambda call: manager.read_metadata(
                    replace(call, payload=body.model_dump(mode="json"))
                ),
                allow_query=True,
            )

        root = PREFIX + "/capability-tool-maintenance/access"

        @app.post(root)
        def prepare(request: Request, body: PrepareAccess):
            return run(
                request,
                lambda call: manager.prepare(
                    replace(call, payload=body.model_dump(mode="json"))
                ),
            )

        @app.get(root + "/{command_key}")
        def receipt(request: Request, command_key: str):
            return run(request, lambda call: manager.receipt(call, command_key))

    return install
