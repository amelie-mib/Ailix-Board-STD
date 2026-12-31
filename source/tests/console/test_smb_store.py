"""받는 곳 직접 접속(ADM 03.09 ⑬-1). 시험용 SMB3 서버와 실제로 주고받는다

병원 파일 서버나 Samba 로 확인한 것은 아니다. 파일과 계정은 모두 합성 값이다.
"""

import logging
import os
import time
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path

import pytest
import spnego
from smbprotocol.connection import Dialects
from smbprotocol.header import Commands, NtStatus

from app.config import settings
from app.services.console import smb_store
from app.services.console.intake_store import (
    ACCOUNT,
    ARCHIVE_DIR,
    CREATED,
    FAILED,
    FORBIDDEN,
    HOLD_DIR,
    OK,
    UNREACHABLE,
    Found,
)
from app.services.console.smb_store import Login, SmbStore
from tests.console.conftest import no_leak
from tests.smb_server import SmbServer

PATH = "\\\\127.0.0.1\\scan\\opd"


@pytest.fixture
def base(smb: SmbServer) -> Path:
    return smb.root / "opd"


@pytest.fixture
def store(smb: SmbServer) -> Iterator[SmbStore]:
    one = connect(smb)
    yield one
    one.close()


def connect(smb: SmbServer, password: str | None = None, path: str = PATH) -> SmbStore:
    target = smb_store.parse(path)
    assert target is not None
    return SmbStore(target, lambda: Login(smb.account, password or smb.password))


def put(base: Path, rel: str, data: bytes = b"%PDF-1.4 synthetic") -> Path:
    path = base / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    then = time.time() - 600
    os.utime(path, (then, then))
    return path


# ---------------------------------------------------------------- 경로


@pytest.mark.parametrize(
    "path",
    [
        "\\\\files\\scan",  # 폴더 없는 공유
        "\\\\files\\scan\\..\\other",
        "\\\\files\\scan\\a\\.\\b",
        "\\\\files\\C$\\scan",
        "\\\\files\\d$\\scan",
        "\\\\files\\ADMIN$\\scan",
        "\\\\files\\IPC$\\scan",
        "\\\\files\\SYSVOL\\scan",
        "\\\\?\\C:\\scan",
        "\\\\.\\pipe\\scan",
        "\\\\files@SSL\\scan\\opd",
        "\\\\files:4455\\scan\\opd",
        "\\\\files\\scan\\opd:stream",
        "\\\\files\\scan/opd\\a",
        "\\\\files\\\\scan\\opd",
        "\\\\user:pw@files\\scan\\opd",
        "//files/scan/opd",
        "/srv/scan",
        "C:\\scan",
        "",
        "\\\\" + "a" * 300 + "\\scan\\opd",
    ],
)
def test_only_a_plain_share_folder_is_accepted(path: str) -> None:
    assert smb_store.parse(path) is None


def test_a_share_folder_is_parsed() -> None:
    target = smb_store.parse("\\\\files.hospital.example\\의무기록 스캔\\외래\\1층\\")
    assert target is not None
    assert (target.server, target.share) == ("files.hospital.example", "의무기록 스캔")
    assert target.folder == ("외래", "1층")
    assert str(target) == "\\\\files.hospital.example\\의무기록 스캔\\외래\\1층"


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "127.8.8.8", "::1", "0.0.0.0", "169.254.1.1", "::ffff:127.0.0.1"],  # noqa: S104
)
def test_loopback_and_this_server_are_refused(address: str) -> None:
    assert smb_store.blocked(address)


def test_a_name_that_points_to_this_server_is_refused_before_connecting() -> None:
    for host in ("localhost", "127.0.0.1"):
        target = smb_store.parse(f"\\\\{host}\\scan\\opd")
        assert target is not None
        store = SmbStore(target, lambda: Login("a", "b"))
        assert store.probe() == (UNREACHABLE, "SELF_HOST")
        assert store.logged_in is None


# ---------------------------------------------------------------- 접속


