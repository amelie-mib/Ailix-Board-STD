"""받는 곳의 파일 작업 틀 (ADM 03.09)

감시(watcher), 담당의 폴더(folders), 연결 확인(intake)은 이 틀로만 받는 곳을 만진다.
`LocalStore` 는 설치 때 서버에 연결해 둔 폴더(`MEDIUP_INTAKE_ROOTS` 아래)이고, 병원
공유 폴더에 바로 접속하는 방식은 `smb_store.SmbStore` 다. 모든 메서드는 막히는 입출력을
하므로 이벤트 루프가 아니라 스레드에서 부른다.
"""

import os
import shutil
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from hashlib import sha256
from pathlib import Path, PurePosixPath
from typing import Protocol
from uuid import uuid4

from app.config import settings

# 받는 곳 상태(API-ADM-INTAKE-02)
OK, UNREACHABLE, FORBIDDEN = "OK", "UNREACHABLE", "FORBIDDEN"
# 병원 공유 폴더(SMB)만: 접근 계정이 거부됨, 저장된 비밀번호를 풀 수 없음
ACCOUNT, PASSWORD = "ACCOUNT_CHECK", "PASSWORD_AGAIN"
# 받는 곳 바로 아래의 MediUp 폴더. 진료과 이름은 밑줄로 시작할 수 없다
HOLD_DIR = "_확인 필요"
ARCHIVE_DIR = "_보관"
CHECK_SECONDS = 10
# 폴더 만들기 결과(folders 의 폴더 상태와 같은 값)
CREATED, FAILED = "CREATED", "FAILED"
INVALID_CHARS = "INVALID_CHARS"
# 폴더 이름으로 쓸 수 없는 글자(03.09a 예외 '같은 이름')
BAD_CHARS = frozenset('\\/:*?"<>|')

Parts = tuple[str, ...]


@dataclass(frozen=True)
class Found:
    rel: Parts
    size: int
    mtime_ns: int

    def fingerprint(self, source_ref: str) -> str:
        raw = f"{source_ref}\x00{'/'.join(self.rel)}\x00{self.size}\x00{self.mtime_ns}"
        return sha256(raw.encode()).hexdigest()


@dataclass(frozen=True)
class Made:
    status: str
    reason: str | None = None
    error_ref: str | None = None


def usable(name: str) -> bool:
    """폴더 이름으로 쓸 수 있다. 앞뒤 공백, 끝의 마침표, 제어 문자도 막는다"""
    return bool(
        name
        and name not in (".", "..")
        and name == name.strip()
        and not name.endswith(".")
        and not any(c in BAD_CHARS or ord(c) < 32 for c in name)
    )


def numbered(name: str) -> Iterator[str]:
    """옮길 자리에 같은 이름이 있으면 뒤에 번호를 붙인다"""
    yield name
    path = PurePosixPath(name)
    n = 1
    while True:
        yield f"{path.stem}.{n}{path.suffix}"
        n += 1


def expired_day(name: str, keep_days: int, today: date) -> bool:
    """보관 기간이 지난 날짜 폴더(YYYYMMDD). 다른 이름은 건드리지 않는다"""
    try:
        stamp = datetime.strptime(name, "%Y%m%d").date()
    except ValueError:
        return False
    return (today - stamp).days >= keep_days


class Store(Protocol):
    """받는 곳 하나. 경로는 받는 곳 기준의 이름 묶음이고 바깥으로 나가지 않는다"""

    # 한 번의 폴더 작업을 기다리는 초
    patience: float

    def available(self) -> tuple[str, str | None]:
        """읽을 수 있는지. (상태, 원인 코드)"""

    def probe(self) -> tuple[str, str | None]:
        """읽고, 파일을 만들어 옮긴 뒤 지워 본다(연결 확인)"""

    def denied(self) -> bool:
        """이번에 쓰는 동안 옮기기 · 만들기 권한이 모자랐는지"""

    def scan(self) -> tuple[list[Found], list[Found]]:
        """(일반 파일, 빈 폴더). 링크 · 장치 · 숨김과 MediUp 폴더는 뺀다"""

    def held(self) -> tuple[list[Found], list[Found]]:
        """확인 필요 폴더에 남은 (파일, 빈 폴더)"""

    def groups(self) -> int:
        """아직 읽지 않은 파일이 있는 폴더 수"""

    def read(self, item: Found) -> bytes | None:
        """검사한 파일이 바뀌면 None"""

    def move(self, rel: Parts, into: str, expected: Found | None = None) -> bool:
        """받는 곳 안의 MediUp 폴더로 옮긴다. 검사한 뒤 바뀌었으면 옮기지 않는다"""

    def move_dir(self, rel: Parts, into: str) -> bool:
        """빈 폴더를 MediUp 폴더로 옮긴다"""

    def prune(self, parts: Parts, keep: Callable[[Parts], bool]) -> None:
        """파일을 옮겨 비게 된 폴더를 지운다"""

    def purge(self, keep_days: int, today: date) -> int:
        """보관 기간이 지난 날짜 폴더를 지운다. 지운 파일 수"""

    def make(self, parts: Parts) -> Made: ...

    def rename(self, old: Parts, new: Parts) -> Made:
        """같은 진료과에서 이름만 바뀌면 폴더 이름을 바꾼다. 옛 폴더가 없으면 만든다"""

    def exists(self, parts: Parts) -> bool | None:
        """있으면 True, 없으면 False, 받는 곳이 응답하지 않으면 None"""

    def close(self) -> None: ...


