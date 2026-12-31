"""의료진 계정과 인증 API(API-CLN-01, API-CLN-PW). 경로는 docs/clinician/api-map.md

요청 본문은 직접 읽는다. 형식 오류 응답에 입력값(비밀번호)이 다시 실리지 않게 한다.
"""

import hmac
import re
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions import AppException
from app.models.database import get_db
from app.routers.mediup_ui import require_mediup
from app.services.clinician import auth
from app.services.clinician import settings as clinician_settings
from app.services.console import sessions as console_sessions
from app.services.mediup import browser_sessions

router = APIRouter(
    prefix="/api/v1/clinician/auth",
    tags=["의료진 인증"],
    dependencies=[Depends(require_mediup)],
)
DB = Annotated[AsyncSession, Depends(get_db)]
NO_STORE = {"Cache-Control": "no-store"}
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
SCREEN = re.compile(r"[a-z][a-z0-9-]{0,39}")


def reply(body: dict[str, object], status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers=NO_STORE)


def secure(request: Request) -> None:
    browser_sessions.browser_request(request)
    if request.url.scheme != "https" and request.url.hostname not in LOCAL_HOSTS:
        raise AppException(
            "CLINICAL_SESSION_TLS", "보안 연결에서 로그인해 주세요.", 403
        )


async def body_of(request: Request) -> dict[str, Any]:
    try:
        value = await request.json()
    except ValueError:
        raise auth.form_error() from None
    if not isinstance(value, dict):
        raise auth.form_error()
    return value


def text(value: dict[str, Any], name: str, limit: int = 128) -> str:
    item = value.get(name)
    if not isinstance(item, str) or not item or len(item) > limit:
        raise auth.form_error()
    return item


def set_clinical(response: JSONResponse, token: str) -> None:
    response.set_cookie(
        browser_sessions.COOKIE,
        token,
        path="/",
        secure=True,
        httponly=True,
        samesite="strict",
    )


def set_console(response: JSONResponse, token: str) -> None:
    response.set_cookie(
        console_sessions.COOKIE,
        token,
        path="/",
        secure=True,
        httponly=True,
        samesite="strict",
    )


def issued(result: auth.Issued) -> JSONResponse:
    response = reply(
        {
            "next": result.next,
            "passwordChangeRequired": result.password_change_required,
            "sessionInstance": result.instance,
            "userKey": result.key,
        }
    )
    if result.clinical:
        set_clinical(response, result.clinical[0])
    if result.console:
        set_console(response, result.console)
    return response


def same_instance(request: Request, found: auth.Found) -> None:
    """쓰는 요청은 이 탭이 받은 세션 표지와 같아야 한다(다른 사용자 탭의 요청 거부)"""
    if found.kind != "clinical":
        return
    label = request.headers.get(browser_sessions.INSTANCE_HEADER, "")
    if not label.isascii() or not hmac.compare_digest(label, found.token_hash[:32]):
        raise browser_sessions.invalid()


async def session(db: AsyncSession, request: Request) -> auth.Found:
    found = await auth.current(db, request)
    if found is None:
        await auth.expire(db, request)
        raise browser_sessions.invalid()
    return found


async def chat_shown(db: AsyncSession) -> bool:
    """02.01 ① '기록에 질문하기' 줄: 설치 값과 병원 설정(03.03)이 모두 켜졌을 때만"""
    try:
        hospital = await clinician_settings.load(db, auth.tenant())
    except Exception:  # noqa: BLE001 — 설정을 읽지 못하면 숨기는 쪽
        return False
    return hospital.record_chat


@router.get("/state")
async def state(request: Request, db: DB) -> JSONResponse:
    """로그인 · 02.03 · 02.01a 화면이 처음에 묻는다. 세션이 없어도 답한다.

    account 는 이 브라우저의 계정(없으면 null). next 는 그 계정이 가야 할 곳:
    비밀번호 변경 대기면 02.01a 화면 A, 아니면 역할별 첫 화면.
    """
    browser_sessions.browser_request(request)
    from_console = request.query_params.get("from") == "console"
    found = await auth.current(db, request, from_console=from_console)
    account: dict[str, object] | None = None
    if found is not None:
        row = found.row
        console = found.kind == "console"
        home = auth.console_home(row) if console else auth.first_screen(row)
        pending = auth.pending(row)
        account = {
            "kind": found.kind,
            "pending": pending,
            "loginHint": row.login,
            "home": home,
            "next": auth.PASSWORD_FIRST
            + (console_sessions.FROM_CONSOLE if console else "")
            if pending
            else home,
        }
    return reply({"chat": await chat_shown(db), "account": account})


