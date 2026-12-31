"""ADM 01.03 이용 현황 (TEST-ADM-USE-01 · 02)

합성 계정, 합성 접수 건, 합성 감사 기록만 쓴다. 표의 합이 같은 기간 감사 이벤트 수와
같은지, 화면과 파일에 의료진 개인 값과 환자 정보가 없는지 본다.
"""

from datetime import UTC, datetime, time, timedelta
from typing import Any
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.audit_events import AuditEvent
from app.models.local_account import LocalAccount
from app.models.mediup import Case, CaseUsageEvent, ReadingStatus, SummaryRevision
from app.services import clock
from app.services.clinician import auth as clinician_auth
from app.services.console import policy, usage
from app.services.mediup import readiness
from tests.console.conftest import API, BROWSER, HOST, ORG, login, make, setting
from tests.console.test_jobs import (
    FILE_NAME,
    PATIENT_NAME,
    audit,
    new_case,
    read_as,
    team,
)
from tests.console.test_overview import AUTO_INTAKE

ROW_KEYS = {
    "dept",
    "scheduled",
    "readyBeforeCutoff",
    "readyRate",
    "opened",
    "approved",
    "copied",
    "questions",
}
NAMES = ("김의료", "이내과", "박외과")


@pytest.fixture(autouse=True)
def small_hospital(monkeypatch: Any) -> None:
    # 합성 병원은 작아서 진료과 최소 인원을 2명으로 둔다
    monkeypatch.setattr(settings, "mediup_console_usage_min_dept_clinicians", 2)

    async def qa_on(db: Any) -> bool:
        return True

    monkeypatch.setattr(policy, "qa_allowed", qa_on)
    usage._last_success.clear()


def seoul(day_offset: int, hour: int) -> datetime:
    day = usage.as_of().astimezone(clock.zone()).date() + timedelta(days=day_offset)
    return datetime.combine(day, time(hour, 0), clock.zone()).astimezone(UTC)


def done(case: Case, at: datetime) -> SummaryRevision:
    return SummaryRevision(
        public_id="s_" + uuid4().hex,
        case_id=case.id,
        revision_no=1,
        schema_name="s",
        schema_version="1",
        composer="c",
        mapper="m",
        trigger="initial",
        status="done",
        finished_at=at,
    )


def event(entity: str, entity_id: str, at: datetime, **detail: Any) -> AuditEvent:
    return AuditEvent(
        at=at,
        action="R",
        actor="synthetic",
        entity=entity,
        entity_id=entity_id,
        request_id=str(uuid4()),
        detail=detail,
    )


