"""06.01 기록의 시간 순 보기(TEST-A26-0601)

날짜 불명 건은 별도 묶음, 단위가 다른 검사 결과는 잇지 않고 안내만,
사건의 출처 문서 · 쪽이 그 사건 날짜의 문서와 같다. 문서와 엔진 응답은 모두 합성이다.
"""

from typing import Any

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from tests.clinician.cases_helpers import CASES, record
from tests.clinician.test_summary import events, ready_case
from tests.console.conftest import (  # noqa: F401 — console_env 는 autouse
    ORG,
    console_env,
)
from tests.mediup.engine_result import completion, leaf


def lab(day: str | None, value: str, unit: str | None) -> dict[str, Any]:
    """검사결과지 한 장: 작성일 day, HbA1c 값 하나(합성)"""
    header: dict[str, Any] = {
        "document_type": "lab_result",
        "issuer": "합성검사센터",
        "patient_name": "김합성",
        "birth_date": "1960-01-02",
    }
    header_loc: dict[str, Any] = {
        "document_type": leaf("lab_result", 1, 0.05),
        "patient_name": leaf("김합성", 1, 0.08),
        "birth_date": leaf("1960-01-02", 1, 0.09),
    }
    if day:
        header["record_date"] = day
        header_loc["record_date"] = leaf(day, 1, 0.06)
    result: dict[str, Any] = {"test_name": "HbA1c", "value": value}
    result_loc: dict[str, Any] = {
        "test_name": leaf("HbA1c", 1, 0.2),
        "value": leaf(value, 1, 0.2),
    }
    if unit:
        result["unit"] = unit
        result_loc["unit"] = leaf(unit, 1, 0.2)
    return completion(
        {"record_headers": [header], "results": [result]},
        {"record_headers": [header_loc], "results": [result_loc]},
    )


async def test_timeline_groups_by_date_and_marks_units(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """의뢰서(08-21) + 다른 단위 검사(07-02) + 날짜 없는 검사

    날짜순, 단위 안내, 날짜 불명 묶음
    """
    h, case = await ready_case(
        client,
        db_session,
        [record(), lab("2026-07-02", "42", "mmol/mol"), lab(None, "6.0", "%")],
    )
    res = await client.get(f"{CASES}/{case}/timeline?enter=true", headers=h)
    assert res.status_code == 200, res.text
    body = res.json()
    dates = [g["date"] for g in body["groups"]]
    assert dates == sorted(dates, reverse=True)
    assert dates[0] == "2026-08-21" and dates[-1] == "2026-07-02"
    first = body["groups"][0]["events"]
    labs = [e for e in first if e["kind"] == "lab"]
    assert labs and labs[0]["values"][0]["name"] == "HbA1c"
    assert labs[0]["values"][0]["unit"] == "%"
    # 가장 최근 값(08-21 %)에는 안내가 없고, 지난 값(07-02 mmol/mol)에만 있다
    assert labs[0]["values"][0]["unitNote"] is False
    older = body["groups"][-1]["events"][0]
    assert older["values"][0] == {
        "name": "HbA1c",
        "value": "42",
        "unit": "mmol/mol",
        "unitNote": True,
    }
    assert older["dateKind"] == "written"
    referral = [e for e in first if e["kind"] == "referral_letter"]
    assert referral and all(e["text"] for e in referral)
    # 사건 출처는 그 날짜의 문서와 쪽
    docs = {d["documentId"]: d for d in body["documents"]}
    for group in body["groups"]:
        for event in group["events"]:
            assert event["docRef"] in docs
            assert (
                event["page"] is None
                or 1 <= event["page"] <= docs[event["docRef"]]["pages"]
            )
    # 날짜를 하나도 찾지 못한 문서는 따로(문서 수만)
    assert len(body["undated"]) == 1
    assert body["undated"][0] not in {
        e["docRef"] for g in body["groups"] for e in g["events"]
    }
    assert set(body["settings"]) == {"chat"}
    logged = await events(db_session, "EVT-CLN-06.01")
    assert len(logged) == 1
    assert logged[0]["undated"] == 1 and logged[0]["events"] >= 2
    assert "HbA1c" not in str(logged[0])


async def test_timeline_same_unit_has_no_note(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """단위가 같으면 안내하지 않는다(K-40: 대조가 될 때만)"""
    h, case = await ready_case(
        client,
        db_session,
        [lab("2026-08-01", "6.1", "%"), lab("2026-07-01", "6.4", "%")],
    )
    body = (await client.get(f"{CASES}/{case}/timeline", headers=h)).json()
    values = [v for g in body["groups"] for e in g["events"] for v in e["values"] or []]
    assert len(values) == 2
    assert not any(v["unitNote"] for v in values)
    # enter 없이 다시 읽으면 감사 기록을 남기지 않는다
    assert await events(db_session, "EVT-CLN-06.01") == []


async def test_timeline_needs_patient_confirmation(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    from tests.clinician.cases_helpers import person, read, signed_in, upload

    await person(db_session, "doc01", "김의료")
    h = await signed_in(client, "doc01")
    case = await upload(client, h, count=1)
    await read([record()])
    res = await client.get(f"{CASES}/{case}/timeline", headers=h)
    assert res.status_code in (403, 409)
