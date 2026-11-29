"""Explicit account routes; never use conversation action/payload journals."""

from uuid import UUID

from anyio import CapacityLimiter, to_thread
from fastapi import Request
from fastapi.responses import JSONResponse
from psycopg import Error as DatabaseError
from pydantic import ValidationError

from .account_maintenance import AccountCommand, PasswordChange
from .authority_contracts import AuthorityError

PREFIX = "/api/workbench/v1"


def install_account_maintenance(owner):
    def install(app, authenticate, require_csrf, policy):
        limiter = CapacityLimiter(2)

        async def call(request, function, *, model=None):
            try:
                session, ctx = authenticate(request)
                command = None
                if model is not None:
                    require_csrf(request, session)
                    body = await request.body()
                    if len(body) > min(policy.maximum_body_bytes, 4096):
                        return JSONResponse(
                            {"reasonCode": "REQUEST_TOO_LARGE"}, status_code=413
                        )
                    try:
                        command = model.model_validate_json(body)
                    except ValidationError:
                        return JSONResponse(
                            {"reasonCode": "REQUEST_INVALID"}, status_code=422
                        )
                if request.query_params:
                    return JSONResponse(
                        {"reasonCode": "REQUEST_INVALID"}, status_code=422
                    )
                result = await to_thread.run_sync(
                    lambda: function(ctx, command),
                    abandon_on_cancel=False,
                    limiter=limiter,
                )
                return JSONResponse(result)
            except AuthorityError as exc:
                status = {
                    "AUTHENTICATION_REQUIRED": 401,
                    "CSRF_VALIDATION_FAILED": 403,
                    "ACCOUNT_ACTION_FORBIDDEN": 403,
                    "ACCOUNT_COMMAND_UNAVAILABLE": 404,
                    "ACCOUNT_CURRENT_PASSWORD_INVALID": 422,
                    "LOCAL_PASSWORD_POLICY": 422,
                    "LOCAL_ACCOUNT_COMMAND_INVALID": 422,
                    "ACCOUNT_REVISION_CONFLICT": 409,
                    "IDEMPOTENCY_PAYLOAD_CONFLICT": 409,
                    "LOCAL_ACCOUNT_UNAVAILABLE": 409,
                    "AUTHORITY_STORAGE_UNAVAILABLE": 503,
                    "AUTHORITY_RECOVERY_REQUIRED": 503,
                    "AUTHORIZATION_NOT_FOUND": 403,
                }.get(exc.reason_code, 503)
                return JSONResponse({"reasonCode": exc.reason_code}, status_code=status)
            except DatabaseError:
                return JSONResponse(
                    {"reasonCode": "ACCOUNT_RESULT_UNAVAILABLE"}, status_code=503
                )

        async def directory(request: Request):
            return await call(request, lambda ctx, _: owner.directory(ctx))

        async def command(request: Request):
            return await call(
                request,
                lambda ctx, value: owner.execute(
                    ctx, request.path_params["account_id"], value
                ),
                model=AccountCommand,
            )

        async def password(request: Request):
            def execute(ctx, value):
                # Account id is derived server-side, never browser supplied.
                with owner.transaction(ctx) as c:
                    account_id = owner._own_binding(c, ctx).credential_id
                return owner.execute(ctx, account_id, value)

            response = await call(request, execute, model=PasswordChange)
            if response.status_code == 200:
                response.delete_cookie(
                    "__Host-workbench_session",
                    path="/",
                    secure=True,
                    httponly=True,
                    samesite="strict",
                )
            return response

        async def read_command(request: Request):
            try:
                key = UUID(request.path_params["command_id"])
            except ValueError:
                return JSONResponse({"reasonCode": "REQUEST_INVALID"}, status_code=422)
            return await call(
                request,
                lambda ctx, _: owner.read_command(
                    ctx, request.path_params["account_id"], key
                ),
            )

        app.add_api_route(PREFIX + "/local-accounts", directory, methods=["GET"])
        app.add_api_route(
            PREFIX + "/local-accounts/{account_id}/commands", command, methods=["POST"]
        )
        app.add_api_route(
            PREFIX + "/local-accounts/{account_id}/commands/{command_id}",
            read_command,
            methods=["GET"],
        )
        app.add_api_route(PREFIX + "/account/password", password, methods=["POST"])

    return install
