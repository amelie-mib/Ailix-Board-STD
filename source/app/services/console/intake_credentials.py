"""받는 곳 접속 비밀번호 (ADM 03.09 ⑬-1)

비밀번호는 암호문으로 `intake_credentials` 표에만 둔다. 병원 설정과 설정 초안, 정책
이력에는 그 줄을 가리키는 무작위 번호(`credentialRef`)만 남는다. 초안은 새 줄을, 적용
값은 옛 줄을 가리키므로 적용 전에는 새 비밀번호가 쓰이지 않는다. 어느 쪽도 가리키지
않는 줄은 지운다.

암호화 키는 앱 서버의 파일(`MEDIUP_INTAKE_CREDENTIAL_KEY_FILE`)에 둔다. DB · 저장소 ·
로그와 같은 자리에 있으면 백업에 함께 담기므로 쓰지 않는다. 암호문은 기관 · 받는 곳 ·
계정 · 서버 이름을 함께 묶어 다른 기관이나 다른 서버로 옮겨 쓸 수 없다.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import cache
from pathlib import Path
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from sqlalchemy import delete, select, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.console import IntakeCredential
from app.services import clock
from app.services.console import smb_store
from app.services.console.smb_store import Login, SmbStore, Unc

logger = logging.getLogger(__name__)

# 키를 쓸 수 없는 까닭(설치 담당이 고칠 것). 화면에는 문구 하나로 보인다
NO_KEY, KEY_PLACE, KEY_OPEN, KEY_BAD = (
    "KEY_MISSING",
    "KEY_IN_DATA_FOLDER",
    "KEY_FILE_TOO_OPEN",
    "KEY_INVALID",
)
KEY_ID_LENGTH = 16
# [연결 확인]을 통과한 값을 [추가] · [저장]에 쓸 수 있는 시간
VERIFIED = timedelta(minutes=10)


class KeyProblem(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# ---------------------------------------------------------------- 키


def _data_folders() -> list[Path]:
    """백업과 화면이 다루는 자리. 키가 여기 있으면 암호문과 함께 새어 나간다"""
    folders = [Path("data"), Path(settings.page_cache_dir)]
    folders += [Path(r) for r in settings.mediup_intake_roots]
    if settings.upload_dir:
        folders.append(Path(settings.upload_dir))
    if settings.log_file:
        folders.append(Path(settings.log_file).parent)
    url = make_url(settings.database_url)
    if url.get_backend_name() == "sqlite" and url.database not in (None, ":memory:"):
        folders.append(Path(str(url.database)).parent)
    return [f.resolve() for f in folders]


def _keys() -> list[bytes]:
    name = settings.mediup_intake_credential_key_file
    if not name:
        raise KeyProblem(NO_KEY)
    try:
        path = Path(name).resolve(strict=True)
        if any(f == path.parent or f in path.parents for f in _data_folders()):
            raise KeyProblem(KEY_PLACE)
        with path.open("rb") as stream:
            # 소유자 말고는 쓰지 못하고, 같은 그룹이 아니면 읽지도 못해야 한다
            if os.name == "posix" and os.fstat(stream.fileno()).st_mode & 0o027:
                raise KeyProblem(KEY_OPEN)
            raw = stream.read(4096)
    except OSError:
        raise KeyProblem(NO_KEY) from None
    keys = [line.strip() for line in raw.splitlines() if line.strip()]
    try:
        for key in keys:
            Fernet(key)
    except ValueError:
        raise KeyProblem(KEY_BAD) from None
    if not keys:
        raise KeyProblem(KEY_BAD)
    return keys


def key_problem() -> str | None:
    try:
        _keys()
    except KeyProblem as problem:
        return problem.code
    return None


def _key_id(key: bytes) -> str:
    return hashlib.sha256(b"mediup-intake-key\x00" + key).hexdigest()[:KEY_ID_LENGTH]


# ---------------------------------------------------------------- 암호문


def _binding(row: IntakeCredential, server: str) -> list[str]:
    return [row.tenant, row.source_ref, row.account, server.lower()]


async def save(
    db: AsyncSession,
    tenant: str,
    source_ref: str,
    login: Login,
    server: str,
    who: str,
) -> str:
    """새 줄로 저장하고 번호를 돌려준다. 키가 없으면 `KeyProblem`"""
    keys = _keys()
    row = IntakeCredential(
        ref=str(uuid4()),
        tenant=tenant,
        source_ref=source_ref,
        account=login.account,
        key_id=_key_id(keys[0]),
        changed_at=clock.now(),
        changed_by=who,
        failures=0,
    )
    row.ciphertext = (
        Fernet(keys[0])
        .encrypt(json.dumps([_binding(row, server), login.password]).encode())
        .decode()
    )
    db.add(row)
    await db.flush()
    return row.ref


def unlock(row: IntakeCredential, tenant: str, source_ref: str, server: str) -> Login:
    """`KeyProblem` 이면 풀 수 없다. 화면에서 비밀번호를 다시 입력해야 한다"""
    crypt = MultiFernet([Fernet(k) for k in _keys()])
    try:
        bound, password = json.loads(crypt.decrypt(row.ciphertext.encode()))
    except (InvalidToken, ValueError, TypeError):
        raise KeyProblem(KEY_BAD) from None
    if (row.tenant, row.source_ref) != (tenant, source_ref) or bound != _binding(
        row, server
    ):
        raise KeyProblem(KEY_BAD)
    return Login(row.account, str(password))


def readable(row: IntakeCredential, server: str) -> bool:
    """지금 키로 풀 수 있는지. 아니면 비밀번호를 다시 입력해야 한다"""
    try:
        unlock(row, row.tenant, row.source_ref, server)
    except KeyProblem:
        return False
    return True


async def find(
    db: AsyncSession, tenant: str, source_ref: str, ref: str | None
) -> IntakeCredential | None:
    """그 기관의 그 받는 곳 줄만. 번호가 다른 곳 것이면 없는 것으로 본다"""
    if not ref:
        return None
    found: IntakeCredential | None = await db.scalar(
        select(IntakeCredential).where(
            IntakeCredential.ref == ref,
            IntakeCredential.tenant == tenant,
            IntakeCredential.source_ref == source_ref,
        )
    )
    return found


async def sweep(db: AsyncSession, tenant: str, used: set[str]) -> None:
    """적용 값도 설정 초안도 가리키지 않는 비밀번호를 지운다"""
    await db.flush()
    await db.execute(
        delete(IntakeCredential).where(
            IntakeCredential.tenant == tenant, IntakeCredential.ref.not_in(used)
        )
    )


# ---------------------------------------------------------------- 접속


@dataclass
class Opened:
    """저장된 비밀번호로 연 저장소. 끝난 뒤 로그인 결과를 그 줄에 적는다"""

    store: SmbStore
    ref: str | None = None
    failures: int = 0


async def open_store(
    db: AsyncSession,
    tenant: str,
    source_ref: str,
    target: Unc,
    ref: str | None,
    *,
    force: bool = False,
) -> Opened:
    """인증 실패 간격 안이면 접속하지 않는 저장소를 준다. force 는 사람이 누른 확인"""
    row = await find(db, tenant, source_ref, ref)
    if row is None:
        return Opened(_held(target, smb_store.NO_SECRET))
    try:
        login = unlock(row, tenant, source_ref, target.server)
    except KeyProblem:
        return Opened(_held(target, smb_store.NO_SECRET))
    waiting = row.retry_at is not None and clock.aware(row.retry_at) > clock.now()
    if waiting and not force:
        return Opened(_held(target, smb_store.AUTH_WAIT))
    return Opened(SmbStore(target, lambda: login), row.ref, row.failures)


def _held(target: Unc, cause: str) -> SmbStore:
    return SmbStore(target, lambda: Login("", ""), hold=cause)


def next_try(failures: int, now: datetime) -> datetime:
    """실패할수록 간격을 늘린다. 마지막 값 뒤로는 그 간격을 되풀이한다"""
    steps = settings.mediup_intake_auth_retry_minutes
    return now + timedelta(minutes=steps[min(failures, len(steps)) - 1])


async def settle(db: AsyncSession, opened: Opened) -> None:
    """로그인 결과를 적는다. 커밋은 부르는 쪽"""
    result = opened.store.logged_in
    if opened.ref is None or result is None or (result and not opened.failures):
        return
    failures = 0 if result else opened.failures + 1
    await db.execute(
        update(IntakeCredential)
        .where(IntakeCredential.ref == opened.ref)
        .values(
            failures=failures,
            retry_at=next_try(failures, clock.now()) if failures else None,
        )
        .execution_options(synchronize_session=False)
    )


# ---------------------------------------------------------------- 연결 확인 기억


@cache
def _process_key() -> bytes:
    """키 파일이 없는 설치에서 [연결 확인]만 할 때 쓰는 이 프로세스의 임시 키"""
    return secrets.token_bytes(32)


def _seal(key: bytes, fields: list[str | None], until: int) -> str:
    derived = hmac.new(key, b"mediup-intake-verification", hashlib.sha256).digest()
    body = json.dumps([*fields, until], ensure_ascii=False).encode()
    return (
        base64.urlsafe_b64encode(hmac.new(derived, body, hashlib.sha256).digest())
        .rstrip(b"=")
        .decode()
    )


def _signing_key() -> bytes:
    try:
        return _keys()[0]
    except KeyProblem:
        return _process_key()


def verified(
    tenant: str, actor: str, source_ref: str | None, path: str, login: Login | None
) -> str:
    """[연결 확인]을 통과한 값의 표식. 값 자체와 비밀번호는 들어 있지 않다"""
    until = int((clock.now() + VERIFIED).timestamp())
    fields = [tenant, actor, source_ref, path, *_pair(login)]
    return f"{until}.{_seal(_signing_key(), fields, until)}"


def is_verified(
    token: str | None,
    tenant: str,
    actor: str,
    source_ref: str | None,
    path: str,
    login: Login | None,
) -> bool:
    """같은 사람이 같은 값으로 방금 확인했는지"""
    head, _, seal = (token or "").partition(".")
    if not head.isdigit() or len(head) > 12 or not seal.isascii():
        return False
    until = int(head)
    if until <= clock.now().timestamp():
        return False
    fields = [tenant, actor, source_ref, path, *_pair(login)]
    return hmac.compare_digest(seal, _seal(_signing_key(), fields, until))


def _pair(login: Login | None) -> list[str | None]:
    return [login.account, login.password] if login else [None, None]
