"""운영콘솔 진료과와 담당의 폴더 API (ADM 03.09a). 실제 경로는 docs/api-map.md

시스템관리자는 폴더를 다시 만들고 점검한다. 계정관리자는 진료과 기본 담당을 정하고
진료과를 더하거나 이름을 바꾼다(Q-62). 운영 역할은 모두 조회한다(Q-24).
기본 담당은 설정 초안을 거치지 않고 바로 적용한다.
"""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select

from app.config import settings
from app.dependencies.console import ConsoleActor, require_roles
from app.exceptions import AppException
from app.models.account_control import AccountControl
from app.models.console import IntakeDepartment, ScanFolder
from app.models.local_account import LocalAccount
from app.routers.console_accounts import DB, Line, invalid, reply
from app.services import clock
from app.services.console import accounts, folders, intake, roles

router = APIRouter(prefix="/api/v1/console/folders", include_in_schema=False)
Reader = Annotated[ConsoleActor, Depends(require_roles(*roles.OPS_ROLES))]
System = Annotated[ConsoleActor, Depends(require_roles(roles.SYSTEM))]
Accounts = Annotated[ConsoleActor, Depends(require_roles(roles.ACCOUNTS))]
DeptName = Annotated[Line, StringConstraints(min_length=1, max_length=80)]
Filter = Literal["all", "FAILED", "INACTIVE", "RENAMED"]


def who(actor: ConsoleActor) -> tuple[str, str]:
    return actor.login, actor.ref


def can(actor: ConsoleActor) -> dict[str, bool]:
    return {
        "assign": roles.ACCOUNTS in actor.roles,
        "folders": roles.SYSTEM in actor.roles,
        "depts": roles.ACCOUNTS in actor.roles,
    }


def account_status(
    row: LocalAccount, control: AccountControl | None, now: datetime
) -> str:
    state = accounts.status(row, control, now)
    return "suspended" if state == accounts.SUSPENDED else "active"


