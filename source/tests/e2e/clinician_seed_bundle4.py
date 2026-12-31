"""묶음 4 브라우저 시험용 합성 접수 건. 값과 문서는 모두 합성이다.

계정을 심고(clinician_seed) 상태가 다른 접수 건 다섯을 만든다. 만든 접수 건 번호는 DB 옆
`cases.json` 에 적어 시험이 읽는다.
    python -m tests.e2e.clinician_seed_bundle4
"""

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update
from sqlalchemy.engine import make_url

from app.config import settings
from app.models.database import async_session_maker, engine
from app.models.mediup import Case, RevisionStatus, SummaryRevision
from app.services.mediup import status
from tests.e2e import clinician_seed
from tests.e2e.clinician_seed_cases import HOST, confirm, login, upload
from tests.mediup.engine_result import record
from tests.mediup.test_gate_api import _read
from tests.mediup.test_v121_api import _refused

NAME, BIRTH = "합성환자가", "1965-03-12"


# 다른 묶음 시드가 접수 건을 더하는 자리. 읽기 전 건('reading')보다 먼저 돈다 —
# 합성 읽기 결과는 읽지 않은 문서 순서대로 들어가기 때문이다
More = Callable[[AsyncClient, dict[str, str], dict[str, str]], Awaitable[None]]


async def main(more: More | None = None) -> None:
    await clinician_seed.main()
    from app.main import app

    refs: dict[str, str] = {}
    async with AsyncClient(transport=ASGITransport(app=app), base_url=HOST) as client:
        h = await login(client, "doc01")
        # 04.01: 요약 준비됨(문서 2건)
        refs["ready"] = await upload(client, h)
        await _read([record(NAME, BIRTH), record(NAME, BIRTH)])
        await confirm(client, h, refs["ready"])
        # 04.02a · 04.11: 3건 중 1건 처리 실패(파일 문제)
        refs["partial"] = await upload(client, h, count=3)
        await _read([record(NAME, BIRTH), record(NAME, BIRTH), _refused()])
        await confirm(client, h, refs["partial"])
        # 04.03: 요약을 만들지 못함(시스템 문제)
        refs["no_result"] = await upload(client, h)
        await _read([record(NAME, BIRTH), record(NAME, BIRTH)])
        await confirm(client, h, refs["no_result"])
        # 04.02 화면 B: 환자 정보 찾음, 확인 전
        refs["found"] = await upload(client, h)
        await _read([record(NAME, BIRTH), record(NAME, BIRTH)])
        # 04.11: 모든 파일 실패 → 확인 전에도 실패 화면
        refs["all_failed"] = await upload(client, h)
        await _read([_refused(), _refused()])
        if more is not None:
            await more(client, h, refs)
        # 04.02 화면 A: 읽기 전(처리 중)
        refs["reading"] = await upload(client, h)

    async with async_session_maker() as db:
        case_id = await db.scalar(
            Case.__table__.select()
            .with_only_columns(Case.id)
            .where(Case.public_id == refs["no_result"])
        )
        await db.execute(
            update(SummaryRevision)
            .where(SummaryRevision.case_id == case_id)
            .values(status=RevisionStatus.FAILED, error_code="ENGINE_UNAVAILABLE")
        )
        # 04.11 화면 A: partial 실패는 파일 문제(대응표 FILE). 코드 없는 거절은
        # UNKNOWN(확인 필요)이라 손상 파일 코드로 바꾼다
        partial = await db.scalar(select(Case).where(Case.public_id == refs["partial"]))
        assert partial is not None
        for member in (await status.snapshot(db, partial)).members:
            if member.state == "failed" and member.reading is not None:
                member.reading.error_code = "CORRUPT"
        await db.commit()
    await engine.dispose()

    folder = Path(make_url(settings.database_url).database or ".").parent
    (folder / "cases.json").write_text(json.dumps(refs), encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())
