"""설정 버전과 변경 이력(ADM 03.07), 설정 충돌과 적용 실패(ADM 03.06)

정책 버전 행에는 바뀐 항목의 전후 값만 있다. 버전 n 의 설정은 지금 적용 중인 값에서
n 뒤의 변경을 거꾸로 되돌려 구한다. 복원은 바로 적용하지 않고 설정 초안을 만든 뒤
03.05 검증을 거친다(TEST-ADM-POL-07). 충돌은 자동으로 합치지 않는다(TEST-ADM-POL-05).
"""

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.console import HospitalPolicyState, HospitalPolicyVersion
from app.services.console import intake, policy, retention
from app.services.console import settings as store

Flat = dict[tuple[str, str], Any]


async def version_rows(db: AsyncSession, tenant: str) -> list[HospitalPolicyVersion]:
    rows = await db.scalars(
        select(HospitalPolicyVersion)
        .where(HospitalPolicyVersion.tenant == tenant)
        .order_by(HospitalPolicyVersion.version.desc())
    )
    return list(rows)


async def active_version(db: AsyncSession, tenant: str) -> int:
    state = await db.get(HospitalPolicyState, tenant)
    return state.active_version if state else 0


def flatten(area: str, value: dict[str, Any]) -> Flat:
    out: Flat = {}
    for key, item in value.items():
        for name, leaf in policy._flatten(key, item).items():
            out[(area, name)] = leaf
    return out


async def current(db: AsyncSession, tenant: str) -> Flat:
    out: Flat = {}
    for area in policy.AREAS:
        out.update(flatten(area, await policy.applied_value(db, tenant, area)))
    return out


async def snapshot(db: AsyncSession, tenant: str, version: int) -> Flat:
    """버전 `version` 을 적용한 직후의 값"""
    flat = await current(db, tenant)
    for row in await version_rows(db, tenant):
        if row.version <= version:
            break
        for change in row.changes or []:
            flat[(change["area"], change["key"])] = change["before"]
    return flat


def diff(base: Flat, target: Flat) -> list[dict[str, Any]]:
    out = []
    for area, key in sorted(
        set(base) | set(target), key=lambda k: (policy.AREAS.index(k[0]), k[1])
    ):
        before, after = base.get((area, key)), target.get((area, key))
        if before != after:
            out.append({"area": area, "key": key, "before": before, "after": after})
    return out


def assign(value: dict[str, Any], key: str, leaf: Any) -> None:
    head, _, rest = key.partition(".")
    if rest and head in policy.NESTED:
        inner = value.get(head)
        if not isinstance(inner, dict):
            inner = {}
            value[head] = inner
        inner[rest] = leaf
    else:
        value[key] = leaf


def restore_state(rows: list[HospitalPolicyVersion], version: int, active: int) -> str:
    """복원: 가능(POSSIBLE) / 확인 필요(CHECK, 자료 영향) / 불가(CURRENT, 지금 버전)"""
    if version >= active:
        return "CURRENT"
    later = [r for r in rows if r.version > version]
    if any(c["area"] == retention.AREA for r in later for c in r.changes or []):
        # 그사이 보존 기간이 바뀌어 이미 파기한 자료가 있을 수 있다(되돌릴 수 없음)
        return "CHECK"
    return "POSSIBLE"


async def restore_values(
    db: AsyncSession, tenant: str, version: int
) -> dict[str, dict[str, Any]]:
    """버전 `version` 으로 돌아가려면 바꿔야 하는 영역과 그 영역의 값"""
    target = await snapshot(db, tenant, version)
    now = await current(db, tenant)
    out: dict[str, dict[str, Any]] = {}
    for (area, key), leaf in target.items():
        if now.get((area, key)) == leaf:
            continue
        if area not in out:
            out[area] = await policy.applied_value(db, tenant, area)
        assign(out[area], key, leaf)
    return out


async def overlap(
    db: AsyncSession, tenant: str, base: int, drafts: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[HospitalPolicyVersion]]:
    """설정 초안의 변경 항목 중 base 뒤에 다른 적용이 바꾼 항목(Q-75 보완 ⑤)"""
    later = [r for r in await version_rows(db, tenant) if r.version > base]
    touched: dict[tuple[str, str], HospitalPolicyVersion] = {}
    for row in reversed(later):
        for change in row.changes or []:
            touched[(change["area"], change["key"])] = row
    found = []
    for change in drafts:
        hit = touched.get((change["area"], change["key"]))
        if hit is None:
            continue
        row = hit
        theirs = next(
            c
            for c in row.changes
            if (c["area"], c["key"]) == (change["area"], change["key"])
        )
        found.append(
            {
                "area": change["area"],
                "key": change["key"],
                "base": theirs["before"],
                "current": change["before"],
                "mine": change["after"],
                "version": policy.version_label(row.version),
            }
        )
    return found, later


def applied_mine(
    rows: list[HospitalPolicyVersion], actor_ref: str
) -> list[dict[str, Any]]:
    """내가 저장한 설정 초안이 다른 관리자의 적용으로 들어간 항목(Q-75 보완 ②)"""
    out = []
    for row in rows:
        mine = {
            t["area"]
            for t in row.targets or []
            if t.get("savedBy") == actor_ref and row.applied_by != actor_ref
        }
        for change in row.changes or []:
            if change["area"] in mine:
                out.append(
                    {
                        "area": change["area"],
                        "key": change["key"],
                        "after": change["after"],
                        "version": policy.version_label(row.version),
                        "appliedBy": row.applied_by,
                    }
                )
    return out


async def save_restore(
    db: AsyncSession,
    tenant: str,
    values: dict[str, dict[str, Any]],
    actor_ref: str,
    request_id: str,
) -> None:
    for area in sorted(values, key=policy.AREAS.index):
        applied = await store.applied_row(db, tenant, area)
        value = values[area]
        if area == store.INTAKE:
            value = await intake.restored(db, tenant, value)
        await store.save_draft(
            db,
            tenant,
            area,
            value,
            store.version_of(applied, None),
            actor_ref,
            request_id,
        )
    if store.INTAKE in values:
        await intake.clean_credentials(db, tenant)
