"""ADM 08.02 장애 분석 자료 확인과 반출

TEST-ADM-SUP-01: 원문과 비밀정보 기본 제외 및 승인 없는 반출 차단. 생성 뒤 검사에
걸리면 폐기, 반출 거절은 사유 필수, 요청한 본인은 승인 못 함, 역할 검사도 본다.
계정과 기록은 모두 합성이다.
"""

import hashlib
import json
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_events import AuditEvent
from app.models.console import ErrorRecord, SupportBundle
from app.services.console import errors
from app.services.console import support_bundles as store
from tests.console.conftest import API, BROWSER, HOST, ORG, login, make, no_leak
from tests.console.test_audit import opened

BUNDLES = API + "/support-bundles"


async def incident(client: AsyncClient) -> str:
    res = await client.post(
        API + "/incidents",
        headers=BROWSER,
        json={
            "requestId": str(uuid4()),
            "title": "처리 지연",
            "errorRef": "ERR-0000ABCD",
        },
    )
    assert res.status_code == 201, res.text
    ref: str = res.json()["ref"]
    return ref


def ask(ref: str, **over: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "requestId": str(uuid4()),
        "incidentRef": ref,
        "include": ["VERSIONS", "ERRORS"],
        "approvalRef": "SEC-2026-0412",
        "reviewed": True,
    }
    data.update(over)
    return data


async def seed(db: AsyncSession) -> None:
    await make(db, "sys01", "박시스템", ops=["system_admin"], dept="전산팀")
    await make(db, "sec01", "한보안", ops=["security_officer"], dept="보안팀")
    db.add(
        ErrorRecord(
            id=str(uuid4()),
            tenant=ORG,
            error_ref="ERR-0000ABCD",
            group_ref="ERR-0000ABCD",
            kind=errors.PROCESS_FAILED,
            screen_id="04.11",
            code="CORRUPT",
            at=datetime.now(UTC),
        )
    )
    await db.commit()


