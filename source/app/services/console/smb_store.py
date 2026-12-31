"""받는 곳에 SMB3 로 바로 접속하는 저장소 (ADM 03.09 ⑬-1)

`\\\\서버\\공유\\폴더` 를 서버에 연결해 두지 않고 앱이 직접 연다. 지키는 것:

- SMB 3.0 이상만 쓴다. 2.x 는 제안하지 않고, 협상 결과도 계정을 보내기 전에 다시 본다.
- 모든 응답에 서명이나 암호화가 있어야 한다. 서버가 암호화를 지원하면 늘 암호화한다.
- 인증은 NTLMv2 만 쓴다. 손님(guest) 접속은 거부한다.
- 재분석 지점(링크)과 DFS 로 다른 위치를 따라가지 않는다. 경로 요소를 하나씩 열어
  링크인지 보고, 일하는 동안 열어 둬 다른 폴더로 바꿔치지 못하게 한다.
- 이 서버 자신과 루프백, 관리 공유(C$ · ADMIN$ · IPC$ 등)는 열지 않는다.
- 라이브러리 예외와 로그에는 계정 · 경로 · 파일명이 들어 있어 밖으로 내보내지 않는다.
  실패는 상태와 원인 코드(`StoreError`)로만 올린다.
"""

import ipaddress
import logging
import os
import re
import socket
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import uuid4

from smbprotocol.connection import Connection, Dialects, SigningAlgorithms
from smbprotocol.exceptions import SMBAuthenticationError, SMBResponseException
from smbprotocol.file_info import (
    FileAttributes,
    FileDispositionInformation,
    FileInformationClass,
    FileRenameInformation,
)
from smbprotocol.header import Commands, NtStatus, Smb2Flags
from smbprotocol.open import (
    CreateDisposition,
    CreateOptions,
    DirectoryAccessMask,
    FilePipePrinterAccessMask,
    ImpersonationLevel,
    Open,
    ShareAccess,
    SMB2SetInfoRequest,
)
from smbprotocol.session import Session
from smbprotocol.tree import TreeConnect

from app.config import settings
from app.services.console.intake_store import (
    ACCOUNT,
    ARCHIVE_DIR,
    CREATED,
    FAILED,
    FORBIDDEN,
    HOLD_DIR,
    INVALID_CHARS,
    OK,
    PASSWORD,
    UNREACHABLE,
    Found,
    Made,
    Parts,
    expired_day,
    numbered,
    usable,
)

PORT = 445
CHUNK = 64 * 1024
# 서버가 이상한 목록을 돌려줘도 끝없이 읽지 않는다
MAX_ENTRIES, MAX_DEPTH = 200_000, 16
HOST = re.compile(r"[A-Za-z0-9]([A-Za-z0-9._-]{0,251}[A-Za-z0-9])?")
ADMIN_SHARE = re.compile(
    r"([a-z]\$|admin\$|ipc\$|print\$|fax\$|sysvol|netlogon)", re.IGNORECASE
)
# 원인 코드. 화면에는 상태만 보이고 이 코드는 감사 기록에 남는다
AUTH, AUTH_WAIT, NO_SECRET = "AUTH", "AUTH_WAIT", "CREDENTIAL_UNREADABLE"
SELF, LINK, DFS = "SELF_HOST", "LINK", "DFS"
DIALECT, SIGNING, LOST = "SMB_VERSION", "SIGNING", "CONNECTION"
# 병원 전산 담당자가 파일 서버 설정을 바꿔야 하는 원인. [연결 확인]이 따로 알린다
NO_NTLM, NO_ENCRYPTION = "NTLM_REFUSED", "ENCRYPTION_OFF"
NOT_FOUND, EXISTS, MANY = "NOT_FOUND", "EXISTS", "TOO_MANY_ENTRIES"

