"""07.03. 합성 원문으로 저장한 두 AI 결과와 실제 검토·승인 API를 사용한다."""

from copy import deepcopy
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from ulid import ULID

from app.config import settings
from app.models import AuditEvent
from app.models.mediup import Approval, Case, ReviewDraft, SummaryRevision
from app.services.mediup import review_comparison
from tests.mediup.engine_result import record
from tests.mediup.test_review_api import (
    ACTOR,
    _approve,
    _item,
    _open,
    _patch,
    _ready,
    _url,
)


@pytest.fixture(autouse=True)
def approval_on() -> None:
    settings.mediup_features = ["summary", "approval"]


async def _next(
    db: AsyncSession, case_id: str, *, source: str = "valid"
) -> SummaryRevision:
    case = await db.scalar(select(Case).where(Case.public_id == case_id))
    assert case
    prev = await db.scalar(
        select(SummaryRevision)
        .where(SummaryRevision.case_id == case.id)
        .order_by(SummaryRevision.revision_no.desc())
        .limit(1)
    )
    assert prev
    sections = deepcopy(prev.sections)
    assert sections
    lab = next(s for s in sections if s["sectionId"] == "results")["items"][0]
    lab["fields"]["unit"] = "새단위"
    lab["text"] = "HbA1c 6.1 새단위"
    if source == "missing":
        lab["citations"] = []
    elif source == "foreign":
        lab["citations"][0]["documentId"] = "other-case-document"
    note = next(s for s in sections if s["sectionId"] == "problems")["items"][0]
    note["text"] += " "
    target = SummaryRevision(
        case_id=case.id,
        public_id=str(ULID()),
        revision_no=prev.revision_no + 1,
        schema_name=prev.schema_name,
        schema_version=prev.schema_version,
        composer=prev.composer,
        mapper=prev.mapper,
        trigger="requested",
        status="done",
        manifest=deepcopy(prev.manifest),
        manifest_hash=prev.manifest_hash,
        sections=sections,
        finished_at=prev.finished_at,
    )
    db.add(target)
    await db.commit()
    return target


def _path(case: str, draft: dict[str, Any], number: int = 2) -> str:
    return _url(case, f"/reviews/{draft['id']}/comparisons/{number}")


