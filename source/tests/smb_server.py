"""시험용 SMB3 서버 (합성 폴더 하나만 공유한다)

받는 곳 직접 접속(`app.services.console.smb_store`)을 소켓과
프로토콜까지 실제로 시험한다.
서명, 암호화, 키 유도, NTLM 검증, 공유 모드를 규격(MS-SMB2)대로 하되 이 저장소에서 만든
것이라 병원 파일 서버나 Samba 를 대신 확인해 주지는 않는다. 루프백에만 열린다.
"""

import hashlib
import os
import secrets
import socket
import struct
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import spnego
from cryptography.hazmat.primitives import cmac, hashes
from cryptography.hazmat.primitives.ciphers import aead, algorithms
from cryptography.hazmat.primitives.kdf.kbkdf import KBKDFHMAC, CounterLocation, Mode
from smbprotocol.connection import (
    Capabilities,
    Ciphers,
    Dialects,
    HashAlgorithms,
    NegotiateContextType,
    SecurityMode,
    SigningAlgorithms,
    SMB2EncryptionCapabilities,
    SMB2NegotiateContextRequest,
    SMB2NegotiateResponse,
    SMB2PreauthIntegrityCapabilities,
    SMB2SigningCapabilities,
    SMB3NegotiateRequest,
)
from smbprotocol.file_info import (
    FileAttributes,
    FileDirectoryInformation,
    FileInformationClass,
)
from smbprotocol.header import (
    Commands,
    NtStatus,
    Smb2Flags,
    SMB2HeaderRequest,
    SMB2HeaderResponse,
)
from smbprotocol.ioctl import (
    CtlCode,
    SMB2IOCTLRequest,
    SMB2IOCTLResponse,
    SMB2ValidateNegotiateInfoResponse,
)
from smbprotocol.open import (
    CreateDisposition,
    CreateOptions,
    SMB2CloseRequest,
    SMB2CloseResponse,
    SMB2CreateRequest,
    SMB2CreateResponse,
    SMB2QueryDirectoryRequest,
    SMB2QueryDirectoryResponse,
    SMB2ReadRequest,
    SMB2ReadResponse,
    SMB2SetInfoRequest,
    SMB2SetInfoResponse,
)
from smbprotocol.session import (
    SessionFlags,
    SMB2SessionSetupRequest,
    SMB2SessionSetupResponse,
)
from smbprotocol.tree import (
    ShareCapabilities,
    SMB2TreeConnectRequest,
    SMB2TreeConnectResponse,
)
from spnego._spnego import NegTokenInit

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
STATUS_DIRECTORY_NOT_EMPTY = 0xC0000101
READING, WRITING, DELETING = 0x1 | 0x20, 0x2 | 0x4, 0x10000


@dataclass
class Shape:
    """서버가 어떻게 굴지"""

    dialect: int = Dialects.SMB_3_1_1
    encrypt: bool = True
    # False 면 서명도 암호화도 없이 답한다(중간에서 바꿔치기)
    sign: bool = True
    # 규격을 어기고 제안하지 않은 버전으로 답한다(다운그레이드 공격)
    force_dialect: bool = False
    guest: bool = False
    dfs: bool = False
    silent: bool = False
    # 계정을 받아들이지 않는다. 되풀이하면 실제 병원에서는 계정이 잠긴다
    reject: bool = False
    # 로그인을 이 상태로 거절한다(NTLM 을 막은 서버)
    refusal: int = 0
    # 협상에서 알리는 로그인 방식(OID). 비우면 알리지 않는다
    mechs: tuple[str, ...] = ()
    # 링크(재분석 지점)로 보일 경로. 공유 안의 전체 이름
    links: set[str] = field(default_factory=set)
    # 쓰기 · 옮기기 권한이 없는 폴더(그 아래 포함)
    read_only: set[str] = field(default_factory=set)
    # 옮기기(이름 바꾸기)만 막힌 공유
    no_rename: bool = False


@dataclass(eq=False)
class _Handle:
    name: str
    access: int
    sharing: int
    listed: bool = False
    delete: bool = False