# STATUS_LOGON_FAILURE 와 같은 뜻의 로그온 거부. 되풀이하면 계정이 잠긴다
LOGON_FAILED = frozenset(
    {
        NtStatus.STATUS_LOGON_FAILURE,
        NtStatus.STATUS_WRONG_PASSWORD,
        NtStatus.STATUS_PASSWORD_EXPIRED,
        NtStatus.STATUS_ACCESS_DENIED,
        0xC0000064,  # NO_SUCH_USER
        0xC000006E,  # ACCOUNT_RESTRICTION
        0xC000006F,  # INVALID_LOGON_HOURS
        0xC0000070,  # INVALID_WORKSTATION
        0xC0000072,  # ACCOUNT_DISABLED
        0xC000015B,  # LOGON_TYPE_NOT_GRANTED
        0xC0000193,  # ACCOUNT_EXPIRED
        0xC0000224,  # PASSWORD_MUST_CHANGE
        0xC0000234,  # ACCOUNT_LOCKED_OUT
        0xC0000413,  # AUTHENTICATION_FIREWALL_FAILED
    }
)
# 서버가 NTLM 자체를 받지 않는다(Kerberos 만 허용). 계정 거부가 아니라 잠길 일이 없다
NTLM_REFUSED = frozenset(
    {
        0xC0000418,  # NTLM_BLOCKED
        NtStatus.STATUS_NOT_SUPPORTED,
    }
)
# 서버가 협상에서 알리는 로그인 방식 목록 속 NTLM(OID 1.3.6.1.4.1.311.2.2.10)
NTLM_OID = bytes.fromhex("060a2b06010401823702020a")
DENIED = frozenset(
    {
        NtStatus.STATUS_ACCESS_DENIED,
        NtStatus.STATUS_PRIVILEGE_NOT_HELD,
        NtStatus.STATUS_CANNOT_DELETE,
    }
)
MISSING = frozenset(
    {
        NtStatus.STATUS_OBJECT_NAME_NOT_FOUND,
        NtStatus.STATUS_OBJECT_PATH_NOT_FOUND,
        NtStatus.STATUS_NO_SUCH_FILE,
        NtStatus.STATUS_NOT_FOUND,
    }
)
CAUSES = {
    NtStatus.STATUS_STOPPED_ON_SYMLINK: LINK,
    NtStatus.STATUS_PATH_NOT_COVERED: DFS,
    NtStatus.STATUS_DFS_UNAVAILABLE: DFS,
    NtStatus.STATUS_BAD_NETWORK_NAME: "SHARE_NOT_FOUND",
    NtStatus.STATUS_SHARING_VIOLATION: "BUSY",
    NtStatus.STATUS_OBJECT_NAME_COLLISION: EXISTS,
    NtStatus.STATUS_NOT_A_DIRECTORY: "NOT_A_DIRECTORY",
    NtStatus.STATUS_DISK_FULL: "DISK_FULL",
}

_DIR = CreateOptions.FILE_DIRECTORY_FILE | CreateOptions.FILE_OPEN_REPARSE_POINT
_FILE = CreateOptions.FILE_NON_DIRECTORY_FILE | CreateOptions.FILE_OPEN_REPARSE_POINT
_LOOK = DirectoryAccessMask.FILE_READ_ATTRIBUTES | DirectoryAccessMask.SYNCHRONIZE
_LIST = _LOOK | DirectoryAccessMask.FILE_LIST_DIRECTORY
_WRITE = (
    _LIST
    | DirectoryAccessMask.FILE_ADD_FILE
    | DirectoryAccessMask.FILE_ADD_SUBDIRECTORY
)
_READ = (
    FilePipePrinterAccessMask.FILE_READ_DATA
    | FilePipePrinterAccessMask.FILE_READ_ATTRIBUTES
    | FilePipePrinterAccessMask.SYNCHRONIZE
)
_DELETE = (
    FilePipePrinterAccessMask.DELETE
    | FilePipePrinterAccessMask.FILE_READ_ATTRIBUTES
    | FilePipePrinterAccessMask.SYNCHRONIZE
)
# 지우기 · 이름 바꾸기를 허용하지 않고 열어 두면 그 폴더를 링크로 바꿔칠 수 없다
_PIN = ShareAccess.FILE_SHARE_READ | ShareAccess.FILE_SHARE_WRITE
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def quiet() -> None:
    """라이브러리 로그를 끈다. 계정 이름, 공유 경로, 파일명을 그대로 적는다"""
    for name in ("smbprotocol", "spnego", "sspilib"):
        log = logging.getLogger(name)
        log.handlers[:] = [logging.NullHandler()]
        log.propagate = False
        log.setLevel(logging.CRITICAL + 1)
        for child in list(logging.Logger.manager.loggerDict):
            if child.startswith(name + "."):
                logging.getLogger(child).setLevel(logging.NOTSET)


