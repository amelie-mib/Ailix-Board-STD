"""공통 틀과 기준 부품 미리보기 화면

설정으로만 열리고, 숨김 규칙(화면 G · H)을 따른다.
"""

import json
import re

from httpx import AsyncClient

from app.config import settings

URL = "/mediup/clinician/ui-preview"


async def test_closed_unless_enabled(client: AsyncClient) -> None:
    settings.clinician_ui_preview = False
    assert (await client.get(URL)).status_code == 404


async def test_frame(client: AsyncClient) -> None:
    settings.clinician_ui_preview = True
    settings.clinician_chat_enabled = False
    settings.mediup_hospital_name = "가상대학교병원"
    response = await client.get(URL)
    assert response.status_code == 200
    html = response.text
    assert '<body class="cl" data-screen="ui-preview">' in html
    assert "/static/css/clinician.css" in html and "/static/js/clinician/app.js" in html
    assert "가상대학교병원" in html
    assert "담당 환자 문서" in html and "로그아웃" in html
    # 01.01 계정 정보는 펼침 패널(aria-controls 는 화면이 붙임)
    assert 'id="cl-user" aria-expanded="false"' in html
    assert "aria-haspopup" not in html
    # 질문 기능이 없는 구성(chatEnabled=false)은 묻기 묶음을 숨김(비활성이 아님)
    assert 'data-group="ask"' not in html
    assert 'data-group="review"' in html
    assert "작성 전" in html and "6건" in html
    status = json.loads(
        re.search(r'id="cl-status">(.*?)</script>', html, re.S).group(1)
    )  # type: ignore[union-attr]
    assert status["APPROVED"]["tone"] == "brand-soft"
    hospital = json.loads(
        re.search(r'id="cl-settings">(.*?)</script>', html, re.S).group(1)
    )  # type: ignore[union-attr]
    assert hospital["chat"] is False and hospital["maxFiles"] == 300


async def test_chat_group_appears_when_installed(client: AsyncClient) -> None:
    settings.clinician_ui_preview = True
    settings.clinician_chat_enabled = True
    html = (await client.get(URL)).text
    assert 'data-group="ask"' in html
    assert "기록 질문" in html


async def test_english(client: AsyncClient) -> None:
    settings.clinician_ui_preview = True
    html = (await client.get(URL + "?lang=en")).text
    assert '<html lang="en"' in html
    assert "My patient documents" in html
