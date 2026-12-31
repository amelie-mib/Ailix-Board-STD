"""ADM 05.03 라이선스와 시간 동기화

TEST-ADM-LIC-01: 미확인과 유효를 구분하고 잘못된 파일은 적용하지 않는다.
TEST-ADM-LIC-02: 엔진 라이선스가 만료(valid false)면 새 접수 제한이 켜져 의료진 접수는
409 INTAKE_LIMITED, 기존 기록은 볼 수 있고, valid true 가 되면 다음 조회에서 풀린다.
06.01 · 08.03 연결(시계 불일치)도 본다.
서명 키 · 라이선스 파일 · 엔진 응답은 모두 합성이다.
"""

import base64
import hashlib
import json
from datetime import date, time, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.audit_events import AuditEvent
from app.services.console import intake_limit, licenses, signed
from tests.clinician.cases_helpers import CASES, V2, person, signed_in
from tests.console.conftest import API, BROWSER, ORG, Freeze, login, make

LICENSE = API + "/license"


@pytest.fixture
def key(monkeypatch: pytest.MonkeyPatch) -> Ed25519PrivateKey:
    private = Ed25519PrivateKey.generate()
    raw = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    monkeypatch.setattr(
        settings, "mediup_release_public_key", base64.b64encode(raw).decode()
    )
    return private


def license_file(private: Ed25519PrivateKey, **over: Any) -> bytes:
    body = {
        "product": "MediUp",
        "edition": "표준",
        "version": "2.1",
        "features": ["summary", "qa"],
        "issuedOn": "2026-11-10",
        "expiresOn": "2027-11-10",
        **over,
    }
    sig = base64.b64encode(private.sign(signed.canonical(body))).decode()
    return json.dumps(
        {"license": body, "signer": "MENINBLOX", "signature": sig}, ensure_ascii=False
    ).encode()


def verify_body(raw: bytes, **over: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "requestId": str(uuid4()),
        "fileName": "mediup-license-2027.json",
        "size": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "importApprovalRef": "IMP-2026-118",
        "content": base64.b64encode(raw).decode(),
    }
    data.update(over)
    return data


def engine(payload: dict[str, Any] | None, status: int = 200) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == licenses.STATUS_PATH
        assert "authorization" not in request.headers
        if payload is None:
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(status, json=payload)

    return httpx.MockTransport(handle)


async def names(db: AsyncSession, prefix: str) -> list[str]:
    rows = await db.scalars(select(AuditEvent).order_by(AuditEvent.id))
    return [
        str(r.detail["event"])
        for r in rows
        if r.detail and str(r.detail.get("event", "")).startswith(prefix)
    ]


async def test_unknown_and_valid_are_distinct_and_a_bad_file_is_not_applied(
    client: AsyncClient,
    db_session: AsyncSession,
    key: Ed25519PrivateKey,
    frozen: Freeze,
) -> None:
    """TEST-ADM-LIC-01"""
    frozen(date(2026, 12, 14), time(10, 0))
    await make(db_session, "sys01", "박시스템", ops=["system_admin"])
    assert (await login(client, "sys01")).status_code == 200
    first = (await client.get(LICENSE, headers=BROWSER)).json()
    # 적용한 파일도, 엔진 조회 결과도 없으면 '확인 불가'(유효로 그리지 않는다)
    assert first["product"] == {"status": "UNKNOWN", "applied": False}
    assert first["engine"]["status"] == "UNKNOWN"
    assert first["timeSync"]["status"] == "UNKNOWN"
    assert first["install"]["engineMaxFileSizeMB"] >= 1

    good = license_file(key)
    # 서명은 맞지만 내용을 바꾼 파일(만료일 연장)
    forged = good.replace(b"2027-11-10", b"2099-11-10")
    res = await client.post(
        LICENSE + "/verify", headers=BROWSER, json=verify_body(forged)
    )
    assert res.status_code == 422, res.text
    err = res.json()["error"]
    assert err["code"] == "LICENSE_VERIFY_FAILED"
    assert err["message"] == licenses.VERIFY_FAILED_TEXT
    assert err["details"]["reason"] == "SIGNATURE"
    # 해시가 맞지 않는 파일(선택 뒤 바뀐 파일)도 막는다
    other = verify_body(good, sha256="0" * 64)
    res = await client.post(LICENSE + "/verify", headers=BROWSER, json=other)
    assert res.status_code == 422 and res.json()["error"]["details"]["reason"] == "HASH"
    still = (await client.get(LICENSE, headers=BROWSER)).json()
    assert still["product"]["status"] == "UNKNOWN"
    assert [f["result"] for f in still["files"]] == ["FAILED", "FAILED"]

    once = verify_body(good)
    res = await client.post(LICENSE + "/verify", headers=BROWSER, json=once)
    assert res.status_code == 200, res.text
    product = res.json()["product"]
    assert product["status"] == "VALID" and product["expiresOn"] == "2027-11-10"
    assert product["daysLeft"] == (date(2027, 11, 10) - date(2026, 12, 14)).days
    # 같은 requestId 는 다시 검증하지 않는다
    again = await client.post(LICENSE + "/verify", headers=BROWSER, json=once)
    assert again.status_code == 200
    assert len(again.json()["files"]) == 3
    assert await names(db_session, "EVT-LIC-") == [
        "EVT-LIC-VERIFY",
        "EVT-LIC-VERIFY-FAILED",
        "EVT-LIC-VERIFY",
        "EVT-LIC-VERIFY-FAILED",
        "EVT-LIC-VERIFY",
        "EVT-LIC-APPLY",
    ]
    rows = await db_session.scalars(select(AuditEvent))
    for row in rows:
        assert once["content"] not in json.dumps(row.detail, ensure_ascii=False)


