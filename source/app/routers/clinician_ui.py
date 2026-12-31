"""의료진 서비스 v2.1.0 화면 (docs/design/ma-clinician-v210.md)

묶음 1 은 공통 틀과 기준 부품만 만든다. 화면은 묶음 2 부터 이 라우터에 붙는다.
기준 부품 미리보기(/mediup/clinician/ui-preview)는 개발 확인용이라 설정
`CLINICIAN_UI_PREVIEW` 가 켜진 설치에서만 열린다. DB 를 열지 않고 합성 값만 쓴다.
"""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from app.branding import get_brand
from app.config import settings
from app.dependencies.locale import request_locale
from app.exceptions import AppException
from app.i18n import page_context
from app.routers.ui import asset_version, templates
from app.services.clinician import status
from app.services.clinician.settings import (
    ClinicianSettings,
    build,
    default_applied,
)

router = APIRouter(prefix="/mediup/clinician", include_in_schema=False)

# 미리보기의 합성 사용자. 와이어(03.01 화면 A 헤더)의 예시 값
PREVIEW_USER = {"name": "김의료", "dept": "내과"}


def require_preview() -> None:
    if not settings.clinician_ui_preview:
        raise AppException("NOT_FOUND", "Not Found", 404)


def preview_settings() -> ClinicianSettings:
    """미리보기는 저장소를 읽지 않고 기본값으로 그린다"""
    return build(default_applied())


def render(
    request: Request,
    locale: str,
    *,
    screen: str,
    title_key: str,
    hospital: ClinicianSettings | None,
    crumbs: list[dict[str, str | None]],
    user: dict[str, str] | None,
    sidebar: dict[str, object] | None = None,
    area: str = "",
    data: dict[str, object] | None = None,
) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="clinician.html",
        context={
            "screen": screen,
            "title_key": title_key,
            "hospital": hospital.for_browser() if hospital else {},
            "hospital_name": settings.mediup_hospital_name,
            "status_table": status.for_browser(),
            "crumbs": crumbs,
            "user": user,
            "sidebar": sidebar,
            "area": area,
            "page_data": data or {},
            "asset_version": asset_version(),
            "brand": get_brand(settings.brand),
            **page_context(locale),
        },
        headers={"Cache-Control": "no-cache, must-revalidate"},
    )


@router.get(
    "/ui-preview",
    response_class=HTMLResponse,
    dependencies=[Depends(require_preview)],
)
async def ui_preview(
    request: Request, locale: str = Depends(request_locale)
) -> HTMLResponse:
    """기준 부품(00.10)과 4상태 공통 화면, 상태 사전을 한 화면에 모은다"""
    return render(
        request,
        locale,
        screen="ui-preview",
        title_key="clinician.preview.title",
        hospital=preview_settings(),
        crumbs=[
            {"key": "clinician.header.cases", "href": "/mediup/cases"},
            {"key": "clinician.preview.title", "href": None},
        ],
        user=PREVIEW_USER,
        sidebar={
            "current": "toc",
            "summary_href": "#",
            "documents_href": "#",
            "chat_href": "#",
            "review_href": "#",
            "documents": 6,
            "review_sub": "clinician.nav.before_writing",
        },
    )