async def view(
    db: DB,
    actor: ConsoleActor,
    source_ref: str | None = None,
    dept: str | None = None,
    q: str | None = None,
    status: Filter = "all",
) -> dict[str, object]:
    config = await intake.applied(db, actor.tenant)
    live = config.active_sources()
    found = await intake.statuses(db, actor.tenant)
    sources = [{"sourceRef": s.ref, "name": s.name} for s in live]
    source = next((s for s in live if s.ref == source_ref), live[0] if live else None)
    now = clock.now()
    people = [
        r
        for r in await db.scalars(
            select(LocalAccount)
            .where(LocalAccount.tenant == actor.tenant)
            .order_by(LocalAccount.display, LocalAccount.login)
        )
    ]
    doctors = folders.clinicians(people)
    controls = await accounts.controls(db, actor.tenant)
    by_subject = {r.subject: r for r in doctors}
    table = await folders.dept_rows(db, actor.tenant)
    rows = (
        [
            f
            for f in await folders.folder_rows(db, actor.tenant)
            if f.source_ref == source.ref and f.subject in by_subject
        ]
        if source
        else []
    )
    has_folder = {f.subject for f in rows}
    term = (q or "").strip().casefold()

    def item(f: ScanFolder) -> dict[str, object]:
        person = by_subject[f.subject]
        return {
            "folderRef": f.id,
            "userRef": person.subject,
            "folderName": f.folder_name,
            "dept": f.dept,
            "accountStatus": account_status(
                person, controls.get(accounts.reference(person)), now
            ),
            "status": f.status,
            "lastIntakeAt": intake.stamp(f.last_intake_at),
            "failReason": f.fail_reason,
        }

    def matches(f: ScanFolder) -> bool:
        person = by_subject[f.subject]
        if term and term not in person.display.casefold() and term not in person.login:
            return False
        return not dept or f.dept == dept

    picked = [f for f in rows if matches(f)]
    counts = {
        "all": len(picked),
        "FAILED": sum(1 for f in picked if f.status == folders.FAILED),
        "INACTIVE": sum(1 for f in picked if f.status == folders.INACTIVE),
        "RENAMED": sum(1 for f in picked if f.status == folders.RENAMED),
    }
    if status != "all":
        picked = [f for f in picked if f.status == status]
    names = sorted({r.department for r in doctors if r.department} | set(table))
    members: dict[str, list[LocalAccount]] = {}
    for person in doctors:
        if person.department:
            members.setdefault(person.department, []).append(person)
    usable = {
        name: [
            p
            for p in members.get(name, [])
            if account_status(p, controls.get(accounts.reference(p)), now) == "active"
        ]
        for name in names
    }
    named = {accounts.reference(p): p.display for p in doctors}
    filtered = bool(term or status != "all")
    shown_depts = [
        n
        for n in names
        if (not dept or n == dept)
        and (not filtered or any(f.dept == n for f in picked))
    ]
    order = {n: i for i, n in enumerate(names)}
    picked.sort(
        key=lambda f: (
            order.get(f.dept, len(order)),
            by_subject[f.subject].display,
            by_subject[f.subject].login,
        )
    )
    status_row = found.get(source.ref) if source else None
    failed = sum(1 for f in rows if f.status == folders.FAILED)
    inactive = sum(1 for f in rows if f.status == folders.INACTIVE)
    attention = sum(
        1
        for f in rows
        if f.status
        in (folders.FAILED, folders.INACTIVE, folders.RENAMED, folders.UNREACHABLE)
    )
    allowed = can(actor)
    return {
        "auto": config.auto,
        "sources": sources,
        "sourceRef": source.ref if source else None,
        "sourceStatus": status_row.status if status_row else None,
        "checkedAt": intake.stamp(status_row.checked_at if status_row else None),
        "summary": {
            "depts": len(names),
            "sources": len(live),
            "folders": sum(1 for f in rows if f.status != folders.FAILED),
            "clinicians": len(doctors),
            "attention": attention,
            "failed": failed,
            "inactive": inactive,
        },
        "counts": counts,
        "departments": names,
        "depts": [
            {
                "dept": n,
                "doctorCount": len(members.get(n, [])),
                "defaultAssigneeRef": table[n].default_assignee if n in table else None,
                "defaultAssigneeName": named.get(table[n].default_assignee or "")
                if n in table
                else None,
                "version": table[n].version if n in table else 0,
                "renamable": n in table and not folders.fixed(n),
                "candidates": [
                    {
                        "ref": accounts.reference(p),
                        "name": p.display,
                        "loginId": p.login,
                    }
                    for p in usable[n]
                ]
                if allowed["assign"]
                else [],
            }
            for n in shown_depts
        ],
        "folders": [item(f) for f in picked],
        "missing": sum(1 for r in doctors if r.subject not in has_folder),
        "can": allowed,
    }


@router.get("")
async def list_folders(
    actor: Reader,
    db: DB,
    sourceRef: Annotated[str | None, Query(max_length=64)] = None,
    dept: Annotated[str | None, Query(max_length=80)] = None,
    q: Annotated[str | None, Query(max_length=80)] = None,
    status: Filter = "all",
) -> object:
    """API-ADM-FOLDER-01. 검색어 원문은 남기지 않는다"""
    return reply(await view(db, actor, sourceRef, dept, q, status))


class Recreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requestId: UUID