async def test_a_license_cannot_be_verified_without_the_install_key(
    client: AsyncClient, db_session: AsyncSession, frozen: Freeze
) -> None:
    """공개 키가 없으면 서명을 확인할 수 없어 적용하지 않는다(Q-260)"""
    frozen(date(2026, 12, 14), time(10, 0))
    await make(db_session, "sys01", "박시스템", ops=["system_admin"])
    await login(client, "sys01")
    raw = license_file(Ed25519PrivateKey.generate())
    res = await client.post(LICENSE + "/verify", headers=BROWSER, json=verify_body(raw))
    assert res.status_code == 422
    assert res.json()["error"]["details"]["reason"] == "NO_KEY"


async def test_an_expired_engine_license_limits_new_intake_until_it_is_valid(
    client: AsyncClient, db_session: AsyncSession, frozen: Freeze
) -> None:
    """TEST-ADM-LIC-02"""
    frozen(date(2026, 12, 14), time(10, 0))
    await person(db_session, "doc01", "김의료")
    h = await signed_in(client, "doc01")
    expired = {
        "status": "EXPIRED",
        "valid": False,
        "version": "1.4.2",
        "expirationDate": "2026-12-13",
        "registeredDate": "2025-12-13",
    }
    await licenses.poll(db_session, ORG, force=True, transport=engine(expired))
    found = await intake_limit.status(db_session, ORG)
    assert found.reason == intake_limit.LICENSE_EXPIRED
    setup = (await client.get(HOST_INTAKE + "/setup", headers=h)).json()
    assert setup["newIntake"]["reason"] == "LICENSE_EXPIRED"
    res = await client.post(
        V2,
        json={"uploads": [{"uploadKey": "k0"}]},
        headers={**h, "Idempotency-Key": "license-1"},
    )
    assert res.status_code == 409
    assert res.json()["error"]["code"] == "INTAKE_LIMITED"
    # 기존 기록은 볼 수 있다
    assert (await client.get(CASES, headers=h)).status_code == 200

    # 조회가 실패하면 지금 제한을 그대로 둔다
    await licenses.poll(db_session, ORG, force=True, transport=engine(None))
    assert (await intake_limit.status(db_session, ORG)).reason == "LICENSE_EXPIRED"

    renewed = {
        **expired,
        "status": "ACTIVE",
        "valid": True,
        "expirationDate": "2027-12-13",
    }
    await licenses.poll(db_session, ORG, force=True, transport=engine(renewed))
    assert (await intake_limit.status(db_session, ORG)).allowed
    assert await names(db_session, "INTAKE_LIMIT_") == [
        "INTAKE_LIMIT_STARTED",
        "INTAKE_LIMIT_ENDED",
    ]


