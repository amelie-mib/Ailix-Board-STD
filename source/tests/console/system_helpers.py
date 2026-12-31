"""묶음 10(05.03, 07.01 ~ 07.09) 시험이 함께 쓰는 합성 자료

서명 키 · 패키지 목록 · 백업 보고 · 외부 지원 계정은 모두 시험 안에서 만든 것이다.
"""

import base64
import hashlib
import json
from datetime import date, time
from typing import Any
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app import console_report
from app.config import settings
from app.models import database
from app.models.audit_events import AuditEvent
from app.models.local_account import LocalAccount
from app.services.console import signed
from tests.console.conftest import API, BROWSER, ORG, Freeze, login, make

VENDOR = API + "/vendor-accounts"
OPS = API + "/operations"


def install_key(monkeypatch: pytest.MonkeyPatch) -> Ed25519PrivateKey:
    """설치 때 넣는 배포 서명 공개키(합성)"""
    private = Ed25519PrivateKey.generate()
    raw = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    monkeypatch.setattr(
        settings, "mediup_release_public_key", base64.b64encode(raw).decode()
    )
    return private


def manifest(private: Ed25519PrivateKey, **over: Any) -> bytes:
    """서명한 패키지 목록(07.03)"""
    body = {
        "packageType": "APP",
        "version": "2.1.1",
        "schema": "062",
        "supports": ["2.1.0"],
        "schemaChange": False,
        "rollback": True,
        "minFreeBytes": 1,
        "changes": ["합성 변경 내역"],
        **over,
    }
    sig = base64.b64encode(private.sign(signed.canonical(body))).decode()
    return json.dumps(
        {"package": body, "signer": "MENINBLOX", "signature": sig}, ensure_ascii=False
    ).encode()


def file_body(raw: bytes, **over: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "requestId": str(uuid4()),
        "fileName": "mediup-2.1.1-manifest.json",
        "size": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "importApprovalRef": "IMP-2026-201",
        "content": base64.b64encode(raw).decode(),
    }
    data.update(over)
    return data


async def events(db: AsyncSession, prefix: str) -> list[dict[str, Any]]:
    rows = await db.scalars(select(AuditEvent).order_by(AuditEvent.id))
    return [
        dict(r.detail)
        for r in rows
        if r.detail and str(r.detail.get("event", "")).startswith(prefix)
    ]


async def admin(
    client: AsyncClient, db: AsyncSession, *extra: str, login_id: str = "sys01"
) -> LocalAccount:
    """시스템관리자. extra 는 02.04 ⑦ 추가 권한(restore, update_apply)"""
    row = await make(db, login_id, "박시스템", ops=["system_admin"], dept="의료정보팀")
    if extra:
        row.extra_permissions = list(extra)
        await db.commit()
    assert (await login(client, login_id)).status_code == 200
    return row


async def schema_at(db: AsyncSession, version: str = "062") -> None:
    """시험 DB 는 create_all 로 만들어 alembic_version 표가 없다. 운영과 같게 만든다"""
    await db.execute(
        text("CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(32))")
    )
    await db.execute(text("DELETE FROM alembic_version"))
    await db.execute(text("INSERT INTO alembic_version VALUES (:v)"), {"v": version})
    await db.commit()


async def report_backup(monkeypatch: pytest.MonkeyPatch, *argv: str) -> str:
    """백업 작업이 보내는 보고(python -m app.console_report backup ...)"""
    # client 고정물이 바꿔 둔 시험 DB 세션(같은 메모리 DB)
    monkeypatch.setattr(
        console_report, "async_session_maker", database.async_session_maker
    )
    args = console_report.parser().parse_args(["backup", *argv])
    return await console_report.report_backup(ORG, args)


def backup_argv(**over: str) -> list[str]:
    values = {
        "--request-id": str(uuid4()),
        "--result": "CREATED",
        "--scope": "DB,FILES,SETTINGS,AUDIT,CHAT",
        "--key-ref": "HSM-01/slot3",
        "--storage": "SEPARATE",
        "--size": "123456789",
        "--duration": "1500",
        **over,
    }
    out: list[str] = []
    for key, value in values.items():
        if value == "":
            continue
        out += [key, value]
    return out


async def report_ops(
    monkeypatch: pytest.MonkeyPatch,
    db: AsyncSession,
    ref: str,
    phase: str,
    state: str,
    *more: str,
) -> str:
    # client 고정물이 바꿔 둔 시험 DB 세션(같은 메모리 DB)
    monkeypatch.setattr(
        console_report, "async_session_maker", database.async_session_maker
    )
    args = console_report.parser().parse_args(
        ["ops", ref, "--phase", phase, "--state", state, *more]
    )
    out = await console_report.report_ops(ORG, args)
    # 설치 도구는 다른 연결로 보고한다. 시험 세션이 들고 있는 값을 버린다
    db.expire_all()
    return out


async def report_check(
    monkeypatch: pytest.MonkeyPatch,
    db: AsyncSession,
    ref: str,
    key: str,
    result: str = "PASSED",
) -> str:
    # client 고정물이 바꿔 둔 시험 DB 세션(같은 메모리 DB)
    monkeypatch.setattr(
        console_report, "async_session_maker", database.async_session_maker
    )
    args = console_report.parser().parse_args(
        ["check", ref, "--key", key, "--result", result]
    )
    out = await console_report.report_check(ORG, args)
    db.expire_all()
    return out


async def vendor_login(
    client: AsyncClient, db: AsyncSession, frozen: Freeze, day: date, menus: list[str]
) -> None:
    """08.06a 외부 지원 임시 계정으로 들어간다(요청 → 승인 → 로그인)"""
    frozen(day, time(8, 30))
    await make(db, "ops09", "이요청", ops=["operator"], dept="의료정보팀")
    sec = await make(db, "sec09", "한승인", ops=["security_officer"])
    assert (await login(client, "ops09")).status_code == 200
    made = await client.post(
        VENDOR,
        headers=BROWSER,
        json={
            "requestId": str(uuid4()),
            "ticketRef": "SUP-021",
            "affiliation": "AI 엔진사",
            "purpose": "설치 점검 지원",
            "allowedMenus": menus,
            "startsAt": f"{day.isoformat()}T09:00",
            "expiresAt": f"{day.isoformat()}T13:00",
            "approverRef": sec.subject,
        },
    )
    assert made.status_code == 201, made.text
    ref = made.json()["accountRef"]
    assert (await login(client, "sec09")).status_code == 200
    ok = await client.post(
        f"{VENDOR}/{ref}/approve", headers=BROWSER, json={"version": 1}
    )
    assert ok.status_code == 200, ok.text
    cred = ok.json()["credentials"]
    frozen(day, time(9, 30))
    assert (await login(client, cred["loginId"], cred["password"])).status_code == 200
