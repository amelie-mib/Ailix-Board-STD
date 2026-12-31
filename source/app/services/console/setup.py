"""설치와 운영 준비 점검 (ADM 07.06)

현장 확인 뒤 항목마다 상태를 적는다. 인터넷 없이 점검과 기록이 된다(TEST-ADM-SETUP-01).
모든 필수 항목이 확인 완료(또는 해당 없음)가 되기 전에는 '운영 준비 완료'를
보이지 않는다.
[점검 결과 기록]은 지금 상태를 08.01 '설치 점검' 기록으로 남긴다(⑮).
"""

from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.console import SetupChecklist

# 항목: 확인 필요 / 확인 완료 / 해당 없음(연계 미사용) / 문제 있음(조치 필요)
CHECK, DONE, NA, PROBLEM = "CHECK", "DONE", "NA", "PROBLEM"
STATES = (CHECK, DONE, NA, PROBLEM)


@dataclass(frozen=True)
class Item:
    key: str
    mark: str  # 와이어 표식 번호
    group: str  # 요약 타일 ②(SERVER) ③(NETWORK) ④(OPERATION)
    na: bool = False  # '해당 없음'을 고를 수 있는지(연계 미사용)


ITEMS = (
    Item("equipment", "⑤", "SERVER"),
    Item("accounts", "⑥", "OPERATION"),
    Item("license", "⑦", "NETWORK"),
    Item("procedures", "⑧", "OPERATION"),
    Item("outbound", "⑨", "NETWORK"),
    Item("roster", "⑩", "OPERATION"),
    Item("credentials", "⑪", "OPERATION"),
    Item("restart", "⑫", "SERVER"),
    Item("retention", "⑬", "OPERATION"),
    Item("folder_access", "⑯", "NETWORK", na=True),
    # 병원 공유 폴더(SMB)로 바로 접속하는 받는 곳(12-21 PO)
    Item("folder_ntlm", "⑯-1", "NETWORK", na=True),
    Item("folder_encryption", "⑯-2", "NETWORK", na=True),
    Item("folder_account", "⑯-3", "NETWORK", na=True),
    Item("folder_lockout", "⑯-4", "NETWORK", na=True),
    Item("folder_count", "⑰", "OPERATION", na=True),
    Item("pilot", "⑱", "OPERATION"),
    Item("dual_console", "⑲", "OPERATION", na=True),
    Item("engine_limit", "⑳", "SERVER"),
    # ⑳-1 엔진 사본 정리 확인(필수, H-11). 점검 실행 결과로만 확인 완료
    Item("engine_cleanup", "⑳-1", "SERVER"),
)
KEYS = tuple(i.key for i in ITEMS)
BY_KEY = {i.key: i for i in ITEMS}
GROUPS = ("SERVER", "NETWORK", "OPERATION")
RETENTION_REASON = (
    "데이터 종류별 보존 기간이 입력되지 않았습니다. "
    "입력하거나 미설정 사유를 기록해야 운영 개시를 확인할 수 있습니다."
)
LOCKOUT_REASON = "병원의 계정 잠금 기준을 적어 주세요."
OUTBOUND_FOUND = (
    "승인되지 않은 외부 통신이 확인되었습니다. "
    "원인을 조치하기 전까지 운영 개시를 보류하세요."
)
RECORDED = "점검 결과를 기술 지원과 장애 기록에 남겼습니다."
MAX_CERTS = 10


async def sheet(db: AsyncSession, tenant: str) -> SetupChecklist:
    """점검표. 없으면 저장하지 않은 빈 표(모두 확인 필요)"""
    row = await db.get(SetupChecklist, tenant)
    if row is None:
        return SetupChecklist(tenant=tenant, items={}, certificates=[], version=0)
    return row


def item_state(row: SetupChecklist, key: str) -> dict[str, Any]:
    found = dict((row.items or {}).get(key) or {})
    found.setdefault("state", CHECK)
    return found


def group_state(row: SetupChecklist, group: str) -> str:
    states = [item_state(row, i.key)["state"] for i in ITEMS if i.group == group]
    if PROBLEM in states:
        return PROBLEM
    if CHECK in states:
        return CHECK
    return DONE


def ready(row: SetupChecklist) -> bool:
    """모든 필수 항목 확인 완료 전에는 '운영 준비 완료'가 아니다"""
    return all(item_state(row, k)["state"] in (DONE, NA) for k in KEYS)


def remaining(row: SetupChecklist) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {CHECK: [], PROBLEM: []}
    for key in KEYS:
        state = item_state(row, key)["state"]
        if state in out:
            out[state].append(key)
    return out


def snapshot(row: SetupChecklist) -> list[dict[str, Any]]:
    """08.01 설치 점검 기록에 남기는 항목별 상태(확인자와 소속, 확인일, 증빙 참조)"""
    out = []
    for item in ITEMS:
        found = item_state(row, item.key)
        out.append(
            {
                "key": item.key,
                "state": found["state"],
                "owner": found.get("owner"),
                "checkedOn": found.get("checkedOn"),
                "evidenceRef": found.get("evidenceRef"),
            }
        )
    return out