async def hospital(db: AsyncSession, *, old: bool = True) -> dict[str, Case]:
    """내과 2명(진료과 행), 외과 1명(기타). 자동 인입 3건, 직접 접수 1건"""
    await setting(db, "intake", AUTO_INTAKE)
    people = await team(db)
    lee = await make(
        db, "10457", "이내과", role="clinician", position="SPECIALIST", dept="내과"
    )
    park = await make(
        db, "10988", "박외과", role="clinician", position="SPECIALIST", dept="외과"
    )
    created = datetime.now(UTC) - timedelta(days=20 if old else 1)
    kim = people["kim"]
    c1 = await new_case(db, kim, 1, visit=0, channel="scan", created=created)
    c2 = await new_case(db, kim, 2, visit=0, channel="scan", created=created)
    c3 = await new_case(db, park, 3, visit=0, channel="export", created=created)
    c4 = await new_case(db, lee, 4, visit=0, channel="upload", created=created)
    # 진료 예정일은 집계 기준일 이틀 전. 마감(07:00) 전에 준비된 것은 c1, c3
    for case in (c1, c2, c3, c4):
        case.visit_date = seoul(-2, 12).astimezone(clock.zone()).date()
    mark = usage.as_of()
    inside = mark - timedelta(hours=1)
    db.add_all(
        [
            done(c1, seoul(-2, 6)),
            done(c2, seoul(-2, 9)),
            done(c3, seoul(-2, 5)),
            done(c4, seoul(-2, 5)),
            # 요약 열람: 같은 건은 1. 다른 병원과 기준 시각 뒤 기록은 세지 않음
            event(
                clinician_auth.ENTITY,
                "u1",
                inside,
                event=usage.OPENED_EVENT,
                tenant=ORG,
                case=c1.public_id,
            ),
            event(
                clinician_auth.ENTITY,
                "u1",
                inside,
                event=usage.OPENED_EVENT,
                tenant=ORG,
                case=c1.public_id,
            ),
            event(
                clinician_auth.ENTITY,
                "u2",
                inside,
                event=usage.OPENED_EVENT,
                tenant=ORG,
                case=c3.public_id,
            ),
            event(
                clinician_auth.ENTITY,
                "u9",
                inside,
                event=usage.OPENED_EVENT,
                tenant="elsewhere",
                case=c2.public_id,
            ),
            event(
                clinician_auth.ENTITY,
                "u2",
                mark + timedelta(minutes=5),
                event=usage.OPENED_EVENT,
                tenant=ORG,
                case=c2.public_id,
            ),
            # 검토 초안 승인
            event("Approval", "a1", inside, event="APPROVED", caseId=c1.public_id),
            # 질문 2건(같은 건이어도 질문 수)
            event(
                usage.QUESTION_ENTITY,
                c2.public_id,
                inside,
                event=usage.QUESTION_EVENT,
                operation=usage.QUESTION_SUBMIT,
            ),
            event(
                usage.QUESTION_ENTITY,
                c2.public_id,
                inside,
                event=usage.QUESTION_EVENT,
                operation=usage.QUESTION_SUBMIT,
            ),
            # 승인본 복사(복사 완료 기록이 있는 것만)
            CaseUsageEvent(
                kind="copy",
                case_id=c1.id,
                actor_ref="person:x",
                ref="1",
                action=usage.COPY_ACTION,
                copy_delivery_id=1,
                at=inside,
            ),
            CaseUsageEvent(
                kind="copy",
                case_id=c1.id,
                actor_ref="person:x",
                ref="1",
                action=usage.COPY_ACTION,
                copy_delivery_id=None,
                at=inside,
            ),
        ]
    )
    await db.commit()
    return {"c1": c1, "c2": c2, "c3": c3, "c4": c4}


async def usage_view(client: AsyncClient, **params: str) -> dict[str, Any]:
    response = await client.get(API + "/usage", params=params, headers=BROWSER)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def clean(text: str, people: list[LocalAccount] | None = None) -> None:
    """의료진 개인 값과 환자 정보가 없다(TEST-ADM-USE-02)"""
    assert PATIENT_NAME not in text and FILE_NAME not in text
    for name in NAMES:
        assert name not in text
    for row in people or []:
        assert row.login not in text and row.subject not in text


