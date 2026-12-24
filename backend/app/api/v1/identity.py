from hmac import compare_digest
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.security import APIKeyCookie

from app.api.v1.bounded import SmallJsonRoute
from app.core.errors import ApiError
from app.schemas.api_models import ErrorResponse
from app.schemas.common import AuthenticatedUser
from app.schemas.identity import CredentialsRequest, SessionInfo, SessionView
from app.services.identity import IssuedSession, digest

SESSION = "zhiyi_session"
CSRF = "zhiyi_csrf"
cookie_auth = APIKeyCookie(name=SESSION, auto_error=False)
ERRORS = {code: {"model": ErrorResponse} for code in (400, 401, 403, 413, 415, 422, 429, 503)}


def conflict(code: str, message: str) -> dict:
    example = {
        "code": code,
        "message": message,
        "request_id": "7a5e8c50-07f0-4eb3-91cb-1402fbb80e51",
    }
    return {409: {"model": ErrorResponse, "content": {"application/json": {"example": example}}}}


router = APIRouter(
    route_class=SmallJsonRoute, prefix="/api/v1/auth", tags=["auth"], responses=ERRORS
)


def require_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if origin is None:
        try:
            referer = urlsplit(request.headers.get("referer", ""))
            origin = f"{referer.scheme}://{referer.netloc}"
        except ValueError:
            origin = ""
    if not origin or origin not in request.app.state.settings.auth_origins:
        raise ApiError("FORBIDDEN", "请求来源未获允许。", 403)


def get_authenticated_user(request: Request) -> AuthenticatedUser:
    token = request.cookies.get(SESSION)
    row = request.app.state.identity.get_session(token) if token else None
    if not row:
        raise ApiError("UNAUTHENTICATED", "请先登录。", 401)
    request.state.session = row
    return AuthenticatedUser(user_id=row.user_id, session_id=row.session_id, csrf_verified=False)


def require_csrf(request: Request, user: AuthenticatedUser) -> None:
    require_origin(request)
    csrf = request.headers.get("x-csrf-token", "")
    row = request.state.session
    if row.session_id != user.session_id or not compare_digest(row.csrf_token_hash, digest(csrf)):
        raise ApiError("CSRF_INVALID", "请刷新会话后重试。", 403)


def authenticated(request: Request, cookie: Annotated[str | None, Depends(cookie_auth)]):
    return get_authenticated_user(request)


Reader = Annotated[AuthenticatedUser, Depends(authenticated)]


def verified(request: Request, user: Reader, x_csrf_token: Annotated[str | None, Header()] = None):
    require_csrf(request, user)
    return user.model_copy(update={"csrf_verified": True})


Writer = Annotated[AuthenticatedUser, Depends(verified)]


def set_cookies(request: Request, response: Response, session: IssuedSession):
    settings = request.app.state.settings
    for name, value in ((SESSION, session.token), (CSRF, session.csrf)):
        response.set_cookie(
            name,
            value,
            httponly=True,
            secure=settings.app_env == "production",
            samesite="lax",
            path="/",
            max_age=settings.session_days * 86400,
        )
    response.headers["Cache-Control"] = "no-store"
    return session.info


def check_login(request: Request, body: CredentialsRequest):
    require_origin(request)
    ip = request.client.host if request.client else "unknown"
    request.app.state.login_limits.check(ip, body.email)


@router.post(
    "/register",
    status_code=201,
    responses=conflict("REGISTRATION_CONFLICT", "无法注册，请检查信息或尝试登录。"),
)
def register(request: Request, response: Response, body: CredentialsRequest) -> SessionInfo:
    check_login(request, body)
    issued = request.app.state.identity.register(body, request.cookies.get(SESSION))
    return set_cookies(request, response, issued)


@router.post("/login")
def login(request: Request, response: Response, body: CredentialsRequest) -> SessionInfo:
    check_login(request, body)
    issued = request.app.state.identity.login(body, request.cookies.get(SESSION))
    return set_cookies(request, response, issued)


@router.get("/session")
def session(request: Request, response: Response, user: Reader) -> SessionView:
    row = request.state.session
    csrf = request.cookies.get(CSRF, "")
    if not compare_digest(row.csrf_token_hash, digest(csrf)):
        raise ApiError("CSRF_INVALID", "请重新登录。", 403)
    response.headers["Cache-Control"] = "no-store"
    return SessionView(
        user_id=user.user_id, email=row.email, expires_at=row.expires_at, csrf_token=csrf
    )


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response, user: Writer) -> None:
    request.app.state.identity.logout(request.cookies[SESSION])
    for name in (SESSION, CSRF):
        response.delete_cookie(
            name, path="/", httponly=True, secure=request.app.state.settings.app_env == "production"
        )