quiet()


class StoreError(Exception):
    """받는 곳에서 난 실패. 서버 이름 · 경로 · 계정 없이 상태와 원인 코드만 싣는다"""

    def __init__(self, status: str, cause: str, *, fatal: bool = False) -> None:
        super().__init__(cause)
        self.status = status
        self.cause = cause
        # 연결 자체가 끝났다. 같은 저장소로는 다시 접속하지 않는다
        self.fatal = fatal


# ---------------------------------------------------------------- 경로


@dataclass(frozen=True)
class Unc:
    server: str
    share: str
    folder: Parts

    def __str__(self) -> str:
        return "\\\\" + "\\".join((self.server, self.share, *self.folder))


def is_unc(path: str) -> bool:
    return path.startswith("\\\\")


def parse(path: str) -> Unc | None:
    """`\\\\서버\\공유\\폴더` 만 받는다. 폴더 없는 공유, 상위 폴더, 관리 공유는 거부"""
    if not is_unc(path) or len(path) > 260:
        return None
    server, *rest = path[2:].rstrip("\\").split("\\")
    if len(rest) < 2 or not HOST.fullmatch(server) or ".." in server:
        return None
    share, *folder = rest
    if not usable(share) or ADMIN_SHARE.fullmatch(share):
        return None
    if len(folder) > MAX_DEPTH or not all(usable(p) for p in folder):
        return None
    return Unc(server, share, tuple(folder))