@pytest.mark.parametrize(
    "dialect", [Dialects.SMB_3_0_0, Dialects.SMB_3_0_2, Dialects.SMB_3_1_1]
)
def test_smb3_with_encryption(smb: SmbServer, dialect: int) -> None:
    smb.shape.dialect = dialect
    store = connect(smb)
    assert store.probe() == (OK, None)
    store.close()
    # 2.x 는 제안하지 않는다
    assert min(smb.offered) >= Dialects.SMB_3_0_0
    # 협상과 로그인(3개)만 평문이고 그 뒤는 모두 암호화한다
    assert smb.plain == 3 and smb.encrypted > 0
    # 확인용 파일을 남기지 않고, 연 것을 모두 닫는다
    assert list((smb.root / "opd").iterdir()) == [] and smb.handles == {}


@pytest.mark.parametrize("dialect", [Dialects.SMB_3_0_2, Dialects.SMB_3_1_1])
def test_a_server_without_encryption_is_refused_before_login(
    smb: SmbServer, dialect: int
) -> None:
    smb.shape.dialect, smb.shape.encrypt = dialect, False
    store = connect(smb)
    assert store.probe() == (UNREACHABLE, "ENCRYPTION_OFF")
    assert smb.logins == 0 and store.logged_in is None


@pytest.mark.parametrize("how", ["blocked", "not_supported", "offer"])
def test_a_kerberos_only_server_is_not_a_wrong_password(
    smb: SmbServer, how: str
) -> None:
    """계정 거부가 아니므로 다시 로그인하는 간격을 쓰지 않는다"""
    if how == "offer":
        # 협상에서 Kerberos 만 알린다. 계정을 보내지 않고 끝난다
        smb.shape.mechs = ("1.2.840.113554.1.2.2", "1.2.840.48018.1.2.2")
    else:
        smb.shape.refusal = (
            0xC0000418 if how == "blocked" else NtStatus.STATUS_NOT_SUPPORTED
        )
    store = connect(smb)
    assert store.probe() == (UNREACHABLE, "NTLM_REFUSED")
    assert store.logged_in is None and smb.logins == (0 if how == "offer" else 1)