@router.post("/{folder_ref}/recreate")
async def recreate(
    folder_ref: Annotated[str, Field(max_length=36)],
    body: Recreate,
    actor: System,
    db: DB,
) -> object:
    """API-ADM-FOLDER-02. '만들지 못함' 줄만 다시 만든다"""
    found = await db.get(ScanFolder, folder_ref)
    if found is None or found.tenant != actor.tenant:
        raise AppException("FOLDER_NOT_FOUND", "폴더를 찾지 못했습니다.", 404)
    person = await db.scalar(
        select(LocalAccount).where(
            LocalAccount.tenant == actor.tenant, LocalAccount.subject == found.subject
        )
    )
    config = await intake.applied(db, actor.tenant)
    source = next(
        (s for s in config.active_sources() if s.ref == found.source_ref), None
    )
    if person is None or source is None:
        raise AppException("FOLDER_NOT_FOUND", "폴더를 찾지 못했습니다.", 404)
    if found.status == folders.CREATED:
        # 같은 요청을 다시 보냈거나 이미 만들어졌다
        return reply({"folder": found.id, "result": folders.CREATED, "errorRef": None})
    if found.status != folders.FAILED:
        raise AppException(
            "FOLDER_STATE_CHANGED",
            "폴더 상태가 바뀌었습니다. 화면을 다시 불러와 주세요.",
            409,
        )
    controls = await accounts.controls(db, actor.tenant)
    async with intake.opened(db, actor.tenant, [source]) as stores:
        result = await folders.sync_account(
            db,
            person,
            controls.get(accounts.reference(person)),
            source,
            stores[source.ref],
            found,
            who(actor),
            retry=True,
        )
    made = result.made if result else None
    await db.commit()
    outcome = (
        folders.INVALID_CHARS
        if made and made.reason == folders.INVALID_CHARS
        else found.status
    )
    return reply(
        {
            "folder": found.id,
            "result": outcome,
            "path": folders.relative(found.dept, found.folder_name),
            "errorRef": made.error_ref if made else None,
        }
    )


