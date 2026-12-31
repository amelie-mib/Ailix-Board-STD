"""운영콘솔 API 전체에 환자 값이 나오지 않는다(재설계안 5.4, PR 리뷰 영역 1)

합성 접수 건에 환자 이름, 등록번호, 파일명, 요약 문장, 엔진 오류 원문을 넣고
스캔 폴더에도 환자 폴더를 둔다. 다섯 운영 역할로 들어가 운영콘솔의 모든 GET API 를
부르고, 어느 응답에도 그 값이 없는지 본다. 경로 값({ref} 등)은 목록 응답에서 모은
참조로 채운다.
"""

import re
from pathlib import Path
from typing import Any

from fastapi.routing import APIRoute
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.models.local_account import LocalAccount
from app.models.mediup import Case, DocumentReading, ReadingStatus, SummaryRevision
from app.services.console import roles, watcher
from tests.console.conftest import BROWSER, HOST, ORG, login, make
from tests.console.test_jobs import FILE_NAME, PATIENT_NAME, new_case
from tests.console.test_watcher import drop, hospital, pdf, root  # noqa: F401

MRN = "73519246"
SUMMARY = "합성요약문장 우측 하지 부종"
# 폴더 등록번호는 03.09 접수 안내의 예시(0012345)와 겹치지 않는 값
FOLDER_MRN = "0098761"
SECRETS = (PATIENT_NAME, FILE_NAME, MRN, SUMMARY, FOLDER_MRN, "20261340")
PREFIX = "/api/v1/console"
REF_KEYS = ("number", "component", "key")


def console_gets() -> list[str]:
    def walk(routes: list[Any]) -> Any:
        for r in routes:
            if isinstance(r, APIRoute):
                yield r
            elif hasattr(r, "original_router"):
                yield from walk(r.original_router.routes)

    return sorted(
        {
            r.path
            for r in walk(app.routes)
            if r.path.startswith(PREFIX) and "GET" in r.methods
        }
    )


def harvest(value: object, found: set[str]) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            if (
                isinstance(v, str | int)
                and not isinstance(v, bool)
                and (k.lower().endswith("ref") or k in REF_KEYS)
                and re.fullmatch(r"[\w:.-]{1,80}", str(v))
            ):
                found.add(str(v))
            harvest(v, found)
    elif isinstance(value, list):
        for v in value:
            harvest(v, found)


async def seed(db: AsyncSession, root: Path) -> None:  # noqa: F811
    await hospital(db, root)
    kim = await db.scalar(select(LocalAccount).where(LocalAccount.login == "10231"))
    assert kim is not None
    done, failed = ReadingStatus.DONE, ReadingStatus.FAILED
    case = await new_case(db, kim, 7, readings=(done, failed))
    await new_case(db, kim, 8, readings=(failed,))
    await db.execute(update(Case).where(Case.id == case.id).values(patient_mrn=MRN))
    await db.execute(
        update(DocumentReading)
        .where(DocumentReading.status == done)
        .values(values={"chief_complaint": SUMMARY})
    )
    db.add(
        SummaryRevision(
            public_id="s_sweep",
            case_id=case.id,
            revision_no=1,
            schema_name="s",
            schema_version="1",
            composer="c",
            mapper="m",
            trigger="initial",
            status="done",
            sections=[{"title": "요약", "text": SUMMARY}],
        )
    )
    await db.commit()
    for rel in (
        f"내과/김의료_10231/{FOLDER_MRN}_20261340/홍길순.pdf",
        "홍길순_스캔.pdf",
    ):
        drop(root / "scan", rel, pdf(rel))
    await watcher.scan_once(db, ORG)


async def test_no_console_get_api_returns_patient_values(
    client: AsyncClient,
    db_session: AsyncSession,
    root: Path,  # noqa: F811
) -> None:
    await seed(db_session, root)
    for n, role in enumerate(roles.OPS_ROLES):
        await make(db_session, f"sweep{n}", f"점검{n}", ops=[role], dept="의료정보팀")

    paths = console_gets()
    plain = [p for p in paths if "{" not in p]
    with_ref = [p for p in paths if "{" in p]
    assert len(plain) > 40 and len(with_ref) > 15
    called: dict[str, int] = {}
    opened: set[str] = set()
    for n, _ in enumerate(roles.OPS_ROLES):
        assert (await login(client, f"sweep{n}")).status_code == 200
        refs: set[str] = set()
        for path in plain:
            res = await client.get(HOST + path, headers=BROWSER)
            called[path] = called.get(path, 0) + 1
            for secret in SECRETS:
                assert secret not in res.text, (path, secret)
            if res.headers.get("content-type", "").startswith("application/json"):
                harvest(res.json(), refs)
        for path in with_ref:
            for ref in sorted(refs):
                url = re.sub(r"\{[^}]+\}", ref, path)
                res = await client.get(HOST + url, headers=BROWSER)
                for secret in SECRETS:
                    assert secret not in res.text, (url, secret)
                if res.status_code == 200:
                    opened.add(path)
                    break
                if res.status_code == 403:
                    # 이 역할이 열 수 없는 화면. 다른 참조로도 같다
                    break
    assert set(called) == set(plain)
    # 작업 · 계정 · 감사 상세는 실제로 열어 본다(오류 기록 상세는 test_errors 가 본다)
    for must in (
        PREFIX + "/jobs/{ref}",
        PREFIX + "/users/{user_ref}",
        PREFIX + "/audit/events/{ref}",
    ):
        assert must in opened, (must, sorted(opened))
