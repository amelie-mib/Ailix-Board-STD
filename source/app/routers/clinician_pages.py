"""의료진 서비스 v2.1.0 계정과 인증 화면(묶음 2)

02.01 로그인(+ 02.02 실패 상태), 02.03 세션 만료, 02.01a 비밀번호 변경 화면 A · B,
02.05 직접 링크 접근 불가. 02.01a 주소는 운영콘솔이 보내는 주소
(app/services/console/sessions.py PASSWORD_FIRST · PASSWORD_CHANGE)를 그대로 쓴다.

`/mediup/` 화면은 DB 를 열지 않는 빈 껍데기다(tests/mediup/test_gate_coverage.py).
이미 로그인했는지, 비밀번호 변경 대기인지는 화면이 `GET /api/v1/clinician/auth/state`
로 묻고 옮긴다.
"""

import re

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.branding import get_brand
from app.config import settings
from app.dependencies.locale import request_locale
from app.exceptions import AppException
from app.i18n import page_context
from app.routers import mediup_ui
from app.routers.clinician_ui import render
from app.routers.mediup_ui import require_mediup
from app.routers.ui import asset_version, templates
from app.services.clinician import auth
from app.services.mediup import local_credentials

router = APIRouter(
    prefix="/mediup", include_in_schema=False, dependencies=[Depends(require_mediup)]
)
NO_STORE = {"Cache-Control": "no-store"}
# API-PUB-NOTICE-01(로그인 화면 공지). 운영콘솔 세션이 만든다. 없으면 공지 없이 연다
LOGIN_NOTICE_API = "/api/v1/public/notices/login"
REF = re.compile(r"ERR-[A-Z0-9]{8}")


def enabled() -> None:
    """개인 계정 로그인을 쓰는 설치에서만 연다"""
    org = settings.mediup_console_tenant
    if not settings.mediup_personal_access or not org:
        raise AppException("FEATURE_DISABLED", "Not Found", 404)
    if local_credentials.policy(org) is None:
        raise AppException("FEATURE_DISABLED", "Not Found", 404)


def password_rule() -> dict[str, int]:
    return {
        "minLen2Types": local_credentials.MIN_LEN_TWO_KINDS,
        "minLen3Types": local_credentials.MIN_LEN_THREE_KINDS,
        "sequence": local_credentials.SEQUENCE,
    }


def page(
    request: Request,
    locale: str,
    *,
    screen: str,
    title_key: str,
    heading_key: str,
    text_key: str,
    extra_key: str | None = None,
) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="clinician_auth.html",
        context={
            "screen": screen,
            "title_key": title_key,
            "heading_key": heading_key,
            "text_key": text_key,
            "extra_key": extra_key,
            "hospital_name": settings.mediup_hospital_name,
            "auth": {
                "login": auth.LOGIN,
                "expired": auth.EXPIRED,
                "passwordFirst": auth.PASSWORD_FIRST,
                "noticeApi": LOGIN_NOTICE_API,
                "fromConsole": request.query_params.get("from") == "console",
                # 02.01a ⑧ 규칙 안내는 서버 검사와 같은 원본을 읽는다(Q-C20)
                "passwordRule": password_rule(),
            },
            "password_rule": password_rule(),
            "asset_version": asset_version(),
            "brand": get_brand(settings.brand),
            **page_context(locale),
        },
        headers=NO_STORE,
    )


@router.get("/login", dependencies=[Depends(enabled)])
async def login_page(
    request: Request, locale: str = Depends(request_locale)
) -> HTMLResponse:
    """02.01 로그인. 실패 상태(02.02)는 같은 화면에서 바뀐다"""
    return page(
        request,
        locale,
        screen="login",
        title_key="clinician.auth.login_title",
        heading_key="clinician.auth.login_title",
        text_key="clinician.auth.login_text",
    )


@router.get("/session-expired", dependencies=[Depends(enabled)])
async def expired_page(
    request: Request, locale: str = Depends(request_locale)
) -> HTMLResponse:
    """02.03 자동 로그아웃. 본문은 그리지 않는다"""
    return page(
        request,
        locale,
        screen="expired",
        title_key="clinician.auth.session_title",
        heading_key="clinician.auth.session_title",
        text_key="clinician.auth.session_text",
        extra_key="clinician.auth.session_draft",
    )


