"""06.01 기록의 시간 순 보기(04.07 안의 상태)

날짜와 사건은 v2.0 시간 순 추출(app.services.mediup.timeline)에서 온다.
AI 결과에 사건 목록(API-CLN-RESULT events)이 아직 없어 추출 값 한 줄을 사건 하나로
쓴다. 검사 값은 같은 날 같은 문서끼리 한 사건으로 묶고 값 · 단위를 원문 그대로
싣는다(문장으로 바꾸지 않음).

날짜: 사건일이 있으면 사건일, 없으면 작성일('작성일 기준'). 날짜 묶음에 하나도
놓이지 않은 문서는 '날짜 찾지 못함' 묶음에 문서 수로만 센다. 단위가 다른 같은
검사는 잇지 않고 가장 최근 값을 뺀 나머지에 단위 안내를 붙인다(K-40).
대조할 수 없으면(이름이 없음) 붙이지 않는다.
"""

import re
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.clinician import summary
from app.services.mediup import doc_types, status
from app.services.mediup import timeline as extracted

LAB = "lab"
# 사건의 기록 유형(06.01 ③): 검사 값은 어느 문서에 있든 검사 기록(lab),
# 그 밖은 문서 유형 값(doc_types 한 곳, 12-15 PO)
_PUNCT = re.compile(r"[\s\-_().,/·]+")


def _name_key(name: str) -> str:
    """검사 항목 이름 정규화(대소문자 · 띄어쓰기 · 구두점 무시)"""
    return _PUNCT.sub("", name).lower()


def _unit_key(unit: str | None) -> str:
    return (unit or "").strip().lower()


def _mark_units(events: list[dict[str, Any]]) -> None:
    """⑫ 같은 검사가 둘 이상 문서에 다른 단위로 있으면 최근 값을 뺀 나머지에 안내"""
    seen: dict[str, list[tuple[str, str, dict[str, Any]]]] = {}
    for event in events:
        for value in event.get("values") or []:
            key = _name_key(value["name"])
            if key:
                seen.setdefault(key, []).append((event["date"], event["docRef"], value))
    for found in seen.values():
        if len({doc for _, doc, _ in found}) < 2:
            continue
        if len({_unit_key(v["unit"]) for _, _, v in found}) < 2:
            continue
        found.sort(key=lambda item: item[0], reverse=True)
        for _, _, value in found[1:]:
            value["unitNote"] = True


async def view(db: AsyncSession, snapshot: status.Snapshot) -> dict[str, Any]:
    rows = (await extracted.view(db, snapshot))["items"]
    docs = summary.document_rows(snapshot)
    events: list[dict[str, Any]] = []
    labs: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        day = row["date"]
        if day is None:
            continue
        doc = row["documentId"]
        if row.get("testName"):
            if row.get("value") in (None, ""):
                continue
            value = {
                "name": row["testName"],
                "value": str(row["value"]),
                "unit": row.get("unit") or None,
                "unitNote": False,
            }
            event = labs.get((day, doc))
            if event is None:
                event = {
                    "date": day,
                    "dateKind": row["dateKind"],
                    "kind": LAB,
                    "docRef": doc,
                    "page": row["page"],
                    "text": None,
                    "values": [],
                }
                labs[(day, doc)] = event
                events.append(event)
            event["values"].append(value)
            if event["page"] is None:
                event["page"] = row["page"]
            continue
        text = (row.get("text") or "").strip()
        if not text:
            continue
        events.append(
            {
                "date": day,
                "dateKind": row["dateKind"],
                "kind": doc_types.canonical(row.get("documentType")),
                "docRef": doc,
                "page": row["page"],
                "text": text,
                "values": None,
            }
        )
    _mark_units(events)
    events.sort(key=lambda event: event["date"], reverse=True)
    groups: list[dict[str, Any]] = []
    for event in events:
        if not groups or groups[-1]["date"] != event["date"]:
            groups.append({"date": event["date"], "events": []})
        groups[-1]["events"].append(event)
    placed = {event["docRef"] for event in events}
    included = [d for d in docs if d["status"] == "done" and d["openable"]]
    return {
        "groups": groups,
        # ⑥ 날짜 묶음에 하나도 놓이지 않은 요약 반영 문서
        "undated": [d["docRef"] for d in included if d["docRef"] not in placed],
        # 요약에 반영하지 않은 문서 수(SCR-CFG-021 기준 표시)
        "excluded": sum(1 for d in docs if d["status"] != "done"),
        "documents": summary.finished_documents(snapshot),
    }