# ---------------------------------------------------------------- 서버 폴더


def roots() -> list[Path]:
    return [Path(r).resolve() for r in settings.mediup_intake_roots]


def allowed(path: str) -> Path | None:
    """설치 때 허용한 위치 아래면 실제 경로, 아니면 None. 바깥으로 가는 링크도 막는다"""
    # `\\서버\공유` 는 서버 폴더가 아니다. 윈도우에서 접속 계정 없이 열리지 않게 한다
    if not path or "\x00" in path or path.startswith("\\\\"):
        return None
    try:
        resolved = Path(path).resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    for root in roots():
        if resolved == root or root in resolved.parents:
            return resolved
    return None


@contextmanager
def directory(base: Path, parts: Parts = (), *, create: bool = False) -> Iterator[int]:
    """받는 곳 안에서만 작업한다. 검사 뒤 링크로 바뀌어도 각 경로 요소를 다시 연다."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(base.anchor or ".", flags)
    try:
        existing = base.relative_to(base.anchor or ".").parts
        for i, part in enumerate((*existing, *parts)):
            if part in ("", ".", "..") or "/" in part:
                raise OSError("invalid directory")
            if create and i >= len(existing):
                try:
                    os.mkdir(part, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


class LocalStore:
    """앱 서버에 연결된 폴더. 경로 요소마다 링크를 따라가지 않고 다시 연다"""

    patience: float = CHECK_SECONDS

    def __init__(self, path: str | Path) -> None:
        self._path = str(path)
        self._base: Path | None = None

    @property
    def base(self) -> Path | None:
        if self._base is None:
            self._base = allowed(self._path)
        return self._base

    def _open(self) -> Path:
        if self.base is None:
            raise FileNotFoundError("intake source")
        return self.base

    def available(self) -> tuple[str, str | None]:
        if self.base is None:
            return UNREACHABLE, "OUTSIDE_ROOTS"
        try:
            ready = self.base.is_dir()
        except OSError as error:
            return UNREACHABLE, type(error).__name__
        return (OK, None) if ready else (UNREACHABLE, "NOT_A_DIRECTORY")

    def probe(self) -> tuple[str, str | None]:
        status, cause = self.available()
        if status != OK:
            return status, cause
        try:
            with directory(self._open()) as parent:
                with os.scandir(parent) as entries:
                    next(entries, None)
                name = f".mediup-check-{uuid4().hex}"
                moved = name + ".moved"
                os.close(
                    os.open(
                        name,
                        os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                        0o600,
                        dir_fd=parent,
                    )
                )
                try:
                    os.rename(name, moved, src_dir_fd=parent, dst_dir_fd=parent)
                except OSError:
                    os.unlink(name, dir_fd=parent)
                    raise
                os.unlink(moved, dir_fd=parent)
        except PermissionError:
            return FORBIDDEN, "PERMISSION"
        except FileNotFoundError:
            return UNREACHABLE, "NOT_FOUND"
        except OSError as error:
            return UNREACHABLE, type(error).__name__
        return OK, None

    def denied(self) -> bool:
        return False

    def scan(self) -> tuple[list[Found], list[Found]]:
        return self._scan(self._open(), skip_mediup=True)

    def held(self) -> tuple[list[Found], list[Found]]:
        hold = self._open() / HOLD_DIR
        return self._scan(hold, skip_mediup=False) if hold.is_dir() else ([], [])

    @staticmethod
    def _scan(base: Path, *, skip_mediup: bool) -> tuple[list[Found], list[Found]]:
        """일반 파일과 빈 폴더만 받는다. 링크나 장치만 있는 폴더는 빈 폴더가 아니다."""
        found: list[Found] = []
        empty: list[Found] = []
        with directory(base) as root:
            for top, dirs, files, fd in os.fwalk(".", dir_fd=root):
                here = Path(top).parts
                dirs[:] = [
                    d
                    for d in dirs
                    if not d.startswith(".")
                    and not (skip_mediup and not here and d[:1] == "_")
                ]
                shown = [name for name in files if not name.startswith(".")]
                for name in shown:
                    try:
                        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    if stat.S_ISREG(info.st_mode):
                        found.append(
                            Found((*here, name), info.st_size, info.st_mtime_ns)
                        )
                if here and not dirs and not shown:
                    empty.append(Found(here, 0, os.fstat(fd).st_mtime_ns))
        return found, empty

    def groups(self) -> int:
        base = self._open()
        if not base.is_dir():
            raise NotADirectoryError("intake source")
        seen: set[str] = set()
        for top, dirs, files in os.walk(base):
            here = Path(top).relative_to(base).parts
            dirs[:] = [d for d in dirs if not (not here and d.startswith("_"))]
            if files and here:
                seen.add("/".join(here))
        return len(seen)

    def read(self, item: Found) -> bytes | None:
        """검사한 파일이 바뀌면 다음 주기로 미루고 검사한 크기까지만 읽는다."""

        def unchanged(fd: int) -> bool:
            info = os.fstat(fd)
            return stat.S_ISREG(info.st_mode) and (info.st_size, info.st_mtime_ns) == (
                item.size,
                item.mtime_ns,
            )

        try:
            with directory(self._open(), item.rel[:-1]) as parent:
                fd = os.open(
                    item.rel[-1],
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                    dir_fd=parent,
                )
                with os.fdopen(fd, "rb") as stream:
                    if not unchanged(fd):
                        return None
                    data = stream.read(item.size)
                    return data if len(data) == item.size and unchanged(fd) else None
        except OSError:
            return None

    def move(self, rel: Parts, into: str, expected: Found | None = None) -> bool:
        source = rel[-1]
        try:
            base = self._open()
            with (
                directory(base, rel[:-1]) as src,
                directory(base, (*Path(into).parts, *rel[:-1]), create=True) as dst,
            ):
                for target in numbered(source):
                    try:
                        os.stat(target, dir_fd=dst, follow_symlinks=False)
                    except FileNotFoundError:
                        break
                info = os.stat(source, dir_fd=src, follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode):
                    return False
                if expected and (info.st_size, info.st_mtime_ns) != (
                    expected.size,
                    expected.mtime_ns,
                ):
                    return False
                os.rename(source, target, src_dir_fd=src, dst_dir_fd=dst)
        except OSError:
            return False
        return True

    def move_dir(self, rel: Parts, into: str) -> bool:
        try:
            base = self._open()
            with (
                directory(base, rel[:-1]) as src,
                directory(base, (*Path(into).parts, *rel), create=True),
            ):
                os.rmdir(rel[-1], dir_fd=src)
        except OSError:
            return False
        return True

    def prune(self, parts: Parts, keep: Callable[[Parts], bool]) -> None:
        while parts and not keep(parts):
            try:
                with directory(self._open(), parts[:-1]) as fd:
                    os.rmdir(parts[-1], dir_fd=fd)
            except OSError:
                return
            parts = parts[:-1]

    def purge(self, keep_days: int, today: date) -> int:
        """보관 기간이 지난 날짜 폴더를 지운다. 삭제가 끝난 파일만 센다."""
        removed = 0
        try:
            with directory(self._open(), (ARCHIVE_DIR,)) as root:
                for name in os.listdir(root):
                    if not expired_day(name, keep_days, today):
                        continue
                    mode = os.stat(name, dir_fd=root, follow_symlinks=False).st_mode
                    if not stat.S_ISDIR(mode):
                        continue
                    count = sum(
                        len(files) for _, _, files, _ in os.fwalk(name, dir_fd=root)
                    )
                    shutil.rmtree(name, dir_fd=root)
                    removed += count
        except FileNotFoundError:
            pass
        return removed

    def make(self, parts: Parts) -> Made:
        base = self.base
        if base is None:
            return Made(FAILED, "OUTSIDE_ROOTS")
        try:
            if not base.is_dir():
                return Made(FAILED, "UNREACHABLE")
            with directory(base, parts, create=True):
                return Made(CREATED)
        except PermissionError:
            return Made(FAILED, "PERMISSION")
        except OSError as error:
            return Made(FAILED, type(error).__name__[:32])

    def rename(self, old: Parts, new: Parts) -> Made:
        base = self.base
        if base is None:
            return Made(FAILED, "OUTSIDE_ROOTS")
        if old[:-1] != new[:-1] or not usable(new[-1]):
            return Made(FAILED, INVALID_CHARS)
        if not usable(old[-1]):
            return self.make(new)
        try:
            with directory(base, old[:-1]) as parent:
                mode = os.stat(old[-1], dir_fd=parent, follow_symlinks=False).st_mode
                if not stat.S_ISDIR(mode):
                    return Made(FAILED, INVALID_CHARS)
                try:
                    os.stat(new[-1], dir_fd=parent, follow_symlinks=False)
                except FileNotFoundError:
                    os.rename(old[-1], new[-1], src_dir_fd=parent, dst_dir_fd=parent)
                    return Made(CREATED)
        except FileNotFoundError:
            return self.make(new)
        except PermissionError:
            return Made(FAILED, "PERMISSION")
        except OSError as error:
            return Made(FAILED, type(error).__name__[:32])
        return self.make(new)

    def exists(self, parts: Parts) -> bool | None:
        base = self.base
        if base is None:
            return None
        try:
            if not base.is_dir():
                return None
            with directory(base, parts):
                return True
        except (FileNotFoundError, NotADirectoryError):
            return False
        except OSError:
            return None

    def close(self) -> None:
        """잡아 둔 연결이 없다"""