@router.post("/login")
async def login(request: Request, db: DB) -> JSONResponse:
    """02.01 ⑤ [로그인]. fromConsole 이면 겸임 계정은 운영콘솔 진입 확인(00.02)으로

    돌아올 주소는 받지 않는다. 참 · 거짓만 받고 주소는 서버가 정한다.
    """
    secure(request)
    value = await body_of(request)
    result = await auth.login(
        db,
        request,
        text(value, "loginId", 64),
        text(value, "password"),
        from_console=value.get("fromConsole") is True,
    )
    return issued(result)


@router.get("/me")
async def me(request: Request, db: DB) -> JSONResponse:
    """01.01 내 정보. 조회는 세션을 늘리지 않는다"""
    browser_sessions.browser_request(request)
    found = await session(db, request)
    return reply(await auth.me(db, found))


@router.post("/session/extend")
async def extend(request: Request, db: DB) -> JSONResponse:
    """02.03a ⑤ [로그인 유지]"""
    browser_sessions.browser_request(request)
    found = await session(db, request)
    same_instance(request, found)
    if found.kind != "clinical" or auth.pending(found.row):
        raise auth.change_required()
    deadline = await browser_sessions.extend(db, found.token_hash)
    auth.record(db, found.row, "EVT-CLN-02.03a", action="EXTENDED")
    await db.commit()
    return reply(
        {
            "sessionExpiresAt": deadline.isoformat(),
            "serverNow": auth.now().isoformat(),
        }
    )


@router.post("/session/warning")
async def warning(request: Request, db: DB) -> JSONResponse:
    """02.03a 경고 표시(EVT-CLN-02.03a). 세션은 늘리지 않는다"""
    browser_sessions.browser_request(request)
    found = await session(db, request)
    same_instance(request, found)
    auth.record(db, found.row, "EVT-CLN-02.03a", action="SHOWN")
    await db.commit()
    return reply({"recorded": True})


@router.post("/session/expired")
async def expired(request: Request, db: DB) -> JSONResponse:
    """02.03: 화면이 만료를 알게 되면 부른다. 서버 기준으로 끝난 세션만 지운다"""
    browser_sessions.browser_request(request)
    ended = await auth.expire(db, request)
    response = reply({"expired": ended, "next": auth.EXPIRED})
    if ended:
        response.delete_cookie(
            browser_sessions.COOKIE,
            path="/",
            secure=True,
            httponly=True,
            samesite="strict",
        )
    return response


@router.delete("/session")
async def logout(request: Request, db: DB, path: str = "HEADER") -> JSONResponse:
    """01.01 ⑤ · 01.03-L · 02.03a ⑥ ⑦ · 02.01a ⑥ 로그아웃"""
    browser_sessions.browser_request(request)
    if path not in auth.LOGOUT_PATHS:
        raise auth.form_error()
    if path == "WARNING":
        found = await auth.current(db, request)
        if found is not None:
            auth.record(db, found.row, "EVT-CLN-02.03a", action="LOGOUT")
    await auth.logout(db, request, path)
    response = reply({"next": auth.LOGIN})
    response.delete_cookie(
        browser_sessions.COOKIE, path="/", secure=True, httponly=True, samesite="strict"
    )
    return response


@router.post("/password")
async def password(request: Request, db: DB) -> JSONResponse:
    """02.01a ⑤ [비밀번호 변경](API-CLN-PW). 운영콘솔에서 오면 ?from=console"""
    secure(request)
    from_console = request.query_params.get("from") == "console"
    found = await auth.current(db, request, from_console=from_console)
    if found is None:
        raise browser_sessions.invalid()
    same_instance(request, found)
    value = await body_of(request)
    text(value, "requestId", 64)
    result = await auth.change_password(
        db,
        request,
        found,
        text(value, "currentPassword"),
        text(value, "newPassword"),
    )
    return issued(result)


@router.post("/switch")
async def switch(request: Request, db: DB) -> JSONResponse:
    """02.04 ⑥ [운영콘솔 열기]. 목적지 권한은 운영콘솔(ADM 00.02)이 다시 검사한다"""
    browser_sessions.browser_request(request)
    found = await session(db, request)
    same_instance(request, found)
    view = await auth.me(db, found)
    if not view["canSwitch"]:
        raise AppException(
            "SWITCH_DISABLED",
            "운영콘솔을 열 수 없습니다. 관리 권한이나 병원 설정이 변경되었습니다.",
            403,
        )
    value = await body_of(request)
    source = value.get("from")
    auth.record(
        db,
        found.row,
        "EVT-CLN-02.04-SWITCH",
        # 출발 화면 이름(data-screen)만 남긴다. 주소 · 접수 건 정보는 남기지 않는다
        source=source if isinstance(source, str) and SCREEN.fullmatch(source) else "",
        target=auth.CONSOLE_ENTER,
    )
    await db.commit()
    return reply({"url": auth.CONSOLE_ENTER})