def test_the_ntlm_used_in_the_linux_image_also_connects(
    smb: SmbServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """이미지(리눅스)는 pyspnego 의 파이썬 NTLM 을 쓴다. 시험 서버는 NTLMv2 만 받는다"""
    real = spnego.client

    def python_ntlm(*args: object, **kwargs: object) -> object:
        kwargs["options"] = (
            spnego.NegotiateOptions.use_ntlm | spnego.NegotiateOptions.session_key
        )
        return real(*args, **kwargs)

    monkeypatch.setattr(spnego, "client", python_ntlm)
    store = connect(smb)
    assert store.probe() == (OK, None)
    store.close()


@pytest.mark.parametrize("dialect", [Dialects.SMB_2_0_2, Dialects.SMB_2_1_0])
@pytest.mark.parametrize("forced", [False, True])
def test_smb2_servers_are_refused_before_login(
    smb: SmbServer, dialect: int, forced: bool
) -> None:
    smb.shape.dialect, smb.shape.force_dialect = dialect, forced
    store = connect(smb)
    assert store.probe() == (UNREACHABLE, "SMB_VERSION")
    assert smb.logins == 0 and Commands.SMB2_SESSION_SETUP not in smb.commands


def test_a_server_without_smb2_is_refused(smb: SmbServer) -> None:
    """SMB1 만 아는 서버는 SMB2 협상에 답하지 못한다. 계정을 보내지 않고 끝난다"""
    smb.shape.silent = True
    settings.mediup_intake_smb_timeout_seconds = 2
    started = time.monotonic()
    store = connect(smb)
    status, _ = store.probe()
    assert status == UNREACHABLE and smb.logins == 0
    assert time.monotonic() - started < 15
    # 같은 주기에 다시 접속하지 않는다
    assert store.available()[0] == UNREACHABLE and smb.connections == 1


def test_an_unprotected_answer_is_refused(smb: SmbServer) -> None:
    smb.shape.sign = False
    store = connect(smb)
    status, cause = store.probe()
    assert status == UNREACHABLE and cause in ("SIGNING", "CONNECTION")
    assert Commands.SMB2_CREATE not in smb.commands


def test_guest_and_rejected_logins_are_refused_and_tried_once(smb: SmbServer) -> None:
    wrong = connect(smb, "wrong-" + smb.password[:4])
    assert wrong.probe() == (ACCOUNT, "AUTH") and wrong.logged_in is False
    # 거부된 뒤 같은 저장소로 여러 작업을 해도 로그인은 한 번뿐이다(계정 잠금 방지)
    assert wrong.available() == (ACCOUNT, "AUTH")
    assert wrong.make(("내과",)).status == FAILED
    with pytest.raises(smb_store.StoreError):
        wrong.scan()
    assert smb.logins == 1 and smb.connections == 1

    smb.shape.guest = True
    guest = connect(smb)
    assert guest.probe() == (ACCOUNT, "AUTH")


def test_dfs_shares_and_missing_shares_are_not_followed(smb: SmbServer) -> None:
    smb.shape.dfs = True
    assert connect(smb).probe() == (UNREACHABLE, "DFS")
    assert Commands.SMB2_CREATE not in smb.commands
    smb.shape.dfs = False
    other = connect(smb, path="\\\\127.0.0.1\\other\\opd")
    assert other.probe() == (UNREACHABLE, "SHARE_NOT_FOUND")
    missing = connect(smb, path="\\\\127.0.0.1\\scan\\none")
    assert missing.probe() == (UNREACHABLE, "NOT_FOUND")
    missing.close()


def test_a_closed_port_is_unreachable(
    smb: SmbServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    smb.close()
    assert connect(smb).probe() == (UNREACHABLE, "CONNECTION")


# ---------------------------------------------------------------- 파일 작업


def test_scan_read_move_and_purge(base: Path, store: SmbStore, smb: SmbServer) -> None:
    folder = "내과/김의료_10231/0012345_20270101"
    data = os.urandom(200_000)
    put(base, f"{folder}/a.pdf", data)
    put(base, f"{folder}/Thumbs.db")
    put(base, f"{folder}/.hidden")
    put(base, "_보관/20200101/old.pdf")
    (base / "내과/김의료_10231/0099999_20270101").mkdir()

    files, empty = store.scan()
    parts = tuple(folder.split("/"))
    names = {f.rel for f in files}
    assert (*parts, "a.pdf") in names
    assert not any(n[-1] == ".hidden" or n[0] == "_보관" for n in names)
    assert [e.rel[-1] for e in empty] == ["0099999_20270101"]
    assert store.groups() == 1

    item = next(f for f in files if f.rel[-1] == "a.pdf")
    assert item.size == len(data) and store.read(item) == data
    # 검사한 뒤 바뀐 파일은 읽지도 옮기지도 않는다
    stale = Found(item.rel, item.size, item.mtime_ns + 1_000_000_000)
    assert store.read(stale) is None
    assert store.move(item.rel, ARCHIVE_DIR + "/20200102", stale) is False
    assert (base / folder / "a.pdf").exists()

    # 같은 이름이 있으면 번호를 붙이고 덮어쓰지 않는다
    put(base, f"{ARCHIVE_DIR}/20200102/{folder}/a.pdf", b"first")
    assert store.move(item.rel, ARCHIVE_DIR + "/20200102", item)
    kept = base / ARCHIVE_DIR / "20200102" / folder
    assert (kept / "a.pdf").read_bytes() == b"first"
    assert (kept / "a.1.pdf").read_bytes() == data

    (base / folder / "Thumbs.db").unlink()
    (base / folder / ".hidden").unlink()
    store.prune(parts, lambda p: len(p) <= 2)
    assert not (base / folder).exists() and (base / "내과/김의료_10231").exists()

    assert store.move_dir(empty[0].rel, HOLD_DIR)
    held, held_empty = store.held()
    assert held == [] and [e.rel for e in held_empty] == [empty[0].rel]

    # 보관 기간이 지난 날짜 폴더만 지운다
    today = date.today()
    put(base, f"{ARCHIVE_DIR}/{today:%Y%m%d}/new.pdf")
    put(base, f"{ARCHIVE_DIR}/notes/keep.txt")
    assert store.purge(7, today) == 3
    left = sorted(p.name for p in (base / ARCHIVE_DIR).iterdir())
    assert left == sorted([f"{today:%Y%m%d}", "notes"])
    assert store.purge(7, today + timedelta(days=1)) == 0
    assert smb.handles == {}
    # 받는 곳 하나에 연결 하나, 로그인 한 번으로 끝낸다
    assert smb.connections == 1 and smb.logins == 1
    store.close()
    for _ in range(50):
        if smb.open_connections == 0:
            break
        time.sleep(0.05)
    assert smb.open_connections == 0


def test_doctor_folders_are_made_renamed_and_checked(
    base: Path, store: SmbStore
) -> None:
    assert store.make(("내과", "김의료_10231")).status == CREATED
    assert store.exists(("내과", "김의료_10231")) is True
    assert store.exists(("내과", "없음_1")) is False
    put(base, "내과/김의료_10231/0012345_20270101/a.pdf")
    made = store.rename(("내과", "김의료_10231"), ("내과", "김개명_10231"))
    assert made.status == CREATED
    assert (base / "내과/김개명_10231/0012345_20270101/a.pdf").exists()
    # 옛 폴더가 없으면 새로 만든다
    assert store.rename(("내과", "없음_1"), ("내과", "새이름_1")).status == CREATED
    assert (base / "내과/새이름_1").is_dir()
    for bad in (("내과", ".."), ("내과", "a\\b"), ("내과", "a:b")):
        assert store.make(bad).status == FAILED


def test_links_are_never_followed(base: Path, store: SmbStore, smb: SmbServer) -> None:
    put(base, "내과/김의료_10231/0012345_20270101/a.pdf")
    put(base, "내과/linked/0012345_20270101/b.pdf")
    put(base, "내과/김의료_10231/0012345_20270101/link.pdf")
    smb.shape.links = {
        "opd\\내과\\linked",
        "opd\\내과\\김의료_10231\\0012345_20270101\\link.pdf",
        f"opd\\{ARCHIVE_DIR}",
        "opd\\외과",
    }
    files, _ = store.scan()
    assert [f.rel[-1] for f in files] == ["a.pdf"]
    size = (base / "내과/김의료_10231/0012345_20270101/link.pdf").stat()
    rel = ("내과", "김의료_10231", "0012345_20270101", "link.pdf")
    assert store.read(Found(rel, size.st_size, size.st_mtime_ns)) is None
    inside = ("내과", "linked", "0012345_20270101", "b.pdf")
    assert store.move(inside, HOLD_DIR) is False
    # 보관 폴더를 링크로 바꿔도 옮기거나 지우지 않는다
    old = put(base, f"{ARCHIVE_DIR}/20200101/old.pdf")
    assert store.move(files[0].rel, f"{ARCHIVE_DIR}/20200102", files[0]) is False
    with pytest.raises(smb_store.StoreError, match="LINK"):
        store.purge(1, date.today())
    assert old.exists()
    (base / "외과").mkdir()
    assert store.make(("외과", "박의료_1")).reason == "LINK"
    assert store.exists(("외과",)) is False

    # 받는 곳 자신이나 그 위가 링크여도 열지 않는다
    smb.shape.links = {"opd"}
    linked = connect(smb)
    assert linked.probe() == (UNREACHABLE, "LINK")
    linked.close()
    (smb.root / "opd" / "deep").mkdir()
    below = connect(smb, path=PATH + "\\deep")
    assert below.probe()[0] == UNREACHABLE
    below.close()


def test_missing_rights_are_forbidden(
    base: Path, store: SmbStore, smb: SmbServer
) -> None:
    put(base, "내과/김의료_10231/0012345_20270101/a.pdf")
    smb.shape.no_rename = True
    assert store.probe() == (FORBIDDEN, "PERMISSION")
    assert [p.name for p in base.iterdir()] == ["내과"]
    [item], _ = store.scan()
    assert store.move(item.rel, HOLD_DIR, item) is False and store.denied()
    smb.shape.no_rename, smb.shape.read_only = False, {"opd"}
    fresh = connect(smb)
    assert fresh.available() == (FORBIDDEN, "PERMISSION")
    fresh.close()


def test_library_logs_and_errors_carry_no_values(
    base: Path, smb: SmbServer, caplog: pytest.LogCaptureFixture
) -> None:
    put(base, "내과/김의료_10231/0012345_20270101/검사지.pdf")
    with caplog.at_level(logging.DEBUG):
        store = connect(smb)
        store.scan()
        store.close()
        wrong = "wrong-" + smb.password
        with pytest.raises(smb_store.StoreError) as raised:
            connect(smb, wrong).scan()
    texts = [caplog.text, str(raised.value), repr(raised.value)]
    texts.append(repr(Login(smb.account, smb.password)))
    no_leak(smb.password, *texts)
    for value in (smb.account, "0012345", "검사지", "opd"):
        assert not any(value in text for text in texts)
    assert raised.value.__cause__ is None