async def test_engine_check_runs_on_its_interval_and_on_a_license_error(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """③ 10분마다, 라이선스 오류를 받으면 바로 다시 조회한다"""
    calls: list[str] = []

    async def fake(transport: Any = None) -> dict[str, Any]:
        calls.append("x")
        return {"status": "ACTIVE", "valid": True, "expirationDate": "2027-12-13"}

    monkeypatch.setattr(licenses, "fetch", fake)
    monkeypatch.setattr(licenses, "_watch", licenses._Watch())
    await licenses.poll(db_session, ORG)
    await licenses.poll(db_session, ORG)
    assert len(calls) == 1
    licenses.request_check()
    await licenses.poll(db_session, ORG)
    assert len(calls) == 2


async def test_engine_expiry_counts_days_and_warns_within_sixty(
    client: AsyncClient, db_session: AsyncSession, frozen: Freeze
) -> None:
    """만료일은 알림과 남은 일수에만 쓴다(유효 여부는 valid). 60일 이내면 만료 임박"""
    frozen(date(2026, 12, 14), time(10, 0))
    await make(db_session, "sys01", "박시스템", ops=["system_admin"])
    await login(client, "sys01")
    soon = {"status": "ACTIVE", "valid": True, "expirationDate": "2027-01-20"}
    await licenses.poll(db_session, ORG, force=True, transport=engine(soon))
    view = (await client.get(LICENSE, headers=BROWSER)).json()["engine"]
    assert view["status"] == "EXPIRING" and view["daysLeft"] == 37
    assert (await intake_limit.status(db_session, ORG)).allowed


async def test_time_sync_drift_warns_and_an_unread_value_shows_only_server_time(
    client: AsyncClient,
    db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    frozen: Freeze,
) -> None:
    """④ ⑦ 시간: 정상 / 차이 경고 / 동기화 실패 / 확인 불가"""
    frozen(date(2026, 12, 14), time(10, 0))
    await make(db_session, "sys01", "박시스템", ops=["system_admin"])
    await login(client, "sys01")
    assert licenses.time_sync()["status"] == "UNKNOWN"
    assert not licenses.clock_mismatch()
    state = tmp_path / "time.json"
    monkeypatch.setattr(settings, "mediup_time_sync_file", str(state))
    state.write_text(
        json.dumps(
            {
                "source": "병원 NTP 192.0.2.10",
                "synced": True,
                "lastSyncAt": "2026-12-14T09:58:00+09:00",
                "offsetSeconds": 0.4,
            }
        ),
        encoding="utf-8",
    )
    view = (await client.get(LICENSE, headers=BROWSER)).json()["timeSync"]
    assert view["status"] == "OK" and view["source"] == "병원 NTP 192.0.2.10"
    state.write_text(
        json.dumps({"synced": True, "offsetSeconds": 95}), encoding="utf-8"
    )
    assert licenses.time_sync()["status"] == "DRIFT" and licenses.clock_mismatch()
    state.write_text(json.dumps({"synced": False}), encoding="utf-8")
    assert licenses.time_sync()["status"] == "SYNC_FAILED"
    state.write_text("깨진 내용", encoding="utf-8")
    assert licenses.time_sync()["status"] == "UNKNOWN"


async def test_only_the_system_admin_sees_and_changes_the_license(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await make(db_session, "ops01", "이운영", ops=["operator"])
    await login(client, "ops01")
    assert (await client.get(LICENSE, headers=BROWSER)).status_code == 403
    res = await client.post(LICENSE + "/recheck", headers=BROWSER)
    assert res.status_code == 403


async def test_certificate_expiry_from_setup_shows_on_the_license_screen(
    client: AsyncClient, db_session: AsyncSession, frozen: Freeze
) -> None:
    """⑧ 인증서: 07.06 ⑦ 에서 입력한 만료일. 30일 이내면 만료 임박"""
    frozen(date(2026, 12, 14), time(10, 0))
    await make(db_session, "sys01", "박시스템", ops=["system_admin"])
    await login(client, "sys01")
    soon = (date(2026, 12, 14) + timedelta(days=20)).isoformat()
    res = await client.put(
        API + "/setup/certificates",
        headers=BROWSER,
        json={
            "version": 0,
            "certificates": [
                {"name": "운영콘솔 TLS", "expiresOn": soon, "plan": "1월 교체"},
                {"name": "의료진 TLS", "expiresOn": "2027-11-30"},
            ],
        },
    )
    assert res.status_code == 200, res.text
    certs = (await client.get(LICENSE, headers=BROWSER)).json()["certificates"]
    assert [(c["name"], c["status"]) for c in certs] == [
        ("운영콘솔 TLS", "EXPIRING"),
        ("의료진 TLS", "VALID"),
    ]


HOST_INTAKE = API.replace("/console", "/clinician/intake")


async def test_the_audit_screen_warns_when_the_system_clock_is_off(
    client: AsyncClient,
    db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """05.03 → 06.01 기록 지연과 시계 불일치: 기록 시각이 다를 수 있다고 알린다"""
    await make(db_session, "sec01", "한보안", ops=["security_officer"])
    assert (await login(client, "sec01")).status_code == 200
    audit = API + "/audit"
    assert (await client.get(audit, headers=BROWSER)).json()["clockMismatch"] is False
    state = tmp_path / "time.json"
    state.write_text('{"synced": false}', encoding="utf-8")
    monkeypatch.setattr(settings, "mediup_time_sync_file", str(state))
    assert (await client.get(audit, headers=BROWSER)).json()["clockMismatch"] is True


async def test_the_engine_license_check_trusts_the_same_ca_as_document_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """병원 내부 인증 기관을 쓰면 라이선스 조회도 그 기관을 믿는다(문서 읽기와 같음)"""
    from app.services import outbound_tls

    marker = object()
    seen: dict[str, Any] = {}
    real = httpx.AsyncClient

    def client(**kwargs: Any) -> httpx.AsyncClient:
        seen.update(kwargs)
        kwargs["verify"] = True
        return real(**kwargs)

    monkeypatch.setattr(outbound_tls, "verify", lambda: marker)
    monkeypatch.setattr(licenses.httpx, "AsyncClient", client)
    body = {"valid": True, "status": "ACTIVE"}
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=body))
    assert await licenses.fetch(transport) == body
    assert seen["verify"] is marker