async def test_only_chosen_changes_form_new_draft_and_retry_keeps_one(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    case = await _ready(client, [record(), record()])
    draft = await _open(client, case)
    diagnosis = _item(draft, "problems")
    saved = await _patch(
        client,
        case,
        draft,
        [
            {
                "op": "replace",
                "opId": "edit",
                "itemId": diagnosis["itemId"],
                "text": "의료진 확인값",
            },
            {
                "op": "insert",
                "opId": "add",
                "itemId": "human1",
                "sectionId": "problems",
                "text": "의료진 메모",
            },
        ],
    )
    assert saved.status_code == 200, saved.text
    draft = saved.json()
    await _next(db_session, case)
    path = _path(case, draft)
    preview = await client.get(path)
    assert preview.status_code == 200, preview.text
    rows = preview.json()["rows"]
    assert not any((r["current"] or {}).get("text") == "의료진 메모" for r in rows)
    assert any((r["current"] or {}).get("text") == "의료진 확인값" for r in rows)
    lab = next(r for r in rows if r["sectionId"] == "results")
    assert lab["change"] == "unit" and lab["new"]["citations"]
    payload = {"selected": [lab["id"]]}
    headers = {**ACTOR, "If-Match": '"1"'}
    for code in (201, 200):
        response = await client.post(path, json=payload, headers=headers)
        assert response.status_code == code, response.text
        assert response.json()["draftNo"] == 2
    current = (await client.get(_url(case, "/reviews/current"))).json()
    assert current["scope"]["revisionNo"] == 2 and current["revision"] == 0
    assert _item(current, "results")["fields"]["unit"] == "새단위"
    problems = next(
        s["items"] for s in current["sections"] if s["sectionId"] == "problems"
    )
    assert {i["text"] for i in problems} >= {"의료진 확인값", "의료진 메모"}
    old = (await client.get(_url(case, "/result-history/drafts/1/1"))).json()
    assert _item(old, "results")["fields"]["unit"] == "%"
    assert await db_session.scalar(select(func.count(ReviewDraft.id))) == 2
    assert await db_session.scalar(select(func.count(Approval.id))) == 0
    audit = await db_session.scalar(
        select(AuditEvent)
        .where(AuditEvent.entity_id == current["id"])
        .order_by(AuditEvent.id)
    )
    assert audit and audit.detail["event"] == "REVIEW_COMPARISON_APPLIED"
    assert {r["selected"] for r in audit.detail["decisions"]} == {True, False}


async def test_changed_review_or_target_prevents_application(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    case = await _ready(client, [record(), record()])
    draft = await _open(client, case)
    await _next(db_session, case)
    path = _path(case, draft)
    rows = (await client.get(path)).json()["rows"]
    selected = {"selected": [rows[0]["id"]]}
    assert (await client.post(path, json=selected, headers=ACTOR)).status_code == 428
    headers = {**ACTOR, "If-Match": '"0"'}
    unknown = await client.post(path, json={"selected": ["f" * 32]}, headers=headers)
    assert unknown.status_code == 422
    saved = await _patch(
        client,
        case,
        draft,
        [{"op": "check", "opId": "mark", "itemId": _item(draft, "results")["itemId"]}],
    )
    assert saved.status_code == 200
    assert (await client.post(path, json=selected, headers=headers)).status_code == 412
    await _next(db_session, case)
    assert (await client.get(path)).status_code == 409
    assert (
        await client.post(path, json=selected, headers={**ACTOR, "If-Match": '"1"'})
    ).status_code == 409
    assert (await client.get(_url(case, "/reviews/current"))).json()["id"] == draft[
        "id"
    ]


@pytest.mark.parametrize("field", ["documentId", "factId", "page"])
async def test_unreadable_source_blocks_preview_and_write(
    client: AsyncClient,
    db_session: AsyncSession,
    field: str,
) -> None:
    case = await _ready(client, [record(), record()])
    draft = await _open(client, case)
    target = await _next(db_session, case)
    path = _path(case, draft)
    chosen = next(
        r["id"]
        for r in (await client.get(path)).json()["rows"]
        if r["sectionId"] == "results"
    )
    altered = deepcopy(target.sections)
    assert altered
    lab = next(s["items"] for s in altered if s["sectionId"] == "results")[0]
    lab["citations"][0][field] = 999 if field == "page" else "other-case-document"
    target.sections = altered
    await db_session.commit()
    res = await client.get(path)
    assert res.status_code == 409 and "other-case-document" not in res.text
    res = await client.post(
        path, json={"selected": [chosen]}, headers={**ACTOR, "If-Match": '"0"'}
    )
    assert res.status_code == 409
    assert (await client.get(_url(case, "/reviews/current"))).json()["id"] == draft[
        "id"
    ]


@pytest.mark.parametrize("source", ["valid", "missing"])
async def test_frozen_approval_and_reapproval_with_effective_source(
    client: AsyncClient,
    db_session: AsyncSession,
    source: str,
) -> None:
    case = await _ready(client, [record(), record()])
    original = await _open(client, case)
    one = await _approve(client, case, original["id"])
    assert one.status_code == 201
    frozen = (await client.get(_url(case, "/approvals/1"))).json()
    reopened = await client.post(
        _url(case, "/reviews"),
        json={"base": {"kind": "approval", "seq": 1}, "reopenReasonCode": "FIX"},
        headers=ACTOR,
    )
    assert reopened.status_code == 201
    draft = reopened.json()
    await _next(db_session, case, source=source)
    path = _path(case, draft)
    rows = (await client.get(path)).json()["rows"]
    chosen = next(r["id"] for r in rows if r["sectionId"] == "results")
    res = await client.post(
        path, json={"selected": [chosen]}, headers={**ACTOR, "If-Match": '"0"'}
    )
    assert res.status_code == 201, res.text
    current = (await client.get(_url(case, "/reviews/current"))).json()
    assert current["base"] == {"kind": "approval", "seq": 1}
    assert current["draftNo"] == 3 and current["scope"]["revisionNo"] == 2
    new = await db_session.scalar(
        select(ReviewDraft).where(ReviewDraft.public_id == current["id"])
    )
    assert new and new.reopen_reason_code == "FIX"
    after = (await client.get(_url(case, "/approvals/1"))).json()
    assert (
        frozen["sections"] == after["sections"] and frozen["hashes"] == after["hashes"]
    )
    check = await client.post(
        _url(case, f"/reviews/{current['id']}/approval-preview"), headers=ACTOR
    )
    assert check.status_code == 200
    if source == "missing":
        assert "SOURCE_UNVERIFIED" in [b["code"] for b in check.json()["blockers"]]
    else:
        two = await _approve(client, case, current["id"])
        assert two.status_code == 201 and two.json()["seq"] == 2


def test_ambiguous_or_different_originals_do_not_pair_similar_sentences() -> None:
    def line(i: str, page: int) -> dict[str, Any]:
        return {
            "itemId": i,
            "text": "동일한 합성 문장",
            "citations": [{"documentId": "doc", "page": page}],
        }

    old = [line("old", 1)]
    origins = {"old": review_comparison._origin(old[0])}
    assert not review_comparison._pairs(old, [line("new", 2)], origins, False)
    assert not review_comparison._pairs(
        old, [line("a", 1), line("b", 1)], origins, False
    )
    assert review_comparison._pairs(old, [line("a", 1)], origins, False) == {0: 0}


async def test_renamed_lab_matches_its_original_and_unresolved_flag_survives(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    case = await _ready(client, [record(), record()])
    draft = await _open(client, case)
    lab = _item(draft, "results")
    saved = await _patch(
        client,
        case,
        draft,
        [
            {
                "op": "replace",
                "opId": "local",
                "itemId": lab["itemId"],
                "fields": {"name": "임상 확인 검사명"},
                "reasonCode": "NAME_FIX",
            },
            {
                "op": "flag_source",
                "opId": "flag",
                "itemId": lab["itemId"],
                "citationIndex": 0,
            },
        ],
    )
    assert saved.status_code == 200, saved.text
    await _next(db_session, case)
    path = _path(case, draft)
    rows = (await client.get(path)).json()["rows"]
    lab_rows = [r for r in rows if r["sectionId"] == "results"]
    assert len(lab_rows) == 1
    row = lab_rows[0]
    assert row["current"]["fields"]["name"] == "임상 확인 검사명"
    assert row["new"]["fields"]["name"] == lab["fields"]["name"]
    blocked = await client.post(
        path, json={"selected": [row["id"]]}, headers={**ACTOR, "If-Match": '"1"'}
    )
    assert (
        blocked.status_code == 409
        and blocked.json()["error"]["code"] == "SOURCE_MISMATCH"
    )
    assert (await client.get(_url(case, "/reviews/current"))).json()["id"] == draft[
        "id"
    ]