async def test_patient_data_is_left_out_and_export_needs_approval(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-SUP-01: 자료에는 버전 · 상태 · 오류 코드 · 요청 참조번호만 있고,
    승인 번호와 병원 확인이 없으면 만들지 않으며, 반출 승인 전에는 내려받지 못한다"""
    await seed(db_session)
    assert (await login(client, "sys01")).status_code == 200
    ref = await incident(client)

    missing = await client.post(
        BUNDLES, headers=BROWSER, json=ask(ref, approvalRef="", reviewed=False)
    )
    assert missing.status_code == 422
    assert missing.json()["error"]["code"] == "BUNDLE_APPROVAL_REQUIRED"
    assert missing.json()["error"]["details"]["fields"] == ["reviewed", "approvalRef"]
    # 승인 번호는 06.02 와 같은 형식 규칙(Q-238)
    odd = await client.post(
        BUNDLES, headers=BROWSER, json=ask(ref, approvalRef="보안 1")
    )
    assert odd.status_code == 422
    assert odd.json()["error"]["message"] == "승인 번호 형식이 맞지 않습니다."

    made = await client.post(BUNDLES, headers=BROWSER, json=ask(ref))
    assert made.status_code == 201, made.text
    bundle = made.json()
    assert bundle["bundleId"] == "SB-001" and bundle["state"] == "AWAITING"
    assert bundle["checkResult"] == {"passed": True, "hits": 0}

    row = await db_session.scalar(select(SupportBundle))
    assert row is not None and row.content is not None
    content = json.loads(row.content)
    assert set(content) == {
        "format",
        "incidentRef",
        "approvalRef",
        "generatedAt",
        "include",
        "versions",
        "errors",
    }
    assert content["errors"][0]["errorRef"] == "ERR-0000ABCD"
    assert set(content["errors"][0]) == {
        "errorRef",
        "groupRef",
        "kind",
        "code",
        "screenId",
        "at",
        "steps",
    }
    for word in ("patient", "fileName", "file_name", "name", "text", "content"):
        assert f'"{word}"' not in row.content

    blocked = await client.post(f"{BUNDLES}/SB-001/download", headers=BROWSER)
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "BUNDLE_NOT_APPROVED"
    # 시스템관리자는 반출을 승인하지 못한다
    own = await client.post(
        f"{BUNDLES}/SB-001/decision", headers=BROWSER, json={"decision": "APPROVE"}
    )
    assert own.status_code == 403

    assert (await login(client, "sec01")).status_code == 200
    cannot = await client.post(BUNDLES, headers=BROWSER, json=ask(ref))
    assert cannot.status_code == 403
    listed = (await client.get(BUNDLES, headers=BROWSER)).json()
    assert listed["awaitingCount"] == 1
    assert listed["can"] == {"create": False, "approve": True}
    ok = await client.post(
        f"{BUNDLES}/sb-001/decision", headers=BROWSER, json={"decision": "APPROVE"}
    )
    assert ok.status_code == 200 and ok.json()["state"] == "EXPORTED"
    twice = await client.post(
        f"{BUNDLES}/SB-001/decision", headers=BROWSER, json={"decision": "APPROVE"}
    )
    assert twice.json()["error"]["code"] == "BUNDLE_STATE"

    file = await client.post(f"{BUNDLES}/SB-001/download", headers=BROWSER)
    assert file.status_code == 200, file.text
    # ⑧-1: 06.02 와 같은 암호 ZIP(Q-238)
    got = file.json()
    inner = got["fileName"].removesuffix(".zip") + ".json"
    data = opened(got, inner)
    assert hashlib.sha256(data).hexdigest() == row.digest
    assert json.loads(data)["incidentRef"] == ref

    events = list(
        await db_session.scalars(
            select(AuditEvent)
            .where(AuditEvent.entity == "SupportBundle")
            .order_by(AuditEvent.id)
        )
    )
    assert [(e.detail["event"], e.detail.get("decision")) for e in events] == [
        ("EVT-SUPPORT-BUNDLE-CREATE", None),
        ("EVT-SUPPORT-BUNDLE-EXPORT", "APPROVED"),
        ("EVT-SUPPORT-BUNDLE-EXPORT", "DOWNLOADED"),
    ]
    assert events[-1].detail["sha256"] == got["sha256"]
    for event in events:
        assert event.detail["approvalRef"] == "SEC-2026-0412"
        no_leak(got["password"], json.dumps(event.detail))
        assert "CORRUPT" not in json.dumps(event.detail, ensure_ascii=False)


async def test_sensitive_values_discard_the_bundle_and_rejection_needs_reason(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: Any
) -> None:
    """생성 뒤 검사에 걸리면 내용을 버리고 [제안] 문구를 낸다. 거절은 사유가 필요하고
    거절한 자료도 내용을 지운다. 요청한 본인은 승인하지 못한다"""
    await seed(db_session)
    await make(
        db_session,
        "both01",
        "겸직자",
        ops=["system_admin", "security_officer"],
        dept="전산팀",
    )
    assert (await login(client, "sys01")).status_code == 200
    ref = await incident(client)

    real = store.errors

    async def leaky(db: Any, tenant: str, inc: Any) -> list[Any]:
        rows = await real(db, tenant, inc)
        rows[0]["code"] = "scan_00001234567.pdf"
        return rows

    monkeypatch.setattr(store, "errors", leaky)
    hit = await client.post(BUNDLES, headers=BROWSER, json=ask(ref))
    assert hit.status_code == 201
    assert hit.json()["state"] == "CHECK_FAILED"
    assert hit.json()["checkResult"] == {"passed": False, "hits": 1}
    assert "폐기했습니다" in hit.json()["message"]
    row = await db_session.scalar(select(SupportBundle))
    assert row is not None and row.content is None and row.digest is None
    assert row.check_hits == ["errors[0].code"]
    monkeypatch.setattr(store, "errors", real)

    # 범위를 줄여 다시
    again = await client.post(
        BUNDLES, headers=BROWSER, json=ask(ref, include=["VERSIONS"])
    )
    assert again.json()["state"] == "AWAITING" and again.json()["include"] == [
        "VERSIONS"
    ]

    assert (await login(client, "sec01")).status_code == 200
    no_reason = await client.post(
        f"{BUNDLES}/SB-002/decision", headers=BROWSER, json={"decision": "REJECT"}
    )
    assert no_reason.status_code == 422
    rejected = await client.post(
        f"{BUNDLES}/SB-002/decision",
        headers=BROWSER,
        json={"decision": "REJECT", "reason": "범위 재확인 필요"},
    )
    assert rejected.json()["state"] == "REJECTED"
    assert rejected.json()["rejectReason"] == "범위 재확인 필요"
    gone = await db_session.scalar(select(SupportBundle).where(SupportBundle.seq == 2))
    assert gone is not None
    await db_session.refresh(gone)
    assert gone.content is None
    assert (
        await client.post(f"{BUNDLES}/SB-002/download", headers=BROWSER)
    ).status_code == 409

    assert (await login(client, "both01")).status_code == 200
    mine = await client.post(BUNDLES, headers=BROWSER, json=ask(ref))
    self_ok = await client.post(
        f"{BUNDLES}/{mine.json()['bundleId']}/decision",
        headers=BROWSER,
        json={"decision": "APPROVE"},
    )
    assert self_ok.status_code == 409
    assert self_ok.json()["error"]["code"] == "BUNDLE_SELF_APPROVAL"


async def test_bundle_screen_roles(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """08.02 머리 '시스템관리자, 보안담당자(반출 승인)'. 운영자는 화면과 API 모두 403.
    보안담당자 경로 줄의 '기술 지원과 장애 기록'은 열 수 없으니 링크가 아니다"""
    await make(db_session, "ops01", "이운영", ops=["operator"], dept="의료정보팀")
    await make(db_session, "sec01", "한보안", ops=["security_officer"], dept="보안팀")
    assert (await login(client, "ops01")).status_code == 200
    assert (await client.get(BUNDLES, headers=BROWSER)).status_code == 403
    page = await client.get(HOST + "/console/support/bundles", headers=BROWSER)
    assert page.status_code == 403

    assert (await login(client, "sec01")).status_code == 200
    page = await client.get(
        HOST + "/console/support/bundles?incident=INC-001", headers=BROWSER
    )
    assert page.status_code == 200
    assert 'href="/console/support"' not in page.text
    assert (
        await client.get(BUNDLES + "?incident=INC-404", headers=BROWSER)
    ).status_code == 404


async def test_engine_response_headers_go_into_the_bundle(
    db_session: AsyncSession,
) -> None:
    """③ 엔진 요청 ID, 처리 시간, 엔진 버전과 호출 단계(04.02 ④ 와 같은 원본, Q-236).
    숫자만으로 된 값은 식별자로 보지 않고 검사에 건다"""
    from app.models.mediup import CaseDocument, DocumentReading, ReadingStatus
    from tests.console.test_jobs import new_case, team

    people = await team(db_session)
    case = await new_case(
        db_session,
        people["kim"],
        1,
        readings=(ReadingStatus.FAILED,),
        codes=("ENGINE_UNAVAILABLE",),
    )
    reading = await db_session.scalar(
        select(DocumentReading)
        .join(CaseDocument, CaseDocument.document_id == DocumentReading.document_id)
        .where(CaseDocument.case_id == case.id)
    )
    assert reading is not None
    assert await store.engine_calls(db_session, case.id) == []  # 머리글 전의 읽기
    reading.engine_request_id = "0b1c-req-77"
    reading.engine_processing_ms = 1500
    reading.engine_version = "2.1.0"
    reading.engine_calls = [
        {
            "step": "create",
            "status": 503,
            "requestId": "0b1c-req-77",
            "processingMs": 1500,
            "version": "2.1.0",
        }
    ]
    await db_session.commit()
    got = await store.engine_calls(db_session, case.id)
    assert got == [
        {
            "status": "failed",
            "engineRequestId": "0b1c-req-77",
            "processingMs": 1500,
            "engineVersion": "2.1.0",
            "calls": [
                {
                    "step": "create",
                    "status": 503,
                    "engineRequestId": "0b1c-req-77",
                    "processingMs": 1500,
                    "engineVersion": "2.1.0",
                }
            ],
        }
    ]
    assert store.scan({"errors": [{"steps": {"engine": got}}]}) == []
    assert store.scan({"engineRequestId": "1234567890"}) == ["engineRequestId"]