async def test_table_sums_match_audit_counts(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-USE-01: 진료과별 합 = 같은 기간 감사 이벤트 수"""
    await hospital(db_session)
    assert (await login(client, "ops01")).status_code == 200
    body = await usage_view(client)
    assert body["insufficient"] is False and body["questionsEnabled"] is True
    assert body["departments"] == ["내과", "외과"]
    assert body["minClinicians"] == 2
    rows = {r["dept"]: r for r in body["rows"]}
    assert set(rows) == {"내과", usage.OTHER}
    assert all(set(r) == ROW_KEYS for r in body["rows"])
    assert (rows["내과"]["scheduled"], rows["내과"]["readyBeforeCutoff"]) == (2, 1)
    assert rows["내과"]["readyRate"] == 50
    assert (rows[usage.OTHER]["scheduled"], rows[usage.OTHER]["readyRate"]) == (1, 100)
    assert (rows["내과"]["opened"], rows[usage.OTHER]["opened"]) == (1, 1)
    assert (rows["내과"]["approved"], rows["내과"]["copied"]) == (1, 1)
    assert rows["내과"]["questions"] == 2

    # 감사 기록에서 직접 센 값과 표의 합이 같다
    mark = usage.as_of()
    events = [
        e
        for e in await db_session.scalars(select(AuditEvent))
        if usage.aware(e.at) < mark and e.detail
    ]
    opened = {
        e.detail["case"]
        for e in events
        if e.detail.get("event") == usage.OPENED_EVENT and e.detail.get("tenant") == ORG
    }
    approved = {
        e.detail["caseId"] for e in events if e.detail.get("event") == "APPROVED"
    }
    asked = [e for e in events if e.detail.get("event") == usage.QUESTION_EVENT]
    total = body["tiles"]
    for key, expected in (
        ("opened", len(opened)),
        ("approved", len(approved)),
        ("questions", len(asked)),
    ):
        assert sum(r[key] for r in body["rows"]) == expected, key
    assert total["opened"] == len(opened) and total["approved"] == len(approved)
    assert total["copied"] == sum(r["copied"] for r in body["rows"]) == 1
    assert (total["scheduled"], total["readyBeforeCutoff"], total["readyRate"]) == (
        3,
        2,
        67,
    )
    viewed = await audit(db_session, "USAGE_VIEWED")
    assert [(e["period"], e["dept"]) for e in viewed] == [("4w", None)]


async def test_no_clinician_or_patient_values_on_screen_or_file(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-USE-02: 화면과 파일에 개인 단위 값과 환자 정보가 없다"""
    await hospital(db_session)
    people = list(
        await db_session.scalars(select(LocalAccount).where(LocalAccount.tenant == ORG))
    )
    assert (await login(client, "ops01")).status_code == 200
    response = await client.get(API + "/usage", headers=BROWSER)
    clean(response.text, people)
    exported = await client.get(API + "/usage.csv", headers=BROWSER)
    assert exported.status_code == 200, exported.text
    assert exported.headers["content-type"].startswith("text/csv")
    assert exported.headers["content-disposition"].startswith(
        'attachment; filename="usage_'
    )
    text = exported.content.decode("utf-8-sig")
    clean(text, people)
    lines = text.strip().splitlines()
    assert lines[0].split(",") == [
        "진료과",
        "진료 예정 접수",
        "마감 전 요약 준비",
        "요약 열람",
        "검토 초안 승인",
        "승인본 복사",
        "질문",
    ]
    assert lines[1:] == [
        "내과,2,1(50%),1,1,1,2",
        "기타(2명 미만 진료과),1,1(100%),1,0,0,0",
    ]
    exported_events = await audit(db_session, "USAGE_EXPORTED")
    assert len(exported_events) == 1
    clean(str(exported_events), people)


async def test_small_department_and_early_operation(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """인원이 적은 진료과는 진료과별 값 없음. 운영 2주 전에는 비율 없음"""
    await hospital(db_session, old=False)
    assert (await login(client, "ops01")).status_code == 200
    body = await usage_view(client)
    assert body["insufficient"] is True
    assert body["tiles"]["readyRate"] is None
    assert all(r["readyRate"] is None for r in body["rows"])
    exported = await client.get(API + "/usage.csv", headers=BROWSER)
    assert "내과,2,1(–),1,1,1,2" in exported.content.decode("utf-8-sig")

    small = await usage_view(client, dept="외과")
    assert small["smallDept"] is True and small["tiles"] is None and small["rows"] == []
    denied = await client.get(
        API + "/usage.csv", params={"dept": "외과"}, headers=BROWSER
    )
    assert denied.status_code == 422
    assert denied.json()["error"]["code"] == "DEPT_TOO_SMALL"
    one = await usage_view(client, dept="내과")
    assert [r["dept"] for r in one["rows"]] == ["내과"]


async def test_period_rules_roles_and_failure(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: Any
) -> None:
    """기간 422, 역할 403(계정관리자), 집계 실패 503(마지막 성공 시각)"""
    await hospital(db_session)
    assert (await login(client, "ops01")).status_code == 200
    last = usage.as_of().astimezone(clock.zone()).date()
    cases = (
        ({"period": "custom"}, "PERIOD_REQUIRED"),
        (
            {
                "period": "custom",
                "from": str(last),
                "to": str(last - timedelta(days=1)),
            },
            "INVALID_PERIOD",
        ),
        (
            {
                "period": "custom",
                "from": str(last),
                "to": str(last + timedelta(days=1)),
            },
            "PERIOD_AFTER_AS_OF",
        ),
        (
            {
                "period": "custom",
                "from": str(last - timedelta(days=400)),
                "to": str(last),
            },
            "PERIOD_TOO_LONG",
        ),
    )
    for params, code in cases:
        response = await client.get(API + "/usage", params=params, headers=BROWSER)
        assert response.status_code == 422, params
        assert response.json()["error"]["code"] == code
    custom = await usage_view(
        client,
        period="custom",
        **{"from": str(last - timedelta(days=6)), "to": str(last)},
    )
    assert custom["rows"]

    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("synthetic")

    monkeypatch.setattr(usage, "collect", broken)
    failed = await client.get(API + "/usage", headers=BROWSER)
    assert failed.status_code == 503
    assert failed.json()["error"]["details"]["lastSuccessAt"] is not None

    assert (await login(client, "acct01")).status_code == 200
    assert (await client.get(API + "/usage", headers=BROWSER)).status_code == 403
    assert (await client.get(API + "/usage.csv", headers=BROWSER)).status_code == 403
    await make(
        db_session, "sec01", "한보안", ops=["security_officer"], dept="의료정보팀"
    )
    assert (await login(client, "sec01")).status_code == 200
    page = await client.get(HOST + "/console/usage")
    assert page.status_code == 200 and 'data-screen="usage"' in page.text


async def test_r17_unreadable_cases_stay_in_the_denominator(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """R-17(H-10): 진료 예정 3건 중 1건이 모든 문서 CONTENT_EMPTY(의료진 04.03 화면 F)
    면 분모는 3, 그 건은 준비된 건에서 빠지고 타일 아래 줄은 '요약할 내용을 읽지 못함
    1건'이다. 의료진 03.01 과 같은 공용 계산(readiness)을 쓴다"""
    await setting(db_session, "intake", AUTO_INTAKE)
    people = await team(db_session)
    created = datetime.now(UTC) - timedelta(days=20)
    cases = [
        await new_case(
            db_session,
            people["kim"],
            no,
            readings=(ReadingStatus.DONE, ReadingStatus.DONE),
            visit=0,
            channel="scan",
            created=created,
        )
        for no in (1, 2, 3)
    ]
    day = seoul(-2, 12).astimezone(clock.zone()).date()
    for case in cases:
        case.visit_date = day
    db_session.add_all([done(c, seoul(-2, 6)) for c in cases])
    await db_session.commit()
    await read_as(db_session, cases[0], ["CONTENT_EMPTY", "CONTENT_EMPTY"])
    # 한 문서만 CONTENT_EMPTY 인 건은 준비된 건이다
    await read_as(db_session, cases[1], ["CONTENT_EMPTY", "FULL"])
    await read_as(db_session, cases[2], ["FULL", "FULL"])
    assert await readiness.unreadable_cases(db_session, [c.id for c in cases]) == {
        cases[0].id
    }
    assert (await login(client, "ops01")).status_code == 200
    tiles = (await usage_view(client))["tiles"]
    assert (tiles["scheduled"], tiles["readyBeforeCutoff"], tiles["readyRate"]) == (
        3,
        2,
        67,
    )
    assert tiles["unreadable"] == 1
    assert readiness.prepared([1, 2, 3], [1, 2, 3], {1}) == readiness.Prepared(3, 2, 1)