class _Refused(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(hex(status))
        self.status = status


def _kdf(key: bytes, label: bytes, context: bytes) -> bytes:
    return KBKDFHMAC(
        algorithm=hashes.SHA256(),
        mode=Mode.CounterMode,
        length=16,
        rlen=4,
        llen=4,
        location=CounterLocation.BeforeFixed,
        label=label,
        context=context,
        fixed=None,
    ).derive(key)


class SmbServer:
    def __init__(self, root: Path, account: str, password: str, store: Path) -> None:
        self.root = root
        self.account = account
        self.password = password
        self.shape = Shape()
        # 로그인 시도와 받은 요청(시험이 세어 본다)
        self.logins = 0
        self.commands: list[int] = []
        self.offered: list[int] = []
        self.encrypted = 0
        self.plain = 0
        self.connections = 0
        self.open_connections = 0
        self.handles: dict[bytes, _Handle] = {}
        self._lock = threading.RLock()
        # 윈도우 클라이언트는 도메인을 '.' 으로 보낸다
        store.write_text(
            f":{account}:{password}\n.:{account}:{password}\n", encoding="utf-8"
        )
        self._sock = socket.create_server(("127.0.0.1", 0))
        self.port = int(self._sock.getsockname()[1])
        self._live: list[socket.socket] = []
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self) -> None:
        try:
            # 리눅스는 accept 가 기다리는 소켓을 닫아도 접속을 더 받는다
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._sock.close()
        for sock in self._live:
            sock.close()

    def _accept(self) -> None:
        while True:
            try:
                sock, _ = self._sock.accept()
            except OSError:
                return
            self._live.append(sock)
            self.connections += 1
            threading.Thread(target=self._serve, args=(sock,), daemon=True).start()

    def _serve(self, sock: socket.socket) -> None:
        self.open_connections += 1
        try:
            _Peer(self, sock).run()
        except OSError:
            pass
        finally:
            self.open_connections -= 1
            sock.close()

    # ---- 파일

    def path(self, name: str) -> Path:
        return self.root.joinpath(*name.split("\\")) if name else self.root

    def attributes(self, name: str) -> int:
        path = self.path(name)
        found = (
            FileAttributes.FILE_ATTRIBUTE_DIRECTORY
            if path.is_dir()
            else FileAttributes.FILE_ATTRIBUTE_NORMAL
        )
        if name in self.shape.links:
            found |= FileAttributes.FILE_ATTRIBUTE_REPARSE_POINT
        return int(found)

    def guarded(self, name: str) -> bool:
        return any(
            name == top or name.startswith(top + "\\") for top in self.shape.read_only
        )

    def create(self, request: Any) -> tuple[bytes, _Handle]:
        name = request["buffer_path"].get_value()
        if isinstance(name, bytes):
            name = name.decode("utf-16-le")
        access = int(request["desired_access"].get_value())
        sharing = int(request["share_access"].get_value())
        options = int(request["create_options"].get_value())
        disposition = int(request["create_disposition"].get_value())
        path = self.path(name)
        with self._lock:
            parts = name.split("\\")
            for i in range(1, len(parts)):
                # 중간 경로가 링크면 서버는 따라가지 않고 클라이언트에 알린다
                if "\\".join(parts[:i]) in self.shape.links:
                    raise _Refused(NtStatus.STATUS_STOPPED_ON_SYMLINK)
            if name in self.shape.links and not (
                options & CreateOptions.FILE_OPEN_REPARSE_POINT
            ):
                raise _Refused(NtStatus.STATUS_STOPPED_ON_SYMLINK)
            folder = bool(options & CreateOptions.FILE_DIRECTORY_FILE)
            exists = path.exists()
            making = not exists and disposition != CreateDisposition.FILE_OPEN
            if self.guarded(name) and (making or access & (WRITING | DELETING)):
                raise _Refused(NtStatus.STATUS_ACCESS_DENIED)
            if exists and disposition == CreateDisposition.FILE_CREATE:
                raise _Refused(NtStatus.STATUS_OBJECT_NAME_COLLISION)
            if not exists:
                if not path.parent.is_dir():
                    raise _Refused(NtStatus.STATUS_OBJECT_PATH_NOT_FOUND)
                if not making:
                    raise _Refused(NtStatus.STATUS_OBJECT_NAME_NOT_FOUND)
                path.mkdir() if folder else path.touch()
            if folder and not path.is_dir():
                raise _Refused(NtStatus.STATUS_NOT_A_DIRECTORY)
            if options & CreateOptions.FILE_NON_DIRECTORY_FILE and path.is_dir():
                raise _Refused(0xC00000BA)
            self._share_check(name, access, sharing)
            handle = _Handle(name, access, sharing)
            file_id = secrets.token_bytes(16)
            self.handles[file_id] = handle
            return file_id, handle

    def _share_check(self, name: str, access: int, sharing: int) -> None:
        """먼저 연 쪽과 나중에 연 쪽이 서로 허용해야 열린다(윈도우 공유 모드)"""
        wants = [bool(access & bits) for bits in (READING, WRITING, DELETING)]
        if not any(wants):
            return
        for other in self.handles.values():
            if other.name.lower() != name.lower():
                continue
            has = [bool(other.access & bits) for bits in (READING, WRITING, DELETING)]
            for i, bit in enumerate((1, 2, 4)):
                if (wants[i] and any(has) and not other.sharing & bit) or (
                    has[i] and not sharing & bit
                ):
                    raise _Refused(NtStatus.STATUS_SHARING_VIOLATION)

    def finish(self, file_id: bytes) -> None:
        with self._lock:
            handle = self.handles.pop(file_id, None)
            if handle is None or not handle.delete:
                return
            path = self.path(handle.name)
            path.rmdir() if path.is_dir() else path.unlink(missing_ok=True)

    def set_info(self, handle: _Handle, kind: int, raw: bytes) -> None:
        with self._lock:
            if not handle.access & DELETING:
                raise _Refused(NtStatus.STATUS_ACCESS_DENIED)
            path = self.path(handle.name)
            if kind == FileInformationClass.FILE_DISPOSITION_INFORMATION:
                if path.is_dir() and any(path.iterdir()):
                    raise _Refused(STATUS_DIRECTORY_NOT_EMPTY)
                handle.delete = raw[0] == 1
                return
            if kind != FileInformationClass.FILE_RENAME_INFORMATION:
                raise _Refused(NtStatus.STATUS_NOT_SUPPORTED)
            size = struct.unpack("<L", raw[16:20])[0]
            name = raw[20 : 20 + size].decode("utf-16-le")
            target = self.path(name)
            if self.shape.no_rename or self.guarded(name):
                raise _Refused(NtStatus.STATUS_ACCESS_DENIED)
            if target.exists() and not raw[0]:
                raise _Refused(NtStatus.STATUS_OBJECT_NAME_COLLISION)
            below = handle.name.lower() + "\\"
            if any(h.name.lower().startswith(below) for h in self.handles.values()):
                raise _Refused(NtStatus.STATUS_ACCESS_DENIED)
            path.rename(target)
            handle.name = name


