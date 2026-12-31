"""엔진 연결부의 주고받는 모양

가정(엔진 응답 모양을 확인하기 전, Q-C10):
- A1 파일마다 환자 정보(이름, 생년월일)를 찾은 결과를 따로 준다.
  찾지 못함과 처리 실패를 구분한다.
- A2 요약 항목마다 출처(파일, 쪽)를 하나 이상 준다.
  출처가 없는 항목은 화면이 '출처 대조 필요'로 둔다.
- A3 찾지 못한 항목은 값 대신 찾아본 문서 수를 준다
  (00.06 'HbA1c 찾지 못함, 찾아본 문서 5건').
- A4 처리는 파일 단위로 끝나고, 끝나지 않은 파일은 처리 중으로 남는다(부분 실패 가능).
- A5 엔진 연결이 끊기면 예외로 알린다. 화면은 4상태의 연결 끊김을 보인다.
"""

from dataclasses import dataclass, field
from typing import Literal, Protocol

FileState = Literal["done", "processing", "failed", "excluded"]
IdState = Literal["found", "not_found", "failed", "unavailable"]


class EngineFailed(Exception):
    """엔진이 결과를 만들지 못함. code 는 화면의 문의번호와 함께 기록한다"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class EngineDisconnected(Exception):
    """엔진에 닿지 못함(연결 끊김)"""


@dataclass(frozen=True)
class Identity:
    state: IdState
    name: str | None = None
    birth: str | None = None


@dataclass(frozen=True)
class Source:
    file: str
    page: int


@dataclass(frozen=True)
class FileResult:
    file: str
    pages: int
    identity: Identity
    state: FileState
    in_summary: bool
    note: str | None = None  # '작성일 찾지 못함' 같은 부분 결과


@dataclass(frozen=True)
class SummaryItem:
    key: str
    value: str | None
    sources: tuple[Source, ...] = ()
    searched_docs: int | None = None  # 찾지 못함일 때 찾아본 문서 수

    @property
    def not_found(self) -> bool:
        return self.value is None

    @property
    def needs_source_check(self) -> bool:
        return self.value is not None and not self.sources


@dataclass(frozen=True)
class SummaryResult:
    files: tuple[FileResult, ...]
    items: tuple[SummaryItem, ...] = field(default_factory=tuple)

    @property
    def total_pages(self) -> int:
        return sum(f.pages for f in self.files)

    @property
    def summary_files(self) -> tuple[FileResult, ...]:
        return tuple(f for f in self.files if f.in_summary)


class ClinicianEngine(Protocol):
    name: str

    async def identify(self, files: list[str]) -> list[FileResult]:
        """파일마다 환자 정보를 찾는다(03.02a ~ 03.03)"""
        ...

    async def summarize(self, files: list[str]) -> SummaryResult:
        """환자 확인을 마친 파일로 사전 요약을 만든다(04.01 ~ 04.02)"""
        ...