@router.get("/password/first", dependencies=[Depends(enabled)])
async def password_first_page(
    request: Request, locale: str = Depends(request_locale)
) -> HTMLResponse:
    """02.01a 화면 A. 임시 비밀번호 계정만 쓴다(운영콘솔에서 오면 ?from=console)"""
    return page(
        request,
        locale,
        screen="password-first",
        title_key="clinician.auth.password_title",
        heading_key="clinician.auth.password_title",
        text_key="clinician.auth.password_first_text",
    )


@router.get("/password", dependencies=[Depends(enabled)])
async def password_page(
    request: Request, locale: str = Depends(request_locale)
) -> HTMLResponse:
    """02.01a 화면 B(본인 변경). 01.01 ④, 운영콘솔 00.03 ③-1 에서 온다"""
    return page(
        request,
        locale,
        screen="password-self",
        title_key="clinician.auth.password_title",
        heading_key="clinician.auth.password_title",
        text_key="clinician.auth.password_self_text",
    )


@router.get("/unavailable", dependencies=[Depends(enabled)])
async def unavailable_page(
    request: Request, locale: str = Depends(request_locale)
) -> HTMLResponse:
    """02.05 화면 A. 원인과 상관없이 같은 화면이다. 접수 건 정보는 받지 않는다.
    헤더의 이름 · 소속은 화면이 /me 로 채운다(세션이 없으면 02.03)"""
    ref = request.query_params.get("ref", "")
    response = render(
        request,
        locale,
        screen="unavailable",
        title_key="clinician.unavailable.title",
        hospital=None,
        crumbs=[
            {"key": "clinician.header.cases", "href": auth.CASES},
            {"key": "clinician.unavailable.crumb", "href": None},
        ],
        user={"name": "", "dept": ""},
        area="cases",
        data={"ref": ref if REF.fullmatch(ref) else None},
    )
    response.headers["Cache-Control"] = "no-store"
    return response


# ---------------------------------------------------------------- 묶음 3 접수 화면

# v2.1.0 이 켜진 설치(개인 계정 로그인)에서는 같은 주소를 v2.1.0 화면이 맡는다.
# 켜지지 않은 설치(공용 키 v2.0)는 옛 화면을 그대로 낸다.
# mediup_ui 보다 먼저 등록한다(app/main.py)
cases_router = APIRouter(
    prefix="/mediup", include_in_schema=False, dependencies=[Depends(require_mediup)]
)
CASE_REF = re.compile(r"[A-Za-z0-9_-]{1,64}")


def v21() -> bool:
    try:
        enabled()
    except AppException:
        return False
    return True