class _Peer:
    """연결 하나"""

    def __init__(self, server: SmbServer, sock: socket.socket) -> None:
        self.server = server
        self.sock = sock
        self.guid = uuid4()
        self.hash = b"\x00" * 64
        self.session = 0
        self.keys: dict[str, bytes] = {}
        self.ready = False
        self.auth: Any = None

    # ---- 전송

    def _exactly(self, size: int) -> bytes:
        data = b""
        while len(data) < size:
            part = self.sock.recv(size - len(data))
            if not part:
                raise OSError
            data += part
        return data

    def _mix(self, message: bytes) -> None:
        self.hash = hashlib.sha512(self.hash + message).digest()

    def _sign(self, raw: bytes, message_id: int, *, response: bool) -> bytes:
        body = raw[:48] + b"\x00" * 16 + raw[64:]
        if self.server.shape.dialect >= Dialects.SMB_3_1_1:
            nonce = struct.pack("<QL", message_id, 1 if response else 0)
            return aead.AESGCM(self.keys["sign"]).encrypt(nonce, b"", body)
        mac = cmac.CMAC(algorithms.AES(self.keys["sign"]))
        mac.update(body)
        return mac.finalize()

    def _cipher(self, key: str) -> tuple[Any, int]:
        if self.server.shape.dialect >= Dialects.SMB_3_1_1:
            return aead.AESGCM(self.keys[key]), 12
        return aead.AESCCM(self.keys[key]), 11

    def run(self) -> None:
        while True:
            size = struct.unpack(">L", self._exactly(4))[0]
            raw = self._exactly(size)
            if self.server.shape.silent:
                continue
            secure = raw[:4] == b"\xfdSMB"
            if secure:
                self.server.encrypted += 1
                cipher, length = self._cipher("in")
                raw = cipher.decrypt(
                    raw[20 : 20 + length], raw[52:] + raw[4:20], raw[20:52]
                )
            else:
                self.server.plain += 1
            header = SMB2HeaderRequest()
            header.unpack(raw)
            message_id = header["message_id"].get_value()
            if self.ready and not secure:
                assert raw[48:64] == self._sign(raw, message_id, response=False)
            command = header["command"].get_value()
            self.server.commands.append(command)
            try:
                status, body = self._answer(command, header["data"].get_value(), raw)
            except _Refused as refused:
                status, body = refused.status, b"\x09" + b"\x00" * 8
            self._reply(command, message_id, header, status, body, secure)

    def _reply(
        self,
        command: int,
        message_id: int,
        asked: Any,
        status: int,
        body: bytes,
        secure: bool,
    ) -> None:
        header = SMB2HeaderResponse()
        header["credit_charge"] = 1
        header["status"] = status
        header["command"] = command
        header["credit_response"] = 64
        header["message_id"] = message_id
        header["tree_id"] = asked["tree_id"].get_value()
        header["session_id"] = self.session
        header["data"] = body
        flags = Smb2Flags.SMB2_FLAGS_SERVER_TO_REDIR
        shape = self.server.shape
        sign = self.ready and not secure and shape.sign
        if sign:
            flags |= Smb2Flags.SMB2_FLAGS_SIGNED
        header["flags"] = flags
        raw = header.pack()
        if command == Commands.SMB2_NEGOTIATE or (
            command == Commands.SMB2_SESSION_SETUP
            and status == NtStatus.STATUS_MORE_PROCESSING_REQUIRED
        ):
            self._mix(raw)
        if sign:
            raw = raw[:48] + self._sign(raw, message_id, response=True) + raw[64:]
        if secure and shape.sign:
            cipher, length = self._cipher("out")
            nonce = os.urandom(length)
            head = nonce.ljust(16, b"\x00") + struct.pack(
                "<LHHQ", len(raw), 0, 1, self.session
            )
            sealed = cipher.encrypt(nonce, raw, head)
            raw = b"\xfdSMB" + sealed[-16:] + head + sealed[:-16]
        self.sock.sendall(struct.pack(">L", len(raw)) + raw)

    # ---- 명령

    def _answer(self, command: int, data: bytes, raw: bytes) -> tuple[int, bytes]:
        if command == Commands.SMB2_NEGOTIATE:
            return 0, self._negotiate(data, raw)
        if command == Commands.SMB2_SESSION_SETUP:
            return self._login(data, raw)
        if command == Commands.SMB2_TREE_CONNECT:
            return 0, self._tree(data)
        if command == Commands.SMB2_IOCTL:
            return 0, self._validate(data)
        if command == Commands.SMB2_CREATE:
            return 0, self._create(data)
        if command == Commands.SMB2_CLOSE:
            return 0, self._close(data)
        if command == Commands.SMB2_QUERY_DIRECTORY:
            return 0, self._list(data)
        if command == Commands.SMB2_READ:
            return 0, self._read(data)
        if command == Commands.SMB2_SET_INFO:
            request = SMB2SetInfoRequest()
            request.unpack(data)
            handle = self._handle(request["file_id"].get_value())
            self.server.set_info(
                handle,
                request["file_info_class"].get_value(),
                request["buffer"].get_value(),
            )
            return 0, SMB2SetInfoResponse().pack()
        if command in (Commands.SMB2_LOGOFF, Commands.SMB2_TREE_DISCONNECT):
            return 0, struct.pack("<HH", 4, 0)
        raise _Refused(NtStatus.STATUS_NOT_SUPPORTED)

    def _capabilities(self) -> int:
        shape = self.server.shape
        old = shape.encrypt and Dialects.SMB_3_0_0 <= shape.dialect < Dialects.SMB_3_1_1
        return int(Capabilities.SMB2_GLOBAL_CAP_ENCRYPTION) if old else 0

    def _security(self) -> int:
        return int(SecurityMode.SMB2_NEGOTIATE_SIGNING_ENABLED)

    def _negotiate(self, data: bytes, raw: bytes) -> bytes:
        shape = self.server.shape
        request = SMB3NegotiateRequest()
        request.unpack(data)
        self.server.offered = list(request["dialects"].get_value())
        if shape.dialect not in self.server.offered and not shape.force_dialect:
            raise _Refused(NtStatus.STATUS_NOT_SUPPORTED)
        self._mix(raw)
        reply = SMB2NegotiateResponse()
        reply["security_mode"] = self._security()
        reply["dialect_revision"] = shape.dialect
        reply["server_guid"] = self.guid
        reply["capabilities"] = self._capabilities()
        for name in ("max_transact_size", "max_read_size", "max_write_size"):
            reply[name] = 65536
        reply["system_time"] = datetime.now(UTC)
        reply["server_start_time"] = datetime.now(UTC)
        reply["buffer"] = (
            NegTokenInit(mech_types=list(shape.mechs)).pack() if shape.mechs else b""
        )
        if shape.dialect >= Dialects.SMB_3_1_1:
            pre = SMB2PreauthIntegrityCapabilities()
            pre["hash_algorithms"] = [HashAlgorithms.SHA_512]
            pre["salt"] = os.urandom(32)
            seal = SMB2EncryptionCapabilities()
            seal["ciphers"] = [Ciphers.AES_128_GCM if shape.encrypt else 0]
            sign = SMB2SigningCapabilities()
            sign["signing_algorithms"] = [SigningAlgorithms.AES_GMAC]
            found = []
            for kind, body in (
                (NegotiateContextType.SMB2_PREAUTH_INTEGRITY_CAPABILITIES, pre),
                (NegotiateContextType.SMB2_ENCRYPTION_CAPABILITIES, seal),
                (NegotiateContextType.SMB2_SIGNING_CAPABILITIES, sign),
            ):
                one = SMB2NegotiateContextRequest()
                one["context_type"] = kind
                one["data"] = body
                found.append(one)
            reply["negotiate_context_list"] = found
        return bytes(reply.pack())

    def _login(self, data: bytes, raw: bytes) -> tuple[int, bytes]:
        request = SMB2SessionSetupRequest()
        request.unpack(data)
        self._mix(raw)
        shape = self.server.shape
        if self.auth is None:
            self.session = secrets.randbits(48) | 1
            self.auth = spnego.server(
                protocol="ntlm",
                options=spnego.NegotiateOptions.use_ntlm
                | spnego.NegotiateOptions.session_key,
            )
        else:
            self.server.logins += 1
            if shape.refusal:
                raise _Refused(shape.refusal)
            if shape.reject:
                raise _Refused(NtStatus.STATUS_LOGON_FAILURE)
        try:
            token = self.auth.step(request["buffer"].get_value())
        except spnego.exceptions.SpnegoError:
            raise _Refused(NtStatus.STATUS_LOGON_FAILURE) from None
        reply = SMB2SessionSetupResponse()
        reply["buffer"] = token or b""
        if not self.auth.complete:
            return NtStatus.STATUS_MORE_PROCESSING_REQUIRED, bytes(reply.pack())
        if shape.guest:
            reply["session_flags"] = SessionFlags.SMB2_SESSION_FLAG_IS_GUEST
        key = self.auth.session_key[:16]
        if shape.dialect >= Dialects.SMB_3_1_1:
            self.keys = {
                "sign": _kdf(key, b"SMBSigningKey\x00", self.hash),
                "in": _kdf(key, b"SMBC2SCipherKey\x00", self.hash),
                "out": _kdf(key, b"SMBS2CCipherKey\x00", self.hash),
            }
        else:
            self.keys = {
                "sign": _kdf(key, b"SMB2AESCMAC\x00", b"SmbSign\x00"),
                "in": _kdf(key, b"SMB2AESCCM\x00", b"ServerIn \x00"),
                "out": _kdf(key, b"SMB2AESCCM\x00", b"ServerOut\x00"),
            }
        self.ready = True
        return 0, bytes(reply.pack())

    def _tree(self, data: bytes) -> bytes:
        request = SMB2TreeConnectRequest()
        request.unpack(data)
        name = request["buffer"].get_value()
        text = name.decode("utf-16-le") if isinstance(name, bytes) else name
        if text.rsplit("\\", 1)[-1].lower() != "scan":
            raise _Refused(NtStatus.STATUS_BAD_NETWORK_NAME)
        reply = SMB2TreeConnectResponse()
        reply["share_type"] = 1
        if self.server.shape.dfs:
            reply["capabilities"] = ShareCapabilities.SMB2_SHARE_CAP_DFS
        reply["maximal_access"] = 0x1F01FF
        return bytes(reply.pack())

    def _validate(self, data: bytes) -> bytes:
        request = SMB2IOCTLRequest()
        request.unpack(data)
        if request["ctl_code"].get_value() != CtlCode.FSCTL_VALIDATE_NEGOTIATE_INFO:
            raise _Refused(NtStatus.STATUS_NOT_SUPPORTED)
        info = SMB2ValidateNegotiateInfoResponse()
        info["capabilities"] = self._capabilities()
        info["guid"] = self.guid
        info["security_mode"] = self._security()
        info["dialect"] = self.server.shape.dialect
        reply = SMB2IOCTLResponse()
        reply["ctl_code"] = CtlCode.FSCTL_VALIDATE_NEGOTIATE_INFO
        reply["file_id"] = b"\xff" * 16
        reply["output_offset"] = 112
        reply["output_count"] = len(info)
        reply["buffer"] = info.pack()
        return bytes(reply.pack())

    def _handle(self, file_id: bytes) -> _Handle:
        found = self.server.handles.get(file_id)
        if found is None:
            raise _Refused(NtStatus.STATUS_FILE_CLOSED)
        return found

    def _facts(self, reply: Any, name: str) -> None:
        path = self.server.path(name)
        stat = path.stat()
        when = EPOCH + timedelta(microseconds=stat.st_mtime_ns // 1000)
        for key in ("creation_time", "last_access_time", "last_write_time"):
            reply[key] = when
        reply["change_time"] = when
        reply["end_of_file"] = 0 if path.is_dir() else stat.st_size
        reply["file_attributes"] = self.server.attributes(name)

    def _create(self, data: bytes) -> bytes:
        request = SMB2CreateRequest()
        request.unpack(data)
        file_id, handle = self.server.create(request)
        reply = SMB2CreateResponse()
        reply["create_action"] = 1
        reply["file_id"] = file_id
        self._facts(reply, handle.name)
        return bytes(reply.pack())

    def _close(self, data: bytes) -> bytes:
        request = SMB2CloseRequest()
        request.unpack(data)
        file_id = request["file_id"].get_value()
        handle = self._handle(file_id)
        reply = SMB2CloseResponse()
        if request["flags"].get_value() & 1:
            reply["flags"] = 1
            self._facts(reply, handle.name)
        else:
            for key in ("creation_time", "last_access_time", "last_write_time"):
                reply[key] = EPOCH
            reply["change_time"] = EPOCH
        self.server.finish(file_id)
        return bytes(reply.pack())

    def _list(self, data: bytes) -> bytes:
        request = SMB2QueryDirectoryRequest()
        request.unpack(data)
        handle = self._handle(request["file_id"].get_value())
        if not handle.access & 1:
            raise _Refused(NtStatus.STATUS_ACCESS_DENIED)
        if handle.listed:
            raise _Refused(NtStatus.STATUS_NO_MORE_FILES)
        handle.listed = True
        rows = []
        for name in [".", "..", *sorted(os.listdir(self.server.path(handle.name)))]:
            row = FileDirectoryInformation()
            inside = f"{handle.name}\\{name}" if handle.name else name
            self._facts(row, handle.name if name in (".", "..") else inside)
            row["file_name"] = name.encode("utf-16-le")
            rows.append(bytes(row.pack()))
        body = b""
        for i, raw in enumerate(rows):
            if i < len(rows) - 1:
                raw = raw.ljust(-(-len(raw) // 8) * 8, b"\x00")
                raw = struct.pack("<L", len(raw)) + raw[4:]
            body += raw
        reply = SMB2QueryDirectoryResponse()
        reply["buffer"] = body
        return bytes(reply.pack())

    def _read(self, data: bytes) -> bytes:
        request = SMB2ReadRequest()
        request.unpack(data)
        handle = self._handle(request["file_id"].get_value())
        start = request["offset"].get_value()
        with self.server.path(handle.name).open("rb") as stream:
            stream.seek(start)
            part = stream.read(request["length"].get_value())
        if not part:
            raise _Refused(NtStatus.STATUS_END_OF_FILE)
        reply = SMB2ReadResponse()
        reply["data_offset"] = 80
        reply["buffer"] = part
        return bytes(reply.pack())


@contextmanager
def serving(
    root: Path, account: str, password: str, store: Path
) -> Iterator[SmbServer]:
    """`store` 는 합성 계정 파일. pyspnego 가 환경 변수 NTLM_USER_FILE 로 찾는다"""
    server = SmbServer(root, account, password, store)
    try:
        yield server
    finally:
        server.close()
