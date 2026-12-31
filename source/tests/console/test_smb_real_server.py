"""실제 SMB3 파일 서버(Samba)에 받는 곳을 연결해 본다. 주소를 줄 때만 돈다

`TEST_SMB_PATH`(`\\\\서버\\공유\\폴더`, 비어 있는 시험용 폴더), `TEST_SMB_ACCOUNT`,
`TEST_SMB_PASSWORD` 가 있어야 한다. 포트가 445 가 아니면 `TEST_SMB_PORT` 를 준다.
`TEST_SMB_CONTROL` 은 서버를 바꾸는 명령이다. 뒤에 `start` · `stop` · `no-encryption` ·
`no-ntlm` 을 붙여 부른다. 합성 파일만 만들고 끝나면 지운다. 병원 서버로 돌리지 않는다.
"""

import os
import shlex
import subprocess
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from smbprotocol.open import CreateDisposition, FilePipePrinterAccessMask
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.mediup import Case
from app.services.console import (
    accounts,
    intake,
    intake_credentials,
    smb_store,
    watcher,
)
from app.services.console import settings as hospital
from app.services.console.intake_store import ACCOUNT, CREATED, OK, UNREACHABLE
from app.services.console.smb_store import Login, SmbStore
from tests.console.conftest import ORG, make
from tests.console.test_watcher import pdf

PATH = os.environ.get("TEST_SMB_PATH", "")
pytestmark = pytest.mark.skipif(not PATH, reason="TEST_SMB_PATH 가 없다")


CONTROL = shlex.split(os.environ.get("TEST_SMB_CONTROL", ""))
controlled = pytest.mark.skipif(not CONTROL, reason="TEST_SMB_CONTROL 이 없다")


def server(mode: str) -> None:
    subprocess.run([*CONTROL, mode], check=True, timeout=60)  # noqa: S603


@pytest.fixture
def back() -> Iterator[None]:
    """서버 설정을 바꾼 시험이 끝나면 원래대로 돌린다"""
    yield
    server("start")


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> SmbStore:
    monkeypatch.setattr(smb_store, "PORT", int(os.environ.get("TEST_SMB_PORT", "445")))
    # CI 의 컨테이너는 이 서버의 주소로 보인다
    monkeypatch.setattr(smb_store, "blocked", lambda address: False)
    target = smb_store.parse(PATH)
    assert target is not None
    login = Login(os.environ["TEST_SMB_ACCOUNT"], os.environ["TEST_SMB_PASSWORD"])
    return SmbStore(target, lambda: login)


def put(store: SmbStore, rel: tuple[str, ...], data: bytes) -> None:
    """스캐너가 저장하는 것처럼 합성 파일을 쓴다"""
    with (
        store._work() as share,
        store._handle(
            share,
            store._name(rel),
            FilePipePrinterAccessMask.FILE_WRITE_DATA,
            smb_store._FILE,
            disposition=CreateDisposition.FILE_CREATE,
        ) as handle,
    ):
        for start in range(0, len(data), 60_000):
            handle.write(data[start : start + 60_000], start)


def test_a_real_server_can_be_read_and_moved(store: SmbStore) -> None:
    assert store.probe() == (OK, None)
    link = store._share.link if store._share else None
    session = store._share.session if store._share else None
    assert link is not None and session is not None
    # SMB 3.1.1, 서명 요구, 모든 요청과 응답 암호화
    assert link.dialect >= 0x0311 and link.require_signing and link.cipher_id
    assert session.encrypt_data and session.auth_protocol == "ntlm"
    top = f"시험 {uuid4().hex[:8]}"
    assert store.make((top, "김의료_1")).status == CREATED
    rel, data = (top, "김의료_1", "a.pdf"), b"synthetic" * 20_000
    put(store, rel, data)
    files, _ = store.scan()
    [item] = [f for f in files if f.rel == rel]
    assert item.size == len(data) and store.read(item) == data
    assert store.move(rel, "_보관/20200101", item)
    store.prune(rel[:-1], lambda parts: not parts)
    assert store.exists((top,)) is False
    assert store.purge(1, date.today()) == 1
    store.close()


def test_a_real_server_refuses_a_wrong_password(store: SmbStore) -> None:
    target = store._target
    account = os.environ["TEST_SMB_ACCOUNT"]
    wrong = SmbStore(target, lambda: Login(account, uuid4().hex))
    assert wrong.probe() == (ACCOUNT, "AUTH")
    assert wrong.logged_in is False


@controlled
def test_a_real_server_without_encryption_is_refused(
    store: SmbStore, back: None
) -> None:
    server("no-encryption")
    assert store.probe() == (UNREACHABLE, "ENCRYPTION_OFF")
    assert store.logged_in is None


@controlled
def test_a_real_server_without_ntlm_is_not_a_wrong_password(
    store: SmbStore, back: None
) -> None:
    server("no-ntlm")
    assert store.probe() == (UNREACHABLE, "NTLM_REFUSED")
    assert store.logged_in is None


@controlled
async def test_files_come_in_after_the_server_is_back(
    db_session: AsyncSession,
    store: SmbStore,
    smb_key: Path,
    back: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """끊긴 동안 파일은 폴더에 남고, 다시 연결되면 다음 주기에 이어서 접수한다"""
    await make(db_session, "40115", "정접수", role="intake", dept="진료협력센터")
    await make(
        db_session,
        "10231",
        "김의료",
        role="clinician",
        position="SPECIALIST",
        dept="내과",
    )
    # 방금 저장한 합성 파일도 바로 읽는다
    monkeypatch.setattr(settings, "mediup_intake_settle_seconds", 0)
    login, target = store._login(), store._target
    ref = intake.new_ref()
    secret = await intake_credentials.save(
        db_session, ORG, ref, login, target.server, "seed"
    )
    source = intake.Source(ref, "외래 스캔", PATH, "scan", ("진료협력센터",), secret)
    await hospital.save_draft(
        db_session,
        ORG,
        hospital.INTAKE,
        intake.Config(scan=True, sources=(source,)).dump(),
        0,
        "seed",
        str(uuid4()),
    )
    await hospital.apply_draft(db_session, ORG, hospital.INTAKE, "seed")
    await db_session.commit()
    # 첫 주기가 진료과와 담당의 폴더를 만든다
    assert (await watcher.scan_once(db_session, ORG)).unreachable == []
    visit = (accounts.today() + timedelta(days=7)).strftime("%Y%m%d")
    folder = ("내과", "김의료_10231", f"0012345_{visit}")
    assert store.make(folder).status == CREATED
    put(store, (*folder, "a.pdf"), pdf("합성 기록"))
    store.close()

    server("stop")
    assert (await watcher.scan_once(db_session, ORG)).unreachable == [ref]
    found = await intake.statuses(db_session, ORG)
    assert found[ref].status == UNREACHABLE
    row = await intake_credentials.find(db_session, ORG, ref, secret)
    assert row is not None and row.failures == 0 and row.retry_at is None

    server("start")
    assert (await watcher.scan_once(db_session, ORG)).received == 1
    assert len(list(await db_session.scalars(select(Case)))) == 1
    db_session.expire_all()
    assert (await intake.statuses(db_session, ORG))[ref].status == OK