def case_screen(
    request: Request,
    locale: str,
    *,
    screen: str,
    title_key: str,
    crumb_key: str | None,
    case_ref: str | None = None,
    data: dict[str, object] | None = None,
) -> HTMLResponse:
    """접수 화면 껍데기. 접수 건 값은 싣지 않고 화면이 API 로 부른다(DB 를 열지 않음)"""
    crumbs: list[dict[str, str | None]] = [
        {"key": "clinician.header.cases", "href": auth.CASES if crumb_key else None}
    ]
    if crumb_key:
        crumbs.append({"key": crumb_key, "href": None})
    ref = case_ref if case_ref and CASE_REF.fullmatch(case_ref) else None
    response = render(
        request,
        locale,
        screen=screen,
        title_key=title_key,
        hospital=None,
        crumbs=crumbs,
        user={"name": "", "dept": ""},
        area="cases",
        data={"caseRef": ref, **(data or {})},
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@cases_router.get("/cases", response_class=HTMLResponse)
async def cases_page(
    request: Request, locale: str = Depends(request_locale)
) -> HTMLResponse:
    """03.01 담당 환자 문서"""
    if not v21():
        return await mediup_ui.case_list(request, locale)
    return case_screen(
        request,
        locale,
        screen="cases",
        title_key="clinician.cases.title",
        crumb_key=None,
    )


@cases_router.get("/cases/{case_ref}/deleted", response_class=HTMLResponse)
async def deleted_page(
    request: Request, case_ref: str, locale: str = Depends(request_locale)
) -> HTMLResponse:
    """02.05 화면 B · B-1 · C 삭제 요청된 환자 문서"""
    if not v21():
        raise AppException("FEATURE_DISABLED", "Not Found", 404)
    return case_screen(
        request,
        locale,
        screen="deleted",
        title_key="clinician.deleted.title",
        crumb_key="clinician.deleted.crumb",
        case_ref=case_ref,
    )


@cases_router.get("/cases/new", response_class=HTMLResponse)
async def intake_page(
    request: Request, locale: str = Depends(request_locale)
) -> HTMLResponse:
    """03.02 문서 접수 · 03.02a 접수 진행(같은 주소)"""
    if not v21():
        return await mediup_ui.upload(request, locale)
    return case_screen(
        request,
        locale,
        screen="intake",
        title_key="clinician.intake.title",
        crumb_key="clinician.intake.title",
    )


@cases_router.get("/intake", response_class=HTMLResponse)
async def receipts_page(
    request: Request, locale: str = Depends(request_locale)
) -> HTMLResponse:
    """03.02b 문서 접수 현황(문서접수 계정의 첫 화면)"""
    if not v21():
        raise AppException("FEATURE_DISABLED", "Not Found", 404)
    return case_screen(
        request,
        locale,
        screen="receipts",
        title_key="clinician.receipts.title",
        crumb_key=None,
    )


def _v21_only() -> None:
    if not v21():
        raise AppException("FEATURE_DISABLED", "Not Found", 404)


@cases_router.get("/cases/{case_ref}/identity", response_class=HTMLResponse)
async def identity_page(
    request: Request, case_ref: str, locale: str = Depends(request_locale)
) -> HTMLResponse:
    """03.03 추출된 환자 정보 확인(결과 화면 앞 게이트)"""
    if not v21():
        return await mediup_ui.identity(request, case_ref, locale)
    return case_screen(
        request,
        locale,
        screen="patient",
        title_key="clinician.patient.title",
        crumb_key="clinician.patient.title",
        case_ref=case_ref,
        data={"mode": "identity"},
    )


@cases_router.get("/cases/{case_ref}/reason", response_class=HTMLResponse)
async def reason_page(
    request: Request, case_ref: str, locale: str = Depends(request_locale)
) -> HTMLResponse:
    """03.04 식별 불가 · 환자 혼입 차단"""
    _v21_only()
    return case_screen(
        request,
        locale,
        screen="patient",
        title_key="clinician.reason.title",
        crumb_key="clinician.patient.title",
        case_ref=case_ref,
        data={"mode": "reason"},
    )


@cases_router.get("/cases/{case_ref}/delete", response_class=HTMLResponse)
async def remove_page(
    request: Request,
    case_ref: str,
    mode: str = "",
    locale: str = Depends(request_locale),
) -> HTMLResponse:
    """03.05 접수 건 삭제 요청 · 재접수(mode=reintake)"""
    if not v21():
        return await mediup_ui.deletion(request, case_ref, locale)
    reintake = mode == "reintake"
    return case_screen(
        request,
        locale,
        screen="remove",
        title_key="clinician.remove.crumb_reintake"
        if reintake
        else "clinician.remove.crumb_delete",
        crumb_key="clinician.remove.crumb_reintake"
        if reintake
        else "clinician.remove.crumb_delete",
        case_ref=case_ref,
    )


@cases_router.get("/cases/{case_ref}/summary", response_class=HTMLResponse)
async def summary_page(
    request: Request, case_ref: str, locale: str = Depends(request_locale)
) -> HTMLResponse:
    """04.01 AI 요약 · 04.01a 목차 · 04.01b 최신성 · 04.02 처리 중 · 04.03 결과 없음

    04.02 · 04.03 은 04.01 안의 상태라 주소가 같다.
    04.02a 처리 내역은 이 화면 위의 패널이다.
    """
    if not v21():
        return await mediup_ui.summary(request, case_ref, locale)
    return case_screen(
        request,
        locale,
        screen="summary",
        title_key="clinician.summary.title",
        crumb_key="clinician.summary.title",
        case_ref=case_ref,
    )


@cases_router.get("/cases/{case_ref}/progress", response_class=HTMLResponse)
async def progress_page(
    request: Request, case_ref: str, locale: str = Depends(request_locale)
) -> HTMLResponse:
    """03.01 '진행 상황 보기' 입구. 04.02 는 04.01 안의 상태라 같은 화면을 낸다"""
    if not v21():
        return await mediup_ui.progress(request, case_ref, locale)
    return case_screen(
        request,
        locale,
        screen="summary",
        title_key="clinician.summary.title",
        crumb_key="clinician.summary.title",
        case_ref=case_ref,
    )


@cases_router.get("/cases/{case_ref}/failures", response_class=HTMLResponse)
async def failures_page(
    request: Request, case_ref: str, locale: str = Depends(request_locale)
) -> HTMLResponse:
    """04.11 문서 처리 실패 · 복구"""
    if not v21():
        return await mediup_ui.failures(request, case_ref, locale)
    return case_screen(
        request,
        locale,
        screen="failures",
        title_key="clinician.failures.title",
        crumb_key="clinician.failures.title",
        case_ref=case_ref,
    )


@cases_router.get("/cases/{case_ref}/documents", response_class=HTMLResponse)
async def documents_page(
    request: Request, case_ref: str, locale: str = Depends(request_locale)
) -> HTMLResponse:
    """04.07 문서 목록. 04.01 위 오른쪽 칸(고유 주소). 요약이 없으면 가운데 전체"""
    if not v21():
        return await mediup_ui.summary(request, case_ref, locale)
    return case_screen(
        request,
        locale,
        screen="summary",
        title_key="clinician.documents.title",
        crumb_key="clinician.documents.title",
        case_ref=case_ref,
        data={"view": "documents"},
    )


@cases_router.get("/cases/{case_ref}/documents/{doc_ref}", response_class=HTMLResponse)
async def document_page(
    request: Request,
    case_ref: str,
    doc_ref: str,
    locale: str = Depends(request_locale),
) -> HTMLResponse:
    """04.08 원문 · 전체 추출 결과(04.09 · 04.10 은 이 화면 안의 상태)"""
    if not v21():
        return await mediup_ui.document(request, case_ref, doc_ref, locale)
    return case_screen(
        request,
        locale,
        screen="document",
        title_key="clinician.documents.title",
        crumb_key="clinician.documents.title",
        case_ref=case_ref,
        data={"docRef": doc_ref if CASE_REF.fullmatch(doc_ref) else None},
    )


@cases_router.get("/cases/{case_ref}/review", response_class=HTMLResponse)
async def review_page(
    request: Request, case_ref: str, locale: str = Depends(request_locale)
) -> HTMLResponse:
    """06.03 검토 초안. 06.03a · 06.04 · 06.04a · 06.05 · 06.06 은 이 화면 안"""
    if not v21():
        return await mediup_ui.review_edit(request, case_ref, locale)
    return case_screen(
        request,
        locale,
        screen="review",
        title_key="clinician.review.title",
        crumb_key="clinician.review.title",
        case_ref=case_ref,
    )


@cases_router.get("/cases/{case_ref}/approvals", response_class=HTMLResponse)
async def approval_page(
    request: Request, case_ref: str, locale: str = Depends(request_locale)
) -> HTMLResponse:
    """06.07 승인본 · 복사. 번호를 고르지 않으면 지금 승인본(?seq= 는 07.04 에서)"""
    if not v21():
        raise AppException("FEATURE_DISABLED", "Not Found", 404)
    return case_screen(
        request,
        locale,
        screen="approval",
        title_key="clinician.approval.title",
        crumb_key="clinician.approval.title",
        case_ref=case_ref,
    )


@cases_router.get("/cases/{case_ref}/approvals/{seq}", response_model=None)
async def old_approval_page(
    request: Request,
    case_ref: str,
    seq: int,
    locale: str = Depends(request_locale),
) -> HTMLResponse | RedirectResponse:
    """옛 기획(v2.0) 승인본 화면과 [승인본 철회]는 이번 납품에서 닫는다. 이 주소로 오면
    06.07 의 같은 승인본으로 보낸다(12-16 PO). 다음 버전에서 06.07 [승인 취소]로 연다"""
    if not v21():
        return await mediup_ui.approval(request, case_ref, seq, locale)
    query = f"seq={seq}"
    lang = request.query_params.get("lang")
    if lang in ("ko", "en"):
        query += f"&lang={lang}"
    return RedirectResponse(
        f"/mediup/cases/{case_ref}/approvals?{query}", status_code=303
    )


@cases_router.get("/cases/{case_ref}/chat", response_class=HTMLResponse)
async def chat_page(
    request: Request, case_ref: str, locale: str = Depends(request_locale)
) -> HTMLResponse:
    """05.01 ~ 05.07b 기록에 질문하기(?conversation= 은 05.05 에서 연 대화)"""
    if not v21():
        raise AppException("FEATURE_DISABLED", "Not Found", 404)
    return case_screen(
        request,
        locale,
        screen="chat",
        title_key="clinician.chat.title",
        crumb_key="clinician.chat.title",
        case_ref=case_ref,
    )


@cases_router.get("/cases/{case_ref}/reprocess", response_class=HTMLResponse)
async def reprocess_page(
    request: Request, case_ref: str, locale: str = Depends(request_locale)
) -> HTMLResponse:
    """07.01 같은 문서로 다시 처리"""
    if not v21():
        raise AppException("FEATURE_DISABLED", "Not Found", 404)
    return case_screen(
        request,
        locale,
        screen="reprocess",
        title_key="clinician.reprocess.title",
        crumb_key="clinician.reprocess.title",
        case_ref=case_ref,
    )


@cases_router.get("/cases/{case_ref}/compare", response_class=HTMLResponse)
async def compare_page(
    request: Request, case_ref: str, locale: str = Depends(request_locale)
) -> HTMLResponse:
    """07.03 새 결과와 비교(06.06 · 07.01 · 07.04 에서)"""
    if not v21():
        raise AppException("FEATURE_DISABLED", "Not Found", 404)
    return case_screen(
        request,
        locale,
        screen="compare",
        title_key="clinician.compare.title",
        crumb_key="clinician.compare.title",
        case_ref=case_ref,
    )


@cases_router.get("/cases/{case_ref}/history", response_class=HTMLResponse)
async def history_page(
    request: Request, case_ref: str, locale: str = Depends(request_locale)
) -> HTMLResponse:
    """07.04 결과, 수정, 승인 이력"""
    if not v21():
        raise AppException("FEATURE_DISABLED", "Not Found", 404)
    return case_screen(
        request,
        locale,
        screen="history",
        title_key="clinician.history.title",
        crumb_key="clinician.history.title",
        case_ref=case_ref,
    )


@cases_router.get("/cases/{case_ref}/print", response_class=HTMLResponse)
async def print_page(
    request: Request, case_ref: str, locale: str = Depends(request_locale)
) -> HTMLResponse:
    """08.01 인쇄 범위와 목적 확인(?seq=)"""
    if not v21():
        raise AppException("FEATURE_DISABLED", "Not Found", 404)
    return case_screen(
        request,
        locale,
        screen="print",
        title_key="clinician.print.title",
        crumb_key="clinician.print.title",
        case_ref=case_ref,
    )


@cases_router.get("/cases/{case_ref}/export", response_class=HTMLResponse)
async def export_page(
    request: Request, case_ref: str, locale: str = Depends(request_locale)
) -> HTMLResponse:
    """08.02 승인본 파일 만들기 · 08.03 다운로드(?seq=)"""
    if not v21():
        raise AppException("FEATURE_DISABLED", "Not Found", 404)
    return case_screen(
        request,
        locale,
        screen="export",
        title_key="clinician.export.title",
        crumb_key="clinician.export.title",
        case_ref=case_ref,
    )