class Assignee(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dept: DeptName
    assigneeRef: Annotated[str, StringConstraints(max_length=140)] | None
    expectedVersion: int = Field(ge=0)


def stale() -> AppException:
    return AppException(
        "VERSION_CONFLICT",
        "다른 사용자가 먼저 바꿨습니다. 화면을 다시 불러와 주세요.",
        409,
    )


async def known(db: DB, actor: ConsoleActor, name: str) -> bool:
    if name in await folders.dept_names(db, actor.tenant):
        return True
    return bool(
        await db.scalar(
            select(LocalAccount.subject)
            .where(
                LocalAccount.tenant == actor.tenant,
                LocalAccount.role == "clinician",
                LocalAccount.department == name,
            )
            .limit(1)
        )
    )


@router.put("/default-assignee")
async def set_default(body: Assignee, actor: Accounts, db: DB) -> object:
    """API-ADM-FOLDER-03. 바로 적용한다. 정하지 않음은 assigneeRef null"""
    if not await known(db, actor, body.dept):
        raise invalid("DEPT_UNKNOWN", "진료과를 목록에서 골라 주세요.", "dept")
    row = await db.get(IntakeDepartment, (actor.tenant, body.dept))
    if (row.version if row else 0) != body.expectedVersion:
        raise stale()
    if body.assigneeRef is not None:
        now = clock.now()
        controls = await accounts.controls(db, actor.tenant)
        people = await db.scalars(
            select(LocalAccount).where(
                LocalAccount.tenant == actor.tenant,
                LocalAccount.role == "clinician",
                LocalAccount.department == body.dept,
            )
        )
        match = next(
            (
                p
                for p in people
                if accounts.reference(p) == body.assigneeRef
                and account_status(p, controls.get(body.assigneeRef), now) == "active"
            ),
            None,
        )
        if match is None:
            raise invalid(
                "ASSIGNEE_INVALID",
                "그 진료과의 사용 중 의료진을 골라 주세요.",
                "assigneeRef",
            )
    now = clock.now()
    if row is None:
        row = IntakeDepartment(
            tenant=actor.tenant,
            name=body.dept,
            default_assignee=None,
            version=0,
            created_at=now,
            actor=actor.ref,
        )
        db.add(row)
    before = row.default_assignee
    row.default_assignee = body.assigneeRef
    row.version += 1
    folders.audit(
        db,
        who(actor),
        body.dept,
        "DEPT_DEFAULT_ASSIGNEE_SET",
        dept=body.dept,
        before=before,
        after=body.assigneeRef,
    )
    await db.commit()
    return reply({"dept": body.dept, "version": row.version})


class NewDept(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: DeptName
    requestId: UUID


def check_name(name: str) -> None:
    if not folders.dept_usable(name):
        raise invalid(
            "DEPT_NAME",
            "진료과 이름에 폴더 이름으로 쓸 수 없는 글자가 있습니다.",
            "name",
        )


@router.post("/departments")
async def add_dept(body: NewDept, actor: Accounts, db: DB) -> object:
    """진료과 추가(⑨). 계정 소속 선택 목록(02.05)과 같은 원본"""
    name = body.name.strip()
    check_name(name)
    row = await db.get(IntakeDepartment, (actor.tenant, name))
    if (
        row is not None
        or name in settings_departments()
        or await known(db, actor, name)
    ):
        raise AppException("DEPT_EXISTS", "이미 있는 진료과입니다.", 409)
    db.add(
        IntakeDepartment(
            tenant=actor.tenant,
            name=name,
            default_assignee=None,
            version=0,
            created_at=clock.now(),
            actor=actor.ref,
        )
    )
    folders.audit(
        db, who(actor), name, "DEPT_CREATED", dept=name, requestId=str(body.requestId)
    )
    await folders.make_dept_folders(db, actor.tenant, name)
    await db.commit()
    return reply({"dept": name, "version": 0}, 201)


def settings_departments() -> list[str]:
    return list(settings.mediup_console_departments)


class Rename(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: DeptName
    newName: DeptName
    expectedVersion: int = Field(ge=0)


@router.put("/departments")
async def rename_dept(body: Rename, actor: Accounts, db: DB) -> object:
    """진료과 이름 바꾸기(⑤ 줄 메뉴). 소속 계정과 폴더가 함께 옮겨 간다"""
    new = body.newName.strip()
    check_name(new)
    row = await db.get(IntakeDepartment, (actor.tenant, body.name))
    if row is None or folders.fixed(body.name):
        raise invalid(
            "DEPT_FIXED", "설치 때 정한 진료과는 이름을 바꿀 수 없습니다.", "name"
        )
    if row.version != body.expectedVersion:
        raise stale()
    if new == body.name:
        raise invalid("NO_CHANGE", "바뀐 내용이 없습니다.", "newName")
    if new in settings_departments() or await known(db, actor, new):
        raise AppException("DEPT_EXISTS", "이미 있는 진료과입니다.", 409)
    moved = list(
        await db.scalars(
            select(LocalAccount).where(
                LocalAccount.tenant == actor.tenant,
                LocalAccount.department == body.name,
            )
        )
    )
    for person in moved:
        person.department = new
        person.version += 1
    keep = (row.default_assignee, row.version + 1, row.created_at, row.actor)
    await db.delete(row)
    await db.flush()
    db.add(
        IntakeDepartment(
            tenant=actor.tenant,
            name=new,
            default_assignee=keep[0],
            version=keep[1],
            created_at=keep[2],
            actor=keep[3],
        )
    )
    folders.audit(
        db,
        who(actor),
        new,
        "DEPT_RENAMED",
        before=body.name,
        after=new,
        accounts=len(moved),
    )
    await db.flush()
    await folders.make_dept_folders(db, actor.tenant, new)
    await folders.sync(db, actor.tenant, who(actor), only=[p.subject for p in moved])
    await db.commit()
    return reply({"dept": new, "version": keep[1]})


@router.post("/check")
async def check_all(actor: System, db: DB) -> object:
    """API-ADM-FOLDER-04. 모든 폴더를 한 번 다시 점검한다"""
    await folders.sync(db, actor.tenant, who(actor), verify=True)
    await db.commit()
    return reply(await view(db, actor))
