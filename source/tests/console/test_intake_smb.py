"""ADM 03.09 ⑬-1 병원 공유 폴더를 받는 곳으로 추가 · 수정 (TEST-ADM-INT-04)

시험용 SMB3 서버(tests/smb_server.py)에 실제로 접속한다. 계정과 문서는 합성 값이다.
"""

import logging
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from httpx import AsyncClient, Response
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.audit_events import AuditEvent
from app.models.base import Base
from app.models.console import (
    IntakeCredential,
    IntakeSourceStatus,
)
from app.models.mediup import Case
from app.services import clock
from app.services.console import (
    accounts,
    folders,
    intake,
    intake_credentials,
    smb_store,
    watcher,
)
from app.services.console import settings as hospital
from app.services.console.smb_store import Login
from tests.console.conftest import API, BROWSER, ORG, login, make, no_leak
from tests.console.test_approvals import act
from tests.console.test_policy import apply_body, validate
from tests.console.test_watcher import drop, pdf
from tests.smb_server import SmbServer

PATH = "\\\\127.0.0.1\\scan\\opd"
VISIT = (accounts.today() + timedelta(days=7)).strftime("%Y%m%d")


async def people(db: AsyncSession) -> None:
    await make(db, "pol01", "정정책", ops=["policy_manager"], dept="의료정보팀")
    await make(db, "sys01", "한시스", ops=["system_admin"], dept="의료정보팀")
    await make(
        db,
        "adm01",
        "남겸임",
        ops=["policy_manager", "system_admin"],
        dept="의료정보팀",
    )
    await make(db, "ops01", "오운영", ops=["operator"], dept="의료정보팀")
    await make(db, "40115", "정접수", role="intake", dept="진료협력센터")
    await make(
        db, "10231", "김의료", role="clinician", position="SPECIALIST", dept="내과"
    )


async def check(client: AsyncClient, smb: SmbServer, **over: Any) -> Response:
    body = {
        "path": PATH,
        "credential": {"account": smb.account, "password": smb.password},
        **over,
    }
    return await client.post(API + "/intake/check", headers=BROWSER, json=body)


def source(smb: SmbServer, version: int, token: str | None, **over: Any) -> dict:
    return {
        "name": "외래 스캔",
        "path": PATH,
        "credential": {"account": smb.account, "password": smb.password},
        "mode": "scan",
        "departmentIds": ["진료협력센터"],
        "verificationId": token,
        "expectedVersion": version,
        "requestId": str(uuid4()),
        **over,
    }


async def add(client: AsyncClient, body: dict) -> Response:
    return await client.post(API + "/intake/sources", headers=BROWSER, json=body)


async def added(client: AsyncClient, smb: SmbServer, version: int = 0) -> str:
    """시스템관리자가 확인하고 추가한 받는 곳 번호"""
    assert (await login(client, "sys01")).status_code == 200
    seen = await check(client, smb)
    assert seen.status_code == 200, seen.text
    saved = await add(client, source(smb, version, seen.json()["verificationId"]))
    assert saved.status_code == 200, saved.text
    return str(saved.json()["config"]["sources"][-1]["sourceRef"])


async def turn_on(db: AsyncSession) -> None:
    """설정 초안에 스캔 동시 저장을 켜고 적용한다(ADM 03.05 가 부르는 함수)"""
    draft = await hospital.draft_row(db, ORG, hospital.INTAKE)
    assert draft is not None
    draft.value = {
        **draft.value,
        "profiles": {**draft.value["profiles"], "scan": True},
    }
    await db.flush()
    await hospital.apply_draft(db, ORG, hospital.INTAKE, "seed")
    await intake.clean_credentials(db, ORG)
    await db.commit()


async def rows(db: AsyncSession) -> list[IntakeCredential]:
    query = select(IntakeCredential).execution_options(populate_existing=True)
    return list(await db.scalars(query))


async def everything(db: AsyncSession, *, skip: str = "") -> str:
    """모든 표의 모든 값"""
    found = []
    for name in Base.metadata.tables:
        if name != skip:
            found += [
                str(tuple(r)) for r in await db.execute(text(f"SELECT * FROM {name}"))
            ]  # noqa: S608, E501
    return "\n".join(found)