def _own(address: str) -> bool:
    """이 서버의 주소인지. 그 주소로 나가는 길의 내 쪽 주소가 같으면 자기 자신이다"""
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    with socket.socket(family, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect((address, PORT))
        except OSError:
            return False
        return str(probe.getsockname()[0]).split("%")[0] == address.split("%")[0]


def blocked(address: str) -> bool:
    """루프백, 이 서버 자신, 한 대의 서버를 가리키지 않는 주소"""
    ip = ipaddress.ip_address(address.split("%")[0])
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return (
        ip.is_loopback
        or ip.is_unspecified
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or _own(str(ip))
    )


def resolve(server: str) -> str:
    """접속할 주소 하나. 확인한 주소로만 접속해 이름이 다른 곳을 가리켜도 막는다"""
    try:
        found = socket.getaddrinfo(server, PORT, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise StoreError(UNREACHABLE, "NAME", fatal=True) from None
    addresses = [str(item[4][0]) for item in found]
    if not addresses:
        raise StoreError(UNREACHABLE, "NAME", fatal=True)
    if any(blocked(a) for a in addresses):
        raise StoreError(UNREACHABLE, SELF, fatal=True)
    return addresses[0]


# ---------------------------------------------------------------- 연결


class _Unsigned(Exception):
    """서명도 암호화도 없는 응답"""


class _Link(Connection):  # type: ignore[misc]
    """응답마다 서명이나 암호화를 요구하고, 끝없이 기다리거나 링크를 따라가지 않는다"""

    def __init__(self, address: str, timeout: float) -> None:
        super().__init__(uuid4(), address, PORT, require_signing=True)
        self.limit = timeout

    def receive(
        self,
        request: Any,
        wait: bool = True,
        timeout: float | None = None,
        resolve_symlinks: bool = True,
    ) -> Any:
        return super().receive(
            request, wait=wait, timeout=timeout or self.limit, resolve_symlinks=False
        )

    def verify_signature(
        self, header: Any, session_id: int, force: bool = False
    ) -> None:
        session = self.session_table.get(session_id)
        if (
            not force
            and session is not None
            and header["command"].get_value() != Commands.SMB2_SESSION_SETUP
            and header["message_id"].get_value() != 0xFFFFFFFFFFFFFFFF
        ):
            # 여기로 오는 것은 암호화하지 않은 응답뿐이다
            pending = header["status"].get_value() == NtStatus.STATUS_PENDING
            signed = header["flags"].has_flag(Smb2Flags.SMB2_FLAGS_SIGNED)
            if session.encrypt_data or not (signed or pending):
                raise _Unsigned
        super().verify_signature(header, session_id, force)


def _status(error: SMBResponseException) -> int:
    return int(error.status)


def translate(error: BaseException) -> StoreError:
    """라이브러리 예외를 상태와 원인 코드로 바꾼다. 원문은 버린다"""
    if isinstance(error, StoreError):
        return error
    if isinstance(error, SMBResponseException):
        code = _status(error)
        if code in DENIED:
            return StoreError(FORBIDDEN, "PERMISSION")
        if code in MISSING:
            return StoreError(UNREACHABLE, NOT_FOUND)
        if code in CAUSES:
            return StoreError(UNREACHABLE, CAUSES[code])
        return StoreError(UNREACHABLE, f"STATUS_{code:08X}")
    if isinstance(error, _Unsigned):
        return StoreError(UNREACHABLE, SIGNING, fatal=True)
    return StoreError(UNREACHABLE, LOST, fatal=True)


@contextmanager
def _translated() -> Iterator[None]:
    try:
        yield
    except Exception as error:  # noqa: BLE001
        raise translate(error) from None


@dataclass(frozen=True)
class Login:
    account: str
    password: str

    def __repr__(self) -> str:
        return "Login(***)"


class _Share:
    """로그인까지 끝난 공유 하나"""

    def __init__(self, target: Unc, login: Login, timeout: int) -> None:
        self.link = _Link(resolve(target.server), timeout)
        try:
            self._connect(target, login, timeout)
        except BaseException:
            self.close(polite=False)
            raise

    def _connect(self, target: Unc, login: Login, timeout: int) -> None:
        # pyspnego 의 파이썬 NTLM 은 이 값이 3 이상일 때 NTLMv2 응답만 보낸다
        os.environ["LM_COMPAT_LEVEL"] = "5"
        try:
            # SMB 2.x 의 서명 방식을 빼면 라이브러리가 2.x 를 제안하지 않는다
            self.link.connect(
                timeout=timeout,
                preferred_signing_algos=[
                    SigningAlgorithms.AES_GMAC,
                    SigningAlgorithms.AES_CMAC,
                ],
            )
        except SMBResponseException:
            # 3.x 를 모르는 서버는 맞는 버전이 없다고 거절한다
            raise StoreError(UNREACHABLE, DIALECT, fatal=True) from None
        self.link.transport._sock.settimeout(timeout)
        if self.link.dialect < Dialects.SMB_3_0_0:
            raise StoreError(UNREACHABLE, DIALECT, fatal=True)
        if not self.link.supports_encryption:
            raise StoreError(UNREACHABLE, NO_ENCRYPTION, fatal=True)
        offered = self.link.gss_negotiate_token
        if offered and NTLM_OID not in offered:
            raise StoreError(UNREACHABLE, NO_NTLM, fatal=True)
        self.session = Session(
            self.link,
            login.account,
            login.password,
            require_encryption=True,
            hostname_override=target.server,
            auth_protocol="ntlm",
        )
        try:
            self.session.connect()
        except SMBAuthenticationError:
            raise StoreError(ACCOUNT, AUTH, fatal=True) from None
        except SMBResponseException as error:
            if _status(error) in NTLM_REFUSED:
                raise StoreError(UNREACHABLE, NO_NTLM, fatal=True) from None
            if _status(error) in LOGON_FAILED:
                raise StoreError(ACCOUNT, AUTH, fatal=True) from None
            raise StoreError(UNREACHABLE, LOST, fatal=True) from None
        except Exception as error:
            if self.session.session_id is None:
                # 손님으로 받아들인 서버. 계정이 맞지 않는다는 뜻이다
                raise StoreError(ACCOUNT, AUTH, fatal=True) from None
            raise translate(error) from None
        self.tree = TreeConnect(self.session, f"\\\\{target.server}\\{target.share}")
        try:
            self.tree.connect(require_secure_negotiate=True)
        except SMBResponseException as error:
            failed = translate(error)
            raise StoreError(failed.status, failed.cause, fatal=True) from None
        if self.tree.is_dfs_share:
            raise StoreError(UNREACHABLE, DFS, fatal=True)

    def close(self, *, polite: bool = True) -> None:
        for close in (True, False) if polite else (False,):
            try:
                self.link.disconnect(close, timeout=self.link.limit)
                return
            except Exception:  # noqa: BLE001, S112
                continue


# ---------------------------------------------------------------- 파일 작업


@dataclass(frozen=True)
class _Entry:
    name: str
    size: int
    mtime_ns: int
    attributes: int

    @property
    def link(self) -> bool:
        return bool(self.attributes & FileAttributes.FILE_ATTRIBUTE_REPARSE_POINT)

    @property
    def folder(self) -> bool:
        return bool(self.attributes & FileAttributes.FILE_ATTRIBUTE_DIRECTORY)

    @property
    def hidden(self) -> bool:
        """숨김 · 시스템 파일(Thumbs.db, desktop.ini)과 점으로 시작하는 이름"""
        flags = (
            FileAttributes.FILE_ATTRIBUTE_HIDDEN | FileAttributes.FILE_ATTRIBUTE_SYSTEM
        )
        return self.name.startswith(".") or bool(self.attributes & flags)


def _ns(when: datetime) -> int:
    if when.tzinfo is None:
        # 라이브러리가 읽지 못한 시각. 표현할 수 있는 가장 늦은 값으로 온다
        when = when.replace(tzinfo=UTC)
    return (when - _EPOCH) // timedelta(microseconds=1) * 1000


def _same(handle: Open, item: Found) -> bool:
    return (handle.end_of_file, _ns(handle.last_write_time)) == (
        item.size,
        item.mtime_ns,
    )


class SmbStore:
    """받는 곳 하나의 연결. 처음 쓸 때 접속하고 `close` 가 끊는다

    접속에 실패하면 그 결과를 기억해 같은 주기에 다시 로그인하지 않는다.
    """

    def __init__(
        self, target: Unc, login: Callable[[], Login], *, hold: str | None = None
    ) -> None:
        self._target = target
        self._login = login
        self._share: _Share | None = None
        self._lock = threading.RLock()
        self._denied = False
        # 접속하지 않을 까닭(인증 실패 간격, 풀 수 없는 비밀번호)
        self._failed = (
            StoreError(PASSWORD if hold == NO_SECRET else ACCOUNT, hold, fatal=True)
            if hold
            else None
        )
        # 이번 로그인 결과. None 이면 로그인까지 가지 않았다
        self.logged_in: bool | None = None
        self.patience = settings.mediup_intake_smb_timeout_seconds * 3.0

    # ---- 연결

    def _ready(self) -> _Share:
        if self._failed is not None:
            raise self._failed
        if self._share is None:
            try:
                with _translated():
                    self._share = _Share(
                        self._target,
                        self._login(),
                        settings.mediup_intake_smb_timeout_seconds,
                    )
                self.logged_in = True
            except StoreError as error:
                if error.cause == AUTH:
                    self.logged_in = False
                self._failed = StoreError(error.status, error.cause, fatal=True)
                raise self._failed from None
        return self._share

    @contextmanager
    def _work(self) -> Iterator[_Share]:
        """잠그고, 라이브러리 예외를 바꾸고, 끊긴 연결을 다시 쓰지 않는다"""
        with self._lock:
            share = self._ready()
            try:
                with _translated():
                    yield share
            except StoreError as error:
                if error.fatal:
                    self._failed = error
                    self._drop(polite=False)
                elif error.status == FORBIDDEN:
                    self._denied = True
                raise

    def _drop(self, *, polite: bool) -> None:
        share, self._share = self._share, None
        if share is not None:
            share.close(polite=polite)

    def close(self) -> None:
        if self._lock.acquire(timeout=settings.mediup_intake_smb_timeout_seconds):
            try:
                self._drop(polite=True)
            finally:
                self._lock.release()
            return
        # 응답 없는 요청을 기다리는 스레드가 잡고 있다. 소켓을 닫아 깨운다
        share = self._share
        if share is not None:
            share.close(polite=False)

    # ---- 열기

    def _name(self, parts: Parts) -> str:
        """공유 안의 전체 경로. 받는 곳 바깥을 가리키는 이름은 만들지 않는다"""
        for part in parts:
            if part in ("", ".", "..") or any(c in part for c in '\\/:*?"<>|\x00'):
                raise StoreError(UNREACHABLE, "NAME_INVALID")
        return "\\".join((*self._target.folder, *parts))

    @contextmanager
    def _handle(
        self,
        share: _Share,
        name: str,
        access: int,
        options: int,
        *,
        sharing: int = _PIN,
        disposition: int = CreateDisposition.FILE_OPEN,
    ) -> Iterator[Open]:
        handle = Open(share.tree, name)
        handle.create(
            ImpersonationLevel.Impersonation,
            access,
            FileAttributes.FILE_ATTRIBUTE_NORMAL
            if options & CreateOptions.FILE_NON_DIRECTORY_FILE
            else FileAttributes.FILE_ATTRIBUTE_DIRECTORY,
            sharing,
            disposition,
            options,
        )
        try:
            if handle.file_attributes & FileAttributes.FILE_ATTRIBUTE_REPARSE_POINT:
                raise StoreError(UNREACHABLE, LINK)
            yield handle
        finally:
            if share.link.transport.connected:
                try:
                    handle.close()
                except SMBResponseException:
                    pass

    @contextmanager
    def _above(self, share: _Share, name: str) -> Iterator[Open]:
        """받는 곳보다 위의 폴더. 목록 권한이 없는 계정도 있어 속성만으로도 연다"""
        handle = self._handle(share, name, _LIST, _DIR)
        try:
            opened = handle.__enter__()
        except SMBResponseException as error:
            if _status(error) != NtStatus.STATUS_ACCESS_DENIED:
                raise
            handle = self._handle(share, name, _LOOK, _DIR)
            opened = handle.__enter__()
        try:
            yield opened
        finally:
            handle.__exit__(None, None, None)

    @contextmanager
    def _folder(
        self,
        share: _Share,
        parts: Parts = (),
        *,
        access: int = _LIST,
        create: bool = False,
    ) -> Iterator[Open]:
        """공유 바로 아래부터 요소를 하나씩 열어 링크를 막고, 쓰는 동안 열어 둔다"""
        self._name(parts)
        whole = (*self._target.folder, *parts)
        depth = len(self._target.folder)

        @contextmanager
        def nested(i: int) -> Iterator[Open]:
            name = "\\".join(whole[: i + 1])
            last = i == len(whole) - 1
            if i < depth - 1:
                step = self._above(share, name)
            else:
                step = self._handle(
                    share,
                    name,
                    access if last else _LIST,
                    _DIR,
                    disposition=CreateDisposition.FILE_OPEN_IF
                    if create and i >= depth
                    else CreateDisposition.FILE_OPEN,
                )
            with step as handle:
                if last:
                    yield handle
                else:
                    with nested(i + 1) as inner:
                        yield inner

        with nested(0) as opened:
            yield opened

    @staticmethod
    def _entries(folder: Open) -> list[_Entry]:
        found: list[_Entry] = []
        while True:
            try:
                rows = folder.query_directory(
                    "*",
                    FileInformationClass.FILE_DIRECTORY_INFORMATION,
                    flags=0,
                    max_output=CHUNK,
                )
            except SMBResponseException as error:
                if _status(error) in (
                    NtStatus.STATUS_NO_MORE_FILES,
                    NtStatus.STATUS_NO_SUCH_FILE,
                ):
                    return found
                raise
            for row in rows:
                # 짝이 맞지 않는 글자가 든 이름은 열 때 '없음'이 되어 그 파일만 남는다
                name = row["file_name"].get_value().decode("utf-16-le", "replace")
                if name in ("", ".", "..") or any(c in name for c in "\\/:\x00"):
                    continue
                found.append(
                    _Entry(
                        name,
                        int(row["end_of_file"].get_value()),
                        _ns(row["last_write_time"].get_value()),
                        int(row["file_attributes"].get_value()),
                    )
                )
            if len(found) > MAX_ENTRIES:
                raise StoreError(UNREACHABLE, MANY)

    @staticmethod
    def _set(share: _Share, handle: Open, info: Any) -> None:
        request = SMB2SetInfoRequest()
        request["info_type"] = info.INFO_TYPE
        request["file_info_class"] = info.INFO_CLASS
        request["file_id"] = handle.file_id
        request["buffer"] = info
        sent = share.link.send(
            request, share.session.session_id, share.tree.tree_connect_id
        )
        share.link.receive(sent)

    def _delete(self, share: _Share, handle: Open) -> None:
        info = FileDispositionInformation()
        info["delete_pending"] = True
        self._set(share, handle, info)

    def _rename_to(self, share: _Share, handle: Open, target: str) -> None:
        info = FileRenameInformation()
        info["replace_if_exists"] = False
        info["file_name"] = target
        self._set(share, handle, info)

    def _rmdir(self, share: _Share, parts: Parts) -> None:
        with self._handle(
            share,
            self._name(parts),
            _DELETE,
            _DIR,
            sharing=_PIN | ShareAccess.FILE_SHARE_DELETE,
        ) as handle:
            self._delete(share, handle)

    # ---- Store

    def available(self) -> tuple[str, str | None]:
        """받는 곳을 읽고 쓸 권한으로 열어 본다. 파일은 만들지 않는다"""
        try:
            with self._work() as share, self._folder(share, access=_WRITE):
                return OK, None
        except StoreError as error:
            return error.status, error.cause

    def probe(self) -> tuple[str, str | None]:
        try:
            with self._work() as share, self._folder(share, access=_WRITE) as base:
                self._entries(base)
                name = f".mediup-check-{uuid4().hex}"
                with self._handle(
                    share,
                    self._name((name,)),
                    _DELETE | FilePipePrinterAccessMask.FILE_WRITE_DATA,
                    _FILE,
                    disposition=CreateDisposition.FILE_CREATE,
                ) as handle:
                    try:
                        self._rename_to(share, handle, self._name((name + ".moved",)))
                    finally:
                        self._delete(share, handle)
        except StoreError as error:
            return error.status, error.cause
        return OK, None

    def denied(self) -> bool:
        return self._denied

    def scan(self) -> tuple[list[Found], list[Found]]:
        return self._scan((), skip_mediup=True)

    def held(self) -> tuple[list[Found], list[Found]]:
        try:
            files, empty = self._scan((HOLD_DIR,), skip_mediup=False)
        except StoreError as error:
            if error.cause != NOT_FOUND:
                raise
            return [], []
        return (
            [Found(f.rel[1:], f.size, f.mtime_ns) for f in files],
            [Found(e.rel[1:], 0, e.mtime_ns) for e in empty],
        )

    def _scan(
        self, under: Parts, *, skip_mediup: bool
    ) -> tuple[list[Found], list[Found]]:
        files: list[Found] = []
        empty: list[Found] = []

        def walk(share: _Share, folder: Open, here: Parts, mtime_ns: int) -> None:
            if len(here) > MAX_DEPTH or len(files) > MAX_ENTRIES:
                raise StoreError(UNREACHABLE, MANY)
            entries = self._entries(folder)
            folders = [
                e
                for e in entries
                if e.folder
                and not e.hidden
                and not (skip_mediup and not here and e.name[:1] == "_")
            ]
            shown = [e for e in entries if not e.folder and not e.hidden]
            for e in shown:
                if not e.link:
                    files.append(Found((*here, e.name), e.size, e.mtime_ns))
            if len(here) > len(under) and not folders and not shown:
                empty.append(Found(here, 0, mtime_ns))
            for e in folders:
                # 링크 폴더에는 들어가지 않는다
                if e.link:
                    continue
                child = (*here, e.name)
                try:
                    with self._handle(share, self._name(child), _LIST, _DIR) as inner:
                        walk(share, inner, child, e.mtime_ns)
                except SMBResponseException as error:
                    # 그 사이 지워졌거나 다른 사람이 옮기는 폴더는 다음 주기에 본다
                    if _status(error) not in (
                        *MISSING,
                        NtStatus.STATUS_SHARING_VIOLATION,
                    ):
                        raise

        with self._work() as share, self._folder(share, under) as top:
            walk(share, top, under, 0)
        return files, empty

    def groups(self) -> int:
        files, _ = self.scan()
        return len({f.rel[:-1] for f in files if len(f.rel) > 1})

    def read(self, item: Found) -> bytes | None:
        try:
            with (
                self._work() as share,
                self._folder(share, item.rel[:-1]),
                # 쓰는 중이면 열리지 않고, 읽는 동안은 다른 사람이 쓰지 못한다
                self._handle(
                    share,
                    self._name(item.rel),
                    _READ,
                    _FILE,
                    sharing=ShareAccess.FILE_SHARE_READ,
                ) as handle,
            ):
                if not _same(handle, item):
                    return None
                step = min(CHUNK, share.link.max_read_size)
                data = bytearray()
                while len(data) < item.size:
                    part = handle.read(len(data), min(step, item.size - len(data)))
                    if not part:
                        return None
                    data += part
                handle.close(get_attributes=True)
                return bytes(data) if _same(handle, item) else None
        except StoreError:
            return None

    def move(self, rel: Parts, into: str, expected: Found | None = None) -> bool:
        folder = (*into.split("/"), *rel[:-1])
        try:
            with (
                self._work() as share,
                self._folder(share, rel[:-1]),
                self._folder(share, folder, access=_WRITE, create=True),
                self._handle(
                    share,
                    self._name(rel),
                    _DELETE,
                    _FILE,
                    sharing=ShareAccess.FILE_SHARE_READ,
                ) as handle,
            ):
                if expected and not _same(handle, expected):
                    return False
                for target in numbered(rel[-1]):
                    try:
                        self._rename_to(share, handle, self._name((*folder, target)))
                        return True
                    except SMBResponseException as error:
                        if _status(error) != NtStatus.STATUS_OBJECT_NAME_COLLISION:
                            raise
        except StoreError:
            return False
        return False

    def move_dir(self, rel: Parts, into: str) -> bool:
        try:
            with (
                self._work() as share,
                self._folder(share, rel[:-1]),
                self._folder(share, (*into.split("/"), *rel), create=True),
            ):
                self._rmdir(share, rel)
        except StoreError:
            return False
        return True

    def prune(self, parts: Parts, keep: Callable[[Parts], bool]) -> None:
        while parts and not keep(parts):
            try:
                with self._work() as share, self._folder(share, parts[:-1]):
                    self._rmdir(share, parts)
            except StoreError:
                return
            parts = parts[:-1]

    def purge(self, keep_days: int, today: date) -> int:
        removed = 0

        def clear(share: _Share, folder: Open, here: Parts) -> None:
            nonlocal removed
            if len(here) > MAX_DEPTH + 2:
                raise StoreError(UNREACHABLE, MANY)
            for entry in self._entries(folder):
                child = (*here, entry.name)
                if entry.link:
                    # 보관 폴더에 MediUp 은 링크를 만들지 않는다. 손대지 않고 멈춘다
                    raise StoreError(UNREACHABLE, LINK)
                if entry.folder:
                    with self._handle(share, self._name(child), _LIST, _DIR) as inner:
                        clear(share, inner, child)
                    self._rmdir(share, child)
                    continue
                with self._handle(share, self._name(child), _DELETE, _FILE) as handle:
                    self._delete(share, handle)
                removed += 1

        try:
            with self._work() as share, self._folder(share, (ARCHIVE_DIR,)) as root:
                for entry in self._entries(root):
                    if (
                        entry.link
                        or not entry.folder
                        or not expired_day(entry.name, keep_days, today)
                    ):
                        continue
                    day = (ARCHIVE_DIR, entry.name)
                    with self._handle(share, self._name(day), _LIST, _DIR) as inner:
                        clear(share, inner, day)
                    self._rmdir(share, day)
        except StoreError as error:
            if error.cause != NOT_FOUND:
                raise
        return removed

    def make(self, parts: Parts) -> Made:
        try:
            with self._work() as share, self._folder(share, parts, create=True):
                return Made(CREATED)
        except StoreError as error:
            return Made(FAILED, error.cause[:32])

    def rename(self, old: Parts, new: Parts) -> Made:
        if old[:-1] != new[:-1] or not usable(new[-1]):
            return Made(FAILED, INVALID_CHARS)
        if not usable(old[-1]):
            return self.make(new)
        try:
            with (
                self._work() as share,
                self._folder(share, old[:-1]),
                self._handle(
                    share,
                    self._name(old),
                    _DELETE,
                    _DIR,
                    sharing=_PIN | ShareAccess.FILE_SHARE_DELETE,
                ) as handle,
            ):
                self._rename_to(share, handle, self._name(new))
                return Made(CREATED)
        except StoreError as error:
            if error.cause in (NOT_FOUND, EXISTS):
                return self.make(new)
            return Made(FAILED, error.cause[:32])

    def exists(self, parts: Parts) -> bool | None:
        try:
            with self._work() as share, self._folder(share, parts):
                return True
        except StoreError as error:
            if error.cause in (NOT_FOUND, "NOT_A_DIRECTORY", LINK):
                return False
            return None
