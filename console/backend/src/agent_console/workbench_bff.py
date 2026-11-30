"""Closed, session-authenticated Workbench BFF route factory.

This module has no startup side effects.  The public listener must explicitly
compose every domain operation with a transactional owner handler.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import parse_qs

from anyio import CapacityLimiter, to_thread
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from agent_console.authority_contracts import (
    AuthorityError,
    ExactGrant,
    TrustedRequestContext,
)
from agent_console.browser_session_application import BrowserSessionService
from agent_console.grant_administration_application import (
    GrantAdministrationService,
    GrantDecisionCommand,
    GrantRequestCommand,
)
from agent_console.workbench_bff_schemas import (
    WorkbenchAvailableContinuation,
    WorkbenchContinuationInbox,
    WorkbenchGrantDecisionCommand,
    WorkbenchGrantDecisionResult,
    WorkbenchGrantRequestCommand,
    WorkbenchGrantRequestStatus,
    WorkbenchOperationResponse,
    WorkbenchPrincipal,
    WorkbenchSessionMetadata,
    WorkbenchSessionResponse,
)
from agent_console.workbench_owner_authorization import (
    TransactionalOwnerHandler,
    WorkbenchOwnerAuthorization,
    WorkbenchOwnerError,
)

from .request_timing import measured, observe_request

PREFIX = "/api/workbench/v1"
SESSION_COOKIE = "__Host-workbench_session"
UNTRUSTED_IDENTITY_HEADERS = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "x-principal-id",
        "x-tenant-id",
        "x-security-domain",
        "x-product-read-authorized",
        "x-trusted-request-context",
    }
)
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


class WorkbenchBoundaryError(ValueError):
    def __init__(self, reason_code: str, status_code: int) -> None:
        self.reason_code = reason_code
        self.status_code = status_code
        super().__init__(reason_code)


GrantBuilder = Callable[
    [
        TrustedRequestContext,
        Mapping[str, str],
        Mapping[str, Any],
        Mapping[str, Any],
    ],
    Sequence[ExactGrant],
]
PostCommitHandler = Callable[[TrustedRequestContext, Any], Mapping[str, Any]]
WorkbenchRouteInstaller = Callable[
    [
        FastAPI,
        Callable[[Request], Any],
        Callable[[Request, Any], None],
        "WorkbenchBffPolicy",
    ],
    None,
]


@dataclass(frozen=True, slots=True)
class WorkbenchOperation:
    """One immutable browser route and its exact owner authorization contract."""

    name: str
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
    path: str
    request_model: type[BaseModel] | None
    query_model: type[BaseModel] | None
    grant_builder: GrantBuilder
    handler: TransactionalOwnerHandler[Mapping[str, Any]]
    success_status: int = 200
    post_commit_handler: PostCommitHandler | None = None

    def __post_init__(self) -> None:
        if (
            not self.name
            or not self.path.startswith(f"{PREFIX}/")
            or "//" in self.path
            or self.path.startswith(f"{PREFIX}/authorization/")
            or self.path
            in {f"{PREFIX}/login", f"{PREFIX}/session", f"{PREFIX}/login-style"}
        ):
            raise AuthorityError("WORKBENCH_OPERATION_INVALID")
        if self.method in {"GET", "DELETE"} and self.request_model is not None:
            raise AuthorityError("WORKBENCH_OPERATION_INVALID")
        if self.method in {"POST", "PUT", "PATCH"} and self.request_model is None:
            raise AuthorityError("WORKBENCH_OPERATION_INVALID")
        if self.success_status < 200 or self.success_status >= 300:
            raise AuthorityError("WORKBENCH_OPERATION_INVALID")


@dataclass(frozen=True, slots=True)
class WorkbenchBffPolicy:
    allowed_host: str
    allowed_origin: str
    maximum_body_bytes: int = 128 * 1024
    route_body_limits: tuple[tuple[str, int], ...] = ()

    def __post_init__(self) -> None:
        if (
            not self.allowed_host
            or "/" in self.allowed_host
            or not self.allowed_origin.startswith("https://")
            or self.allowed_origin.rstrip("/") != self.allowed_origin
            or self.maximum_body_bytes < 1024
        ):
            raise AuthorityError("AUTHORITY_CONFIGURATION_INVALID")


def _status_for_authority_error(reason: str) -> int:
    if reason == "AUTHENTICATION_REQUIRED":
        return 401
    if reason == "CSRF_VALIDATION_FAILED":
        return 403
    if reason in {
        "AUTHORITY_STORAGE_UNAVAILABLE",
        "AUTHORITY_RECOVERY_REQUIRED",
        "OWNER_TRANSACTION_UNAVAILABLE",
    }:
        return 503
    if reason in {
        "INVALID_GRANT_TARGET",
        "INVALID_GRANT_DECISION",
        "IDEMPOTENCY_KEY_INVALID",
        "WORKBENCH_OPERATION_INVALID",
    }:
        return 422
    if reason in {
        "AUTHORIZATION_STATE_STALE",
        "GRANT_SELF_APPROVAL_PROHIBITED",
        "IDEMPOTENCY_PAYLOAD_MISMATCH",
    }:
        return 409
    return 404


def _request_id() -> str:
    return f"workbench-request-{secrets.token_hex(12)}"


def _error(reason: str, status: int) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"reasonCode": reason, "requestId": _request_id()},
    )


def create_workbench_bff(
    sessions: BrowserSessionService,
    authorizer: WorkbenchOwnerAuthorization,
    policy: WorkbenchBffPolicy,
    *,
    operations: Sequence[WorkbenchOperation] = (),
    grant_administration: GrantAdministrationService | None = None,
    route_installers: Sequence[WorkbenchRouteInstaller] = (),
    conversation_database_url: str = "",
) -> FastAPI:
    """Build the public route set from an explicit, duplicate-free registry."""

    identities = {(item.method, item.path) for item in operations}
    names = {item.name for item in operations}
    if len(identities) != len(operations) or len(names) != len(operations):
        raise AuthorityError("WORKBENCH_OPERATION_INVALID")

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    directory_read_limiter = CapacityLimiter(1)

    @app.middleware("http")
    @observe_request
    async def browser_boundary(request: Request, call_next):
        request.state.diagnostic_id = _request_id()
        if request.headers.get("host") != policy.allowed_host:
            response = _error("WORKBENCH_HOST_REJECTED", 400)
        elif UNTRUSTED_IDENTITY_HEADERS.intersection(request.headers.keys()):
            response = _error("UNTRUSTED_IDENTITY_HEADER", 400)
        elif request.method in UNSAFE_METHODS and (
            request.headers.get("origin") != policy.allowed_origin
            or request.headers.get("sec-fetch-site", "same-origin") != "same-origin"
        ):
            response = _error("CSRF_VALIDATION_FAILED", 403)
        else:
            content_length = request.headers.get("content-length")
            if content_length is not None:
                try:
                    too_large = int(content_length) > dict(
                        policy.route_body_limits
                    ).get(request.url.path, policy.maximum_body_bytes)
                except ValueError:
                    too_large = True
                if too_large:
                    response = _error("REQUEST_TOO_LARGE", 413)
                else:
                    response = await call_next(request)
            else:
                response = await call_next(request)
        if response.status_code >= 400 and request.url.path in {
            f"{PREFIX}/login",
            f"{PREFIX}/session",
            f"{PREFIX}/session/rotate",
        }:
            import logging

            diagnostic = request.state.diagnostic_id
            response.headers["X-Diagnostic-ID"] = diagnostic
            logging.getLogger(__name__).warning(
                "identity_boundary request_id=%s method=%s path=%s status=%s",
                diagnostic,
                request.method,
                request.url.path,
                response.status_code,
            )
        if request.url.path.startswith(PREFIX):
            import logging

            route = getattr(request.scope.get("route"), "path", "UNREGISTERED")
            logging.getLogger("uvicorn.error").info(
                "workbench_request at=%s request_id=%s method=%s route=%s status=%s",
                datetime.now(UTC).isoformat(),
                request.state.diagnostic_id,
                request.method,
                route,
                response.status_code,
            )
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        is_login_form = (
            request.method == "GET"
            and request.url.path == f"{PREFIX}/login"
            and response.status_code == 200
        ) or (
            request.method == "POST"
            and request.url.path == f"{PREFIX}/session"
            and response.status_code == 401
            and "text/html" in response.headers.get("content-type", "")
        )
        response.headers["Referrer-Policy"] = (
            "same-origin" if is_login_form else "no-referrer"
        )
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'"
        )
        return response

    @app.exception_handler(AuthorityError)
    async def authority_failure(_: Request, exc: AuthorityError):
        return _error(exc.reason_code, _status_for_authority_error(exc.reason_code))

    @app.exception_handler(WorkbenchBoundaryError)
    async def boundary_failure(_: Request, exc: WorkbenchBoundaryError):
        return _error(exc.reason_code, exc.status_code)

    @app.exception_handler(WorkbenchOwnerError)
    async def owner_failure(_: Request, exc: WorkbenchOwnerError):
        return _error(exc.reason_code, exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def request_validation_failure(_: Request, __: RequestValidationError):
        return _error("REQUEST_INVALID", 422)

    @app.exception_handler(StarletteHTTPException)
    async def route_failure(_: Request, exc: StarletteHTTPException):
        if exc.status_code == 404:
            return _error("WORKBENCH_ROUTE_NOT_FOUND", 404)
        if exc.status_code == 405:
            return _error("WORKBENCH_METHOD_NOT_ALLOWED", 405)
        return _error("REQUEST_INVALID", exc.status_code)

    @measured("identity")
    def authenticate(request: Request, *, touch_session: bool = True):
        value = request.cookies.get(SESSION_COOKIE)
        if not value:
            raise AuthorityError("AUTHENTICATION_REQUIRED")
        if touch_session:
            return sessions.authenticate_session(value)
        return sessions.authenticate_session(value, touch=False)

    def require_csrf(request: Request, session) -> None:
        token = request.headers.get("x-csrf-token", "")
        sessions.verify_csrf(token, session)

    @app.get("/healthz")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get(f"{PREFIX}/login-style")
    def login_style():
        from pathlib import Path

        return Response(
            Path(__file__).with_name("workbench_login.css").read_text(),
            media_type="text/css",
        )

    @app.get(f"{PREFIX}/login-illustration")
    def login_illustration():
        from pathlib import Path

        return Response(
            Path(__file__).with_name("workbench_login_reference.png").read_bytes(),
            media_type="image/png",
        )

    @app.get(f"{PREFIX}/login", response_class=HTMLResponse)
    def login_form(request: Request) -> HTMLResponse:
        from .workbench_login import login_document

        return HTMLResponse(
            login_document(
                sessions.issue_login_nonce(),
                request.query_params.get("returnTo", "/workbench"),
                accounts=getattr(sessions, "accounts_enabled", False),
            )
        )

    @app.get(f"{PREFIX}/login-script")
    def login_script():
        return Response(
            'document.getElementById("show-password")?.addEventListener("change",event=>{document.getElementById("password").type=event.target.checked?"text":"password";});'
            'const form=document.querySelector(".login-card689");'
            "let submitting=false;"
            'form?.addEventListener("submit",event=>{'
            "if(submitting){event.preventDefault();return;}"
            'submitting=true;form.setAttribute("aria-busy","true");'
            'const button=form.querySelector("button[type=submit]");'
            "button.dataset.label=button.textContent;button.disabled=true;"
            'button.textContent="正在登录…";});'
            'window.addEventListener("pageshow",()=>{'
            'submitting=false;form?.removeAttribute("aria-busy");'
            'const button=form?.querySelector("button[type=submit]");'
            "if(button){button.disabled=false;"
            "if(button.dataset.label)button.textContent=button.dataset.label;}});",
            media_type="application/javascript",
        )

    @app.post(f"{PREFIX}/session", status_code=303)
    async def create_session(request: Request) -> Response:
        content_type = request.headers.get("content-type", "").split(";", 1)[0]
        if content_type != "application/x-www-form-urlencoded":
            raise WorkbenchBoundaryError("REQUEST_INVALID", 422)
        body = await request.body()
        if len(body) > policy.maximum_body_bytes:
            raise WorkbenchBoundaryError("REQUEST_TOO_LARGE", 413)
        try:
            values = parse_qs(body.decode("utf-8"), strict_parsing=True)
            account_form = "username" in values or "password" in values
            required = (
                {"loginNonce", "username", "password"}
                if account_form
                else {"loginNonce", "bootstrapCredential"}
            )
            if (
                not required <= set(values)
                or not set(values) <= required | {"returnTo"}
                or any(len(item) != 1 for item in values.values())
            ):
                raise ValueError
            login_nonce = values["loginNonce"][0]
        except (UnicodeDecodeError, ValueError, KeyError) as exc:
            raise WorkbenchBoundaryError("REQUEST_INVALID", 422) from exc
        try:
            if account_form:
                if policy.allowed_host.split(":")[0] not in {"127.0.0.1", "localhost"}:
                    raise AuthorityError("AUTHENTICATION_REQUIRED")
                secret = sessions.create_account_session(
                    login_nonce, values["username"][0], values["password"][0]
                )
            else:
                secret = sessions.create_session(
                    login_nonce, values["bootstrapCredential"][0]
                )
        except AuthorityError as exc:
            import logging

            request_id = request.state.diagnostic_id
            logging.getLogger(__name__).warning(
                "login_denied request_id=%s reason=%s method=%s",
                request_id,
                getattr(exc, "diagnostic_reason", exc.reason_code),
                "ACCOUNT" if account_form else "BOOTSTRAP",
            )
            if "text/html" not in request.headers.get("accept", ""):
                raise
            from .workbench_login import login_document

            return HTMLResponse(
                login_document(
                    sessions.issue_login_nonce(),
                    values.get("returnTo", ["/work"])[0],
                    error=True,
                    accounts=getattr(sessions, "accounts_enabled", False),
                    request_id=request_id,
                    reason=getattr(exc, "diagnostic_reason", exc.reason_code),
                    username=values.get("username", [""])[0] if account_form else "",
                ),
                status_code=_status_for_authority_error(exc.reason_code),
            )
        from .workbench_login import safe_return

        response = RedirectResponse(
            safe_return(values.get("returnTo", ["/workbench"])[0]), status_code=303
        )
        response.set_cookie(
            SESSION_COOKIE,
            secret.value,
            max_age=max(0, int((secret.expires_at - sessions.clock()).total_seconds())),
            secure=True,
            httponly=True,
            samesite="strict",
            path="/",
        )
        return response

    @app.get(f"{PREFIX}/session", response_model=WorkbenchSessionResponse)
    def read_session(request: Request) -> WorkbenchSessionResponse:
        session, context = authenticate(request)
        return WorkbenchSessionResponse(
            principal=WorkbenchPrincipal(
                principalId=context.principal_id,
                tenantId=context.scope.tenant_id,
                securityDomain=context.scope.security_domain,
            ),
            session=WorkbenchSessionMetadata(
                expiresAt=session.absolute_expires_at,
                idleExpiresAt=session.idle_expires_at,
            ),
            csrfToken=sessions.issue_csrf(session),
        )

    @app.post(f"{PREFIX}/session/rotate", status_code=204)
    def rotate_session(request: Request) -> Response:
        session, _ = authenticate(request)
        require_csrf(request, session)
        current_value = request.cookies[SESSION_COOKIE]
        secret = sessions.rotate_session(current_value)
        response = Response(status_code=204)
        response.set_cookie(
            SESSION_COOKIE,
            secret.value,
            max_age=max(0, int((secret.expires_at - sessions.clock()).total_seconds())),
            secure=True,
            httponly=True,
            samesite="strict",
            path="/",
        )
        return response

    @app.delete(f"{PREFIX}/session", status_code=204)
    def delete_session(request: Request) -> Response:
        session, context = authenticate(request)
        require_csrf(request, session)
        sessions.logout(request.cookies[SESSION_COOKIE], actor_id=context.principal_id)
        response = Response(status_code=204)
        response.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True)
        return response

    def parse_grant_request(body: bytes) -> WorkbenchGrantRequestCommand:
        try:
            return WorkbenchGrantRequestCommand.model_validate_json(body)
        except ValidationError as exc:
            raise WorkbenchBoundaryError("REQUEST_INVALID", 422) from exc

    def grant_request_status(request) -> WorkbenchGrantRequestStatus:
        return WorkbenchGrantRequestStatus(
            requestId=request.request_id,
            state=request.status.value,
            aggregateVersion=request.aggregate_version,
            submittedAt=request.created_at,
            applicant=WorkbenchPrincipal(
                principalId=request.subject_principal_id,
                tenantId=request.scope.tenant_id,
                securityDomain=request.scope.security_domain,
            ),
            requestedGrants=tuple(
                {
                    "owner": member.owner,
                    "action": member.action,
                    "resource": member.exact_resource,
                }
                for member in request.members
            ),
            purpose=request.purpose,
            requestedActions=tuple(
                dict.fromkeys(member.action for member in request.members)
            ),
        )

    if grant_administration is not None:

        @app.get(
            f"{PREFIX}/authorization/planning-read-targets/{{planning_request_key}}"
        )
        def planning_read_targets(planning_request_key: str, request: Request):
            _, context = authenticate(request)
            reader = getattr(app.state, "planning_read_access_metadata", None)
            if reader is None:
                raise WorkbenchBoundaryError("READ_RECOVERY_UNAVAILABLE", 503)
            from .plan_suggestion_domain import PlanningError
            from .read_access_recovery import read_targets

            try:
                metadata = reader(context, planning_request_key)
            except (AuthorityError, PlanningError, ValueError) as exc:
                raise WorkbenchBoundaryError("READ_TARGET_NOT_FOUND", 404) from exc
            return {"result": read_targets(grant_administration, context, metadata)}

        @app.get(f"{PREFIX}/authorization/grant-request-keys/{{request_key}}")
        def recover_read_request(request_key: str, request: Request):
            _, context = authenticate(request)
            from .read_access_recovery import recover_request

            try:
                return {
                    "result": recover_request(
                        grant_administration, context, request_key
                    )
                }
            except AuthorityError as exc:
                raise WorkbenchBoundaryError(exc.reason_code, 404) from exc

        @app.get(
            f"{PREFIX}/authorization/continuations",
            response_model=WorkbenchContinuationInbox,
        )
        def continuation_inbox(request: Request) -> WorkbenchContinuationInbox:
            _, context = authenticate(request)
            query_items = request.query_params.multi_items()
            if query_items != [("state", "AVAILABLE")]:
                raise WorkbenchBoundaryError("REQUEST_INVALID", 422)
            return WorkbenchContinuationInbox(
                continuations=tuple(
                    WorkbenchAvailableContinuation(
                        continuationId=item.continuation_id,
                        purpose=item.purpose,
                        expiresAt=item.expires_at,
                        requestableActions=item.requestable_actions,
                    )
                    for item in grant_administration.continuation_inbox_details(context)
                )
            )

        @app.post(
            f"{PREFIX}/authorization/grant-requests",
            response_model=WorkbenchGrantRequestStatus,
            status_code=202,
        )
        async def submit_grant_request(
            request: Request,
        ) -> WorkbenchGrantRequestStatus:
            session, context = authenticate(request)
            require_csrf(request, session)
            idempotency_key = request.headers.get("idempotency-key", "")
            if not idempotency_key:
                raise WorkbenchBoundaryError("REQUEST_INVALID", 422)
            command = parse_grant_request(await request.body())
            try:
                submitted = grant_administration.submit_request(
                    context,
                    GrantRequestCommand(
                        purpose=command.purpose,
                        requested_grants=tuple(
                            ExactGrant(item.owner, item.action, item.resource)
                            for item in command.requestedGrants
                        ),
                        idempotency_key=idempotency_key,
                        continuation=(
                            command.continuationIds[0]
                            if command.continuationIds
                            else None
                        ),
                    ),
                )
            except AuthorityError as exc:
                if exc.reason_code in {
                    "INVALID_GRANT_TARGET",
                    "UNKNOWN_AUTHORITY_OPERATION",
                    "DYNAMIC_META_GRANT_PROHIBITED",
                    "GRANT_REQUEST_INVALID",
                    "IDEMPOTENCY_KEY_INVALID",
                }:
                    raise WorkbenchBoundaryError("EXACT_GRANT_INVALID", 422) from exc
                raise
            return grant_request_status(submitted)

        @app.get(
            f"{PREFIX}/authorization/grant-requests/{{request_id}}",
            response_model=WorkbenchGrantRequestStatus,
        )
        def inspect_grant_request(
            request_id: str, request: Request
        ) -> WorkbenchGrantRequestStatus:
            _, context = authenticate(request)
            try:
                inspected = grant_administration.inspect_request(context, request_id)
            except AuthorityError as exc:
                if exc.reason_code in {"GRANT_REQUEST_NOT_FOUND", "GRANT_NOT_FOUND"}:
                    raise WorkbenchBoundaryError(
                        "AUTHORIZATION_REQUEST_NOT_FOUND", 404
                    ) from exc
                raise
            return grant_request_status(inspected)

        @app.post(
            f"{PREFIX}/authorization/grant-requests/{{request_id}}/decisions",
            response_model=WorkbenchGrantDecisionResult,
            response_model_exclude_none=True,
            status_code=201,
        )
        async def decide_grant_request(
            request_id: str, request: Request, response: Response
        ) -> WorkbenchGrantDecisionResult:
            session, context = authenticate(request)
            require_csrf(request, session)
            idempotency_key = request.headers.get("idempotency-key", "")
            if not idempotency_key:
                raise WorkbenchBoundaryError("INVALID_GRANT_DECISION", 422)
            raw_body = await request.body()
            if len(raw_body) > policy.maximum_body_bytes:
                raise WorkbenchBoundaryError("REQUEST_TOO_LARGE", 413)
            try:
                body = WorkbenchGrantDecisionCommand.model_validate_json(raw_body)
            except ValidationError as exc:
                raise WorkbenchBoundaryError("INVALID_GRANT_DECISION", 422) from exc
            try:
                decided = grant_administration.decide_request(
                    context,
                    GrantDecisionCommand(
                        request_id=request_id,
                        expected_version=body.expectedVersion,
                        approve=body.decision == "APPROVE",
                        reason_category=body.reasonCategory,
                        basis_type=body.basisType,
                        basis_reference=body.basisReference,
                        not_before=body.notBefore,
                        expires_at=body.expiresAt,
                        idempotency_key=idempotency_key,
                    ),
                )
            except AuthorityError as exc:
                if exc.reason_code == "GRANT_REQUEST_NOT_FOUND":
                    raise WorkbenchBoundaryError(
                        "AUTHORIZATION_REQUEST_NOT_FOUND", 404
                    ) from exc
                raise
            if decided.request_aggregate_version is None:
                raise AuthorityError("AUTHORITY_STORAGE_UNAVAILABLE")
            response.status_code = 200 if decided.replayed else 201
            return WorkbenchGrantDecisionResult(
                requestId=decided.request_id,
                decisionId=decided.decision_id,
                state="APPROVED" if decided.approved else "REJECTED",
                aggregateVersion=decided.request_aggregate_version,
                decidedAt=decided.created_at,
                notBefore=decided.not_before,
                expiresAt=decided.expires_at,
            )

    def operation_endpoint(operation: WorkbenchOperation):
        async def endpoint(request: Request):
            session, context = authenticate(request)
            if request.method in UNSAFE_METHODS:
                require_csrf(request, session)
            payload: Mapping[str, Any] = {}
            if operation.request_model is not None:
                body = await request.body()
                body_limit = dict(policy.route_body_limits).get(
                    request.url.path, policy.maximum_body_bytes
                )
                if len(body) > body_limit:
                    raise WorkbenchBoundaryError("REQUEST_TOO_LARGE", 413)
                try:
                    model = operation.request_model.model_validate_json(body)
                except ValidationError as exc:
                    raise WorkbenchBoundaryError("REQUEST_INVALID", 422) from exc
                payload = model.model_dump(mode="json", exclude_none=True)
            try:
                query_items = request.query_params.multi_items()
                if len(query_items) != len({key for key, _ in query_items}):
                    raise WorkbenchBoundaryError("REQUEST_INVALID", 422)
                query = (
                    {}
                    if operation.query_model is None
                    else operation.query_model.model_validate(
                        dict(query_items)
                    ).model_dump(mode="json", exclude_none=True)
                )
            except ValidationError as exc:
                raise WorkbenchBoundaryError("REQUEST_INVALID", 422) from exc
            if operation.query_model is None and request.query_params:
                raise WorkbenchBoundaryError("REQUEST_INVALID", 422)
            grants = tuple(
                operation.grant_builder(context, request.path_params, payload, query)
            )

            def invoke_owner():
                work_authorization = getattr(
                    authorizer, "conversation_work_authorization", None
                )
                if work_authorization is not None:
                    work_authorization.before(
                        context, operation.name, payload, request.path_params, grants
                    )
                result = authorizer.execute(
                    context,
                    grants,
                    operation=operation.name,
                    payload=payload,
                    path=request.path_params,
                    query=query,
                    handler=operation.handler,
                )
                if operation.post_commit_handler is not None:
                    result = operation.post_commit_handler(context, result)
                if work_authorization is not None:
                    work_authorization.after(context, operation.name, payload, result)
                return result

            if operation.name == "READ_NATIVE_PROGRESS":
                from .model_stream_api import snapshot_response, wants_stream

                if wants_stream(request):

                    def read_snapshot():
                        _, fresh = authenticate(request)
                        return {
                            "result": dict(
                                authorizer.execute(
                                    fresh,
                                    grants,
                                    operation=operation.name,
                                    payload=payload,
                                    path=request.path_params,
                                    query=query,
                                    handler=operation.handler,
                                )
                            )
                        }

                    # Reject unauthorized reads before sending SSE headers.
                    read_snapshot()
                    return snapshot_response(read_snapshot)

            if operation.name == "CREATE_PROBLEM":
                from .conversation_actions import original_action

                result = original_action(
                    request, context, "CREATE_PROBLEM", payload, invoke_owner
                )
            elif operation.name == "LIST_CURRENT_WORK" and request.method == "GET":

                def read_directory():
                    # Recheck after queuing; the owner still obtains its own
                    # connection and pins current grants through transaction end.
                    _, fresh_context = authenticate(request)
                    if fresh_context != context:
                        raise AuthorityError("AUTHENTICATION_REQUIRED")
                    return invoke_owner()

                result = await to_thread.run_sync(
                    read_directory,
                    abandon_on_cancel=False,
                    limiter=directory_read_limiter,
                )
            else:
                result = invoke_owner()
            return JSONResponse(
                status_code=operation.success_status,
                content=WorkbenchOperationResponse(result=dict(result)).model_dump(
                    mode="json"
                ),
            )

        endpoint.__name__ = f"workbench_{operation.name.lower()}"
        return endpoint

    for operation in operations:
        app.add_api_route(
            operation.path,
            operation_endpoint(operation),
            methods=[operation.method],
            name=operation.name,
        )

    from agent_console.private_conversation_api import install_private_conversations

    install_private_conversations(
        app,
        authenticate,
        require_csrf,
        authorizer,
        operations,
        conversation_database_url,
    )

    for install in route_installers:
        install(app, authenticate, require_csrf, policy)

    draft_path = f"{PREFIX}/draft-assistance/invocations"
    if not any(
        getattr(route, "path", None) == draft_path
        and "POST" in (getattr(route, "methods", None) or ())
        for route in app.routes
    ):

        @app.post(draft_path)
        def unavailable_draft_assistance(request: Request):
            # A disabled composition must not fall through to the SPA's 405.
            # Authenticate first; do not create a context, request or provider job.
            session, _ = authenticate(request)
            require_csrf(request, session)
            return _error("DRAFT_ASSISTANCE_NOT_CONFIGURED", 503)

    return app