async def test_added_only_after_a_passed_check_and_used_only_after_apply(
    client: AsyncClient,
    db_session: AsyncSession,
    smb: SmbServer,
    smb_key: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    # 시험용 SQLite 드라이버는 DEBUG 에서 SQL 값(암호문)을 적는다. 운영은 PostgreSQL
    caplog.set_level(logging.INFO, logger="aiosqlite")
    await people(db_session)
    assert (await login(client, "sys01")).status_code == 200
    # 확인하지 않았거나 확인한 값과 다르면 저장하지 않는다
    refused = await add(client, source(smb, 0, None))
    assert refused.status_code == 400
    assert refused.json()["error"]["code"] == "SOURCE_NOT_VERIFIED"
    seen = await check(client, smb)
    assert seen.json()["status"] == "OK"
    token = seen.json()["verificationId"]
    for other in (
        {"path": PATH + "\\other"},
        {"credential": {"account": "other", "password": smb.password}},
        {"credential": {"account": smb.account, "password": "different"}},
    ):
        res = await add(client, source(smb, 0, token, **other))
        assert res.status_code == 400, res.text
    assert await rows(db_session) == []
    # 다른 사람의 확인으로도 저장하지 않는다
    assert (await login(client, "adm01")).status_code == 200
    assert (await add(client, source(smb, 0, token))).status_code == 400
    # 10분이 지난 확인도 마찬가지다
    assert (await login(client, "sys01")).status_code == 200
    with pytest.MonkeyPatch.context() as later:
        now = clock.now()
        later.setattr(clock, "now", lambda: now + timedelta(minutes=11))
        late = intake_credentials.is_verified(
            token, ORG, "x", None, PATH, Login(smb.account, smb.password)
        )
        assert late is False

    body = source(smb, 0, token)
    saved = await add(client, body)
    assert saved.status_code == 200, saved.text
    # 같은 요청을 다시 보내도 받는 곳은 하나다
    assert (await add(client, body)).status_code == 200
    [shown] = (await client.get(API + "/intake", headers=BROWSER)).json()["config"][
        "sources"
    ]
    assert shown["passwordSet"] is True and shown["account"] == smb.account
    assert "credentialRef" not in shown and shown["path"] == PATH
    [row] = await rows(db_session)
    assert (row.tenant, row.source_ref) == (ORG, shown["sourceRef"])

    # 적용 전에는 감시가 접속하지 않는다
    before = smb.connections
    drop(
        smb.root / "opd",
        f"내과/김의료_10231/0012345_{VISIT}/a.pdf",
        pdf("합성 기록"),
    )
    await watcher.scan_once(db_session, ORG)
    assert smb.connections == before

    await turn_on(db_session)
    stats = await watcher.scan_once(db_session, ORG)
    assert stats.received == 1 and stats.unreachable == []
    [case] = list(await db_session.scalars(select(Case)))
    assert case.intake_source_ref == shown["sourceRef"] and case.channel == "scan"
    assert len(list((smb.root / "opd" / intake.ARCHIVE_DIR).rglob("a.pdf"))) == 1
    assert (smb.root / "opd/내과/김의료_10231").is_dir()
    status = await db_session.get(IntakeSourceStatus, (ORG, shown["sourceRef"]))
    assert status is not None and status.status == "OK"
    # 두 번째 주기에 다시 접수하지 않고, 연결은 주기마다 하나씩 닫힌다
    assert (await watcher.scan_once(db_session, ORG)).received == 0
    assert smb.connections == before + 2 and smb.handles == {}

    # 비밀번호는 어느 표 · 로그 · 응답에도 없고 암호문은 그 표에만 있다
    responses = [seen.text, refused.text, saved.text]
    for path in ("/intake", "/settings/apply", "/settings/history", "/status"):
        responses.append((await client.get(API + path, headers=BROWSER)).text)
    [row] = await rows(db_session)
    no_leak(smb.password, await everything(db_session), caplog.text, *responses)
    outside = await everything(db_session, skip="intake_credentials")
    no_leak(row.ciphertext, outside, caplog.text, *responses)
    no_leak(smb_key.read_text().strip(), await everything(db_session), caplog.text)
    # 계정 이름과 경로는 감사와 로그에 남지 않는다
    events = str(
        [e.detail for e in await db_session.scalars(select(AuditEvent)) if e.detail]
    )
    assert "외래 스캔" in events
    for value in (smb.account, "127.0.0.1", "opd", "0012345"):
        assert value not in events
    assert smb.account not in outside and smb.account not in caplog.text
    assert "0012345" not in caplog.text


async def test_roles_and_bad_input(
    client: AsyncClient, db_session: AsyncSession, smb: SmbServer, smb_key: Path
) -> None:
    await people(db_session)
    for who in ("pol01", "ops01"):
        assert (await login(client, who)).status_code == 200
        assert (await check(client, smb)).status_code == 403
        assert (await add(client, source(smb, 0, None))).status_code == 403
    assert smb.connections == 0
    assert (await login(client, "sys01")).status_code == 200
    for path in ("/srv/scan", "\\\\127.0.0.1\\C$\\scan", "\\\\127.0.0.1\\scan\\..\\x"):
        bad = await check(client, smb, path=path)
        assert bad.status_code == 422
        assert bad.json()["error"]["code"] == "INTAKE_PATH_INVALID"
        bad = await add(client, source(smb, 0, None, path=path))
        assert bad.status_code == 422
    empty = await check(client, smb, credential={"account": smb.account})
    assert empty.json()["error"]["code"] == "INTAKE_PASSWORD_REQUIRED"
    # 형식 오류 응답이 보낸 비밀번호를 되돌리지 않는다
    secret = {"account": "a" * 300, "password": smb.password, "extra": smb.password}
    broken = await check(client, smb, credential=secret)
    assert broken.status_code == 422
    no_leak(smb.password, broken.text)
    broken = await add(client, source(smb, 0, None, credential=smb.password))
    assert broken.status_code == 422
    no_leak(smb.password, broken.text)

    # 확인 실패: 계정 거부와 확인 불가를 나누고 문의번호를 준다
    wrong = await check(
        client, smb, credential={"account": smb.account, "password": "wrong"}
    )
    assert (
        wrong.json()["status"] == "ACCOUNT_CHECK"
        and "verificationId" not in wrong.json()
    )
    assert wrong.json()["errorRef"].startswith("INT-")
    away = await check(client, smb, path="\\\\127.0.0.1\\scan\\none")
    assert away.json()["status"] == "UNREACHABLE"


async def test_nothing_is_saved_without_a_key(
    client: AsyncClient,
    db_session: AsyncSession,
    smb: SmbServer,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    await people(db_session)
    assert (await login(client, "sys01")).status_code == 200
    inside = Path(settings.page_cache_dir).resolve() / f"{uuid4().hex}.key"
    broken = tmp_path / "broken.key"
    broken.write_text("not a key\n")
    broken.chmod(0o600)
    for name, reason in (
        ("", "KEY_MISSING"),
        (str(tmp_path / "none.key"), "KEY_MISSING"),
        (str(broken), "KEY_INVALID"),
        (str(inside), "KEY_MISSING"),
    ):
        monkeypatch.setattr(settings, "mediup_intake_credential_key_file", name)
        token = (await check(client, smb)).json()["verificationId"]
        res = await add(client, source(smb, 0, token))
        assert res.status_code == 409
        assert res.json()["error"]["code"] == "INTAKE_KEY_MISSING"
        assert res.json()["error"]["details"]["reason"] == reason
    assert await rows(db_session) == []
    assert (await intake.current(db_session, ORG)).config.sources == ()


def test_a_key_beside_the_data_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """DB · 저장소 · 로그 · 받는 곳 폴더에 둔 키는 백업에 암호문과 함께 담긴다"""
    path = tmp_path / "store" / "deep" / "intake.key"
    path.parent.mkdir(parents=True)
    path.write_bytes(Fernet.generate_key())
    path.chmod(0o600)
    monkeypatch.setattr(settings, "mediup_intake_credential_key_file", str(path))
    assert intake_credentials.key_problem() is None
    for name, value in (
        ("page_cache_dir", str(tmp_path / "store")),
        ("upload_dir", str(tmp_path / "store")),
        ("log_file", str(tmp_path / "store" / "app.log")),
        ("mediup_intake_roots", [str(tmp_path / "store")]),
        ("database_url", f"sqlite+aiosqlite:///{(tmp_path / 'store').as_posix()}/a.db"),
    ):
        with pytest.MonkeyPatch.context() as one:
            one.setattr(settings, name, value)
            assert intake_credentials.key_problem() == "KEY_IN_DATA_FOLDER", name


@pytest.mark.posix_only
def test_a_key_others_can_read_is_refused(smb_key: Path) -> None:
    for mode, problem in ((0o600, None), (0o640, None), (0o644, "KEY_FILE_TOO_OPEN")):
        smb_key.chmod(mode)
        assert intake_credentials.key_problem() == problem


async def test_a_changed_key_needs_the_password_again(
    client: AsyncClient, db_session: AsyncSession, smb: SmbServer, smb_key: Path
) -> None:
    await people(db_session)
    ref = await added(client, smb)
    await turn_on(db_session)
    old = smb_key.read_bytes()

    # 새 키를 첫 줄에 넣고 옛 키를 남기면 그대로 풀린다
    smb_key.write_bytes(Fernet.generate_key() + b"\n" + old)
    assert (await watcher.scan_once(db_session, ORG)).unreachable == []
    # 옛 키가 없으면 비밀번호를 다시 받아야 하고 접속하지 않는다
    smb_key.write_bytes(Fernet.generate_key())
    connections = smb.connections
    assert (await watcher.scan_once(db_session, ORG)).unreachable == [ref]
    assert smb.connections == connections
    data = (await client.get(API + "/intake", headers=BROWSER)).json()
    [shown] = data["config"]["sources"]
    assert shown["passwordSet"] is False
    status = await db_session.get(
        IntakeSourceStatus, (ORG, ref), populate_existing=True
    )
    assert status is not None and status.status == "PASSWORD_AGAIN"

    # 비밀번호를 비운 채로는 확인도 저장도 안 된다. 다시 넣으면 된다
    blank = {"account": smb.account}
    kept = await check(client, smb, credential=blank, sourceRef=ref)
    assert kept.json()["error"]["code"] == "INTAKE_PASSWORD_REQUIRED"
    seen = await check(client, smb, sourceRef=ref)
    body = source(smb, data["version"], seen.json()["verificationId"])
    saved = await client.put(API + f"/intake/sources/{ref}", headers=BROWSER, json=body)
    assert saved.status_code == 200, saved.text
    # 새 비밀번호는 적용한 뒤에 쓴다
    assert (await watcher.scan_once(db_session, ORG)).unreachable == [ref]
    assert len(await rows(db_session)) == 2
    await turn_on(db_session)
    assert (await watcher.scan_once(db_session, ORG)).unreachable == []
    assert len(await rows(db_session)) == 1


async def test_edit_keeps_or_replaces_the_password(
    client: AsyncClient, db_session: AsyncSession, smb: SmbServer, smb_key: Path
) -> None:
    await people(db_session)
    ref = await added(client, smb)
    (smb.root / "opd2").mkdir()
    url = API + f"/intake/sources/{ref}"
    blank = {"account": smb.account}
    moved = PATH + "2"

    # 같은 서버 · 같은 계정이면 비밀번호를 비우고 저장된 것으로 확인한다
    seen = await check(client, smb, path=moved, credential=blank, sourceRef=ref)
    assert seen.json()["status"] == "OK"
    token = seen.json()["verificationId"]
    body = source(smb, 1, token, path=moved, credential=blank)
    saved = await client.put(url, headers=BROWSER, json=body)
    assert saved.status_code == 200, saved.text
    assert saved.json()["config"]["sources"][0]["path"] == moved
    [first] = await rows(db_session)
    # 서버나 계정이 바뀌면 저장된 비밀번호를 보내지 않는다
    for over in (
        {"path": "\\\\files.example\\scan\\opd", "credential": blank},
        {"credential": {"account": "other"}},
    ):
        res = await check(client, smb, sourceRef=ref, **over)
        assert res.json()["error"]["code"] == "INTAKE_PASSWORD_REQUIRED"

    # 비밀번호를 바꾸면 새 줄이 되고 쓰지 않는 줄은 지운다
    seen = await check(client, smb, path=moved, sourceRef=ref)
    body = source(smb, 2, seen.json()["verificationId"], path=moved)
    assert (await client.put(url, headers=BROWSER, json=body)).status_code == 200
    [second] = await rows(db_session)
    assert second.ref != first.ref

    # 정책관리자는 이름만 바꾸고 경로와 계정을 바꾸면 403
    assert (await login(client, "pol01")).status_code == 200
    renamed = source(smb, 3, None, path=moved, credential=None, name="스캔실")
    ok = await client.put(url, headers=BROWSER, json=renamed)
    assert ok.status_code == 200, ok.text
    for over in ({"path": PATH}, {"credential": {"account": "other"}}):
        body = source(smb, 4, None, **{"path": moved, "credential": None, **over})
        res = await client.put(url, headers=BROWSER, json=body)
        assert res.status_code == 403
        assert res.json()["error"]["code"] == "INTAKE_PATH_FORBIDDEN"
    assert (await login(client, "ops01")).status_code == 200
    seen_by_operator = (await client.get(API + "/intake", headers=BROWSER)).json()
    assert seen_by_operator["config"]["sources"][0]["account"] is None

    # 받는 곳을 지운 초안을 저장하면 비밀번호도 지워진다
    draft = await hospital.draft_row(db_session, ORG, hospital.INTAKE)
    assert draft is not None
    draft.value = {**draft.value, "sources": []}
    await intake.clean_credentials(db_session, ORG)
    assert await rows(db_session) == []


async def test_a_password_belongs_to_one_institution_source_and_server(
    db_session: AsyncSession, smb: SmbServer, smb_key: Path
) -> None:
    who = Login(smb.account, smb.password)
    ref = await intake_credentials.save(db_session, ORG, "src_a", who, "files", "x")
    row = await intake_credentials.find(db_session, ORG, "src_a", ref)
    assert row is not None
    assert intake_credentials.unlock(row, ORG, "src_a", "FILES").password
    for tenant, source_ref in ((ORG, "src_b"), ("other", "src_a")):
        assert (
            await intake_credentials.find(db_session, tenant, source_ref, ref) is None
        )
    with pytest.raises(intake_credentials.KeyProblem):
        intake_credentials.unlock(row, ORG, "src_a", "evil")
    # 줄을 다른 기관이나 다른 계정으로 옮겨 적어도 풀리지 않는다
    row.tenant = "other"
    with pytest.raises(intake_credentials.KeyProblem):
        intake_credentials.unlock(row, "other", "src_a", "files")
    row.tenant, row.account = ORG, "administrator"
    with pytest.raises(intake_credentials.KeyProblem):
        intake_credentials.unlock(row, ORG, "src_a", "files")


async def test_rejected_logins_wait_longer_each_time(
    client: AsyncClient,
    db_session: AsyncSession,
    smb: SmbServer,
    smb_key: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await people(db_session)
    ref = await added(client, smb)
    await turn_on(db_session)
    monkeypatch.setattr(settings, "mediup_intake_auth_retry_minutes", [15, 60])
    smb.shape.reject = True
    start, logins = clock.now(), smb.logins
    minutes = 0
    monkeypatch.setattr(clock, "now", lambda: start + timedelta(minutes=minutes))
    tried = []
    for minutes in range(0, 200, 5):  # noqa: B007
        before = smb.logins
        assert (await watcher.scan_once(db_session, ORG)).unreachable == [ref]
        if smb.logins > before:
            tried.append(minutes)
    # 5분마다 감시해도 로그인은 0 · 15 · 75 · 135 · 195분에만 한 번씩
    assert tried == [0, 15, 75, 135, 195] and smb.logins - logins == 5
    status = await db_session.get(
        IntakeSourceStatus, (ORG, ref), populate_existing=True
    )
    assert status is not None and status.status == "ACCOUNT_CHECK"

    # 사람이 누른 [연결 확인]은 기다리지 않고, 통과하면 간격이 풀린다
    smb.shape.reject = False
    [row] = await rows(db_session)
    assert row.failures == 5 and row.retry_at is not None
    assert (await login(client, "sys01")).status_code == 200
    seen = await client.post(API + f"/intake/sources/{ref}/check", headers=BROWSER)
    assert seen.json()["status"] == "OK"
    [row] = await rows(db_session)
    assert row.failures == 0 and row.retry_at is None
    assert (await watcher.scan_once(db_session, ORG)).unreachable == []


async def test_one_failing_source_does_not_stop_the_others(
    client: AsyncClient, db_session: AsyncSession, smb: SmbServer, smb_key: Path
) -> None:
    await people(db_session)
    (smb.root / "opd2").mkdir()
    first = await added(client, smb)
    seen = await check(client, smb, path=PATH + "2")
    body = source(
        smb, 1, seen.json()["verificationId"], path=PATH + "2", name="병동 스캔"
    )
    second = (await add(client, body)).json()["config"]["sources"][1]["sourceRef"]
    await turn_on(db_session)
    rel = f"내과/김의료_10231/0012345_{VISIT}/a.pdf"
    drop(smb.root / "opd2", rel, pdf("합성 기록"))
    smb.shape.links = {"opd"}
    stats = await watcher.scan_once(db_session, ORG)
    assert stats.received == 1 and stats.unreachable == [first]
    found = await intake.statuses(db_session, ORG)
    assert found[first].status == "UNREACHABLE" and found[second].status == "OK"

    # 읽는 도중 난 실패도 다른 받는 곳을 막지 않는다
    smb.shape.links = set()
    drop(smb.root / "opd2", rel.replace("0012345", "0099999"), pdf("합성 기록 2"))
    real = smb_store.SmbStore.scan

    def broken(self: smb_store.SmbStore) -> Any:
        if self._target.folder == ("opd",):
            raise smb_store.StoreError(intake.UNREACHABLE, "CONNECTION")
        return real(self)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(smb_store.SmbStore, "scan", broken)
        with pytest.raises(watcher.ScanFailed) as raised:
            await watcher.scan_once(db_session, ORG)
    assert "opd" not in str(raised.value)
    assert len(list(await db_session.scalars(select(Case)))) == 2


async def test_reading_without_the_right_to_move_is_forbidden(
    client: AsyncClient, db_session: AsyncSession, smb: SmbServer, smb_key: Path
) -> None:
    await people(db_session)
    ref = await added(client, smb)
    await turn_on(db_session)
    await folders.sync(db_session, ORG, None)
    await db_session.commit()
    drop(
        smb.root / "opd",
        f"내과/김의료_10231/0012345_{VISIT}/a.pdf",
        pdf("합성 기록"),
    )
    smb.shape.no_rename = True
    await watcher.scan_once(db_session, ORG)
    found = await intake.statuses(db_session, ORG)
    assert found[ref].status == "FORBIDDEN"
    # 옮기지 못한 파일을 다음 주기에 다시 접수하지 않는다
    await watcher.scan_once(db_session, ORG)
    assert len(list(await db_session.scalars(select(Case)))) == 1


# ---------------------------------------------------------------- 12-21 PO 회신


async def folder_alert(client: AsyncClient) -> int:
    """01.01 '인입 폴더 확인 불가' 건수"""
    found = (await client.get(API + "/overview", headers=BROWSER)).json()["todos"]
    return sum(t["count"] for t in found if t["type"] == "INTAKE_FOLDER")


async def row_status(client: AsyncClient) -> str:
    data = (await client.get(API + "/intake", headers=BROWSER)).json()
    return str(data["sources"][0]["status"])


async def test_first_refusal_is_shown_at_once_and_a_new_password_starts_over(
    client: AsyncClient, db_session: AsyncSession, smb: SmbServer, smb_key: Path
) -> None:
    """첫 거부에 01.01 과 03.09 가 알리고, 파일은 그대로 있다가 이어서 들어온다"""
    await people(db_session)
    ref = await added(client, smb)
    await turn_on(db_session)
    file = drop(
        smb.root / "opd", f"내과/김의료_10231/0012345_{VISIT}/a.pdf", pdf("합성 기록")
    )
    assert await folder_alert(client) == 0
    smb.shape.reject = True
    await watcher.scan_once(db_session, ORG)
    assert await folder_alert(client) == 1
    assert await row_status(client) == "ACCOUNT_CHECK" and file.exists()

    # 비밀번호를 바꿔 확인하고 적용하면 간격(15분)을 기다리지 않고 바로 접속한다
    smb.shape.reject = False
    version = (await client.get(API + "/intake", headers=BROWSER)).json()["version"]
    seen = await check(client, smb, sourceRef=ref)
    body = source(smb, version, seen.json()["verificationId"])
    saved = await client.put(API + f"/intake/sources/{ref}", headers=BROWSER, json=body)
    assert saved.status_code == 200, saved.text
    await turn_on(db_session)
    [row] = await rows(db_session)
    assert row.failures == 0 and row.retry_at is None
    assert (await watcher.scan_once(db_session, ORG)).received == 1
    assert await folder_alert(client) == 0 and await row_status(client) == "OK"


async def test_a_lost_connection_does_not_use_the_login_interval(
    client: AsyncClient, db_session: AsyncSession, smb: SmbServer, smb_key: Path
) -> None:
    """서버 꺼짐은 계정 거부가 아니다. 다음 주기에 바로 다시 접속해 이어서 가져온다"""
    await people(db_session)
    ref = await added(client, smb)
    await turn_on(db_session)
    drop(smb.root / "opd", f"내과/김의료_10231/0012345_{VISIT}/a.pdf", pdf("합성 기록"))
    port = smb_store.PORT
    with pytest.MonkeyPatch.context() as off:
        off.setattr(smb_store, "PORT", 9)
        assert (await watcher.scan_once(db_session, ORG)).unreachable == [ref]
    assert await folder_alert(client) == 1
    assert await row_status(client) == "UNREACHABLE" and smb_store.PORT == port
    [row] = await rows(db_session)
    assert row.failures == 0 and row.retry_at is None
    assert (await watcher.scan_once(db_session, ORG)).received == 1


@pytest.mark.parametrize("applied", [True, False])
async def test_a_restored_server_without_the_key_asks_for_the_password(
    client: AsyncClient,
    db_session: AsyncSession,
    smb: SmbServer,
    smb_key: Path,
    applied: bool,
) -> None:
    """백업에서 복구해 키 파일이 없어도 오류로 멈추지 않는다"""
    await people(db_session)
    ref = await added(client, smb)
    await turn_on(db_session)
    await watcher.scan_once(db_session, ORG)
    smb_key.unlink()
    if applied:
        assert (await watcher.scan_once(db_session, ORG)).unreachable == [ref]
        assert await folder_alert(client) == 1
    # 감시가 돌기 전에도 옛 '연결됨'을 보이지 않는다
    assert await row_status(client) == "PASSWORD_AGAIN"
    checked_row = await client.post(
        API + f"/intake/sources/{ref}/check", headers=BROWSER
    )
    assert checked_row.status_code == 200
    assert checked_row.json()["status"] == "PASSWORD_AGAIN"

    # 새 키를 두고 비밀번호를 다시 넣어 적용하면 이어서 접속한다
    smb_key.write_bytes(Fernet.generate_key())
    smb_key.chmod(0o600)
    version = (await client.get(API + "/intake", headers=BROWSER)).json()["version"]
    seen = await check(client, smb, sourceRef=ref)
    body = source(smb, version, seen.json()["verificationId"])
    saved = await client.put(API + f"/intake/sources/{ref}", headers=BROWSER, json=body)
    assert saved.status_code == 200, saved.text
    await turn_on(db_session)
    assert (await watcher.scan_once(db_session, ORG)).unreachable == []


async def test_the_check_tells_what_the_file_server_must_change(
    client: AsyncClient, db_session: AsyncSession, smb: SmbServer, smb_key: Path
) -> None:
    await people(db_session)
    assert (await login(client, "sys01")).status_code == 200
    for field, value, reason in (
        ("encrypt", False, "ENCRYPTION_OFF"),
        ("refusal", 0xC0000418, "NTLM_REFUSED"),
        ("reject", True, None),
    ):
        with pytest.MonkeyPatch.context() as one:
            one.setattr(smb.shape, field, value)
            seen = (await check(client, smb)).json()
        assert seen["status"] != "OK" and "verificationId" not in seen
        assert seen["reason"] == reason


@pytest.mark.parametrize("two_person", [False, True])
async def test_a_source_goes_through_the_draft_and_the_apply_screens(
    client: AsyncClient,
    db_session: AsyncSession,
    smb: SmbServer,
    smb_key: Path,
    monkeypatch: pytest.MonkeyPatch,
    two_person: bool,
) -> None:
    """03.09 → 설정 초안 → 03.05 영향(남은 파일 묶음 수) → 03.05a, 2인 승인이면 승인"""
    await people(db_session)
    await make(db_session, "pol02", "이정책", ops=["policy_manager"], dept="의료정보팀")
    monkeypatch.setattr(settings, "mediup_two_person_approval", two_person)

    async def switch(user: str, **over: Any) -> None:
        assert (await login(client, user)).status_code == 200
        data = (await client.get(API + "/intake", headers=BROWSER)).json()
        config = {k: v for k, v in data["config"].items() if k != "settleSec"}
        keys = ("sourceRef", "name", "path", "profile", "deptRefs")
        config["sources"] = [{k: s[k] for k in keys} for s in config["sources"]]
        config["profiles"] = {**config["profiles"], **over}
        body = {**config, "expectedVersion": data["version"], "requestId": str(uuid4())}
        res = await client.put(API + "/intake", headers=BROWSER, json=body)
        assert res.status_code == 200, res.text

    async def apply(leftover: int) -> None:
        checked = await validate(client)
        assert checked["status"] == "VALIDATED", checked
        impacts = checked["validation"]["impacts"]
        assert {"kind": "INTAKE_LEFTOVER", "count": leftover} in impacts
        res = await client.post(
            API + "/settings/apply", headers=BROWSER, json=apply_body(checked)
        )
        if not two_person:
            assert res.status_code == 200, res.text
            return
        assert res.status_code == 202, res.text
        asked = res.json()["twoPerson"]["pending"]["id"]
        mine = await act(client, asked, "approve")
        assert mine.json()["error"]["code"] == "SAME_APPROVER"
        assert (await login(client, "pol02")).status_code == 200
        done = await act(client, asked, "approve")
        assert done.status_code == 200, done.text

    ref = await added(client, smb)
    await switch("pol01", scan=True)
    # 적용 전에는 접속하지 않는다
    connections = smb.connections
    assert (await watcher.scan_once(db_session, ORG)).unreachable == []
    assert smb.connections == connections
    await apply(0)
    db_session.expire_all()
    [now] = (await intake.applied(db_session, ORG)).active_sources()
    assert now.ref == ref and now.credential_ref
    assert (await watcher.scan_once(db_session, ORG)).unreachable == []

    # 다른 폴더로 옮기는 수정: 옛 폴더에 남은 파일 묶음 두 개가 영향에 나온다
    for no in ("0012345", "0099999"):
        for name in ("a.pdf", "b.pdf"):
            drop(smb.root / "opd", f"내과/김의료_10231/{no}_{VISIT}/{name}", pdf(name))
    (smb.root / "opd2").mkdir()
    assert (await login(client, "sys01")).status_code == 200
    seen = await check(client, smb, path=PATH + "2", sourceRef=ref)
    version = (await client.get(API + "/intake", headers=BROWSER)).json()["version"]
    body = source(smb, version, seen.json()["verificationId"], path=PATH + "2")
    saved = await client.put(API + f"/intake/sources/{ref}", headers=BROWSER, json=body)
    assert saved.status_code == 200, saved.text
    assert (await login(client, "pol01")).status_code == 200
    await apply(2)
    db_session.expire_all()
    [now] = (await intake.applied(db_session, ORG)).active_sources()
    assert now.path == PATH + "2" and len(await rows(db_session)) == 1
