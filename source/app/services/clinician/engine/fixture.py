"""고정 응답 엔진 — 합성 환자 A(00.06). 개발과 시험에서만 쓴다

00.06 표를 그대로 옮겼다. 실제 환자 정보가 아니다(합성 데이터).
상황(scenario): normal · processing · partial_failure · failure · delay · disconnected.
"""

import asyncio
from dataclasses import replace

from .base import (
    EngineDisconnected,
    EngineFailed,
    FileResult,
    Identity,
    Source,
    SummaryItem,
    SummaryResult,
)

PATIENT_A = {
    "name": "합성환자A",  # '합성환자A'
    "sex": "F",
    "age": 61,
    "birth": "1965-03-12",
    "mrn": "0012345",
    "visit": "2026-11-26",
}

_FOUND = Identity("found", PATIENT_A["name"], PATIENT_A["birth"])  # type: ignore[arg-type]

# 파일 이름은 00.06 그대로. 코드 안 한글을 피하려고 이스케이프로 적는다
F_REFERRAL = "진료의뢰서_외부병원.pdf"
F_DISCHARGE = "퇴원요약지.pdf"
F_LAB = "검사결과지_2026-08.pdf"
F_OUTPATIENT = "외래기록.pdf"
F_CONSENT = "동의서_스캔.pdf"
F_IMAGING = "영상판독지.pdf"

PATIENT_A_FILES: tuple[FileResult, ...] = (
    FileResult(F_REFERRAL, 3, _FOUND, "done", True),
    FileResult(F_DISCHARGE, 8, _FOUND, "done", True),
    FileResult(F_LAB, 3, _FOUND, "done", True),
    FileResult(F_OUTPATIENT, 15, _FOUND, "done", True),
    FileResult(F_CONSENT, 8, _FOUND, "done", True, note="written_date_not_found"),
    FileResult(F_IMAGING, 5, Identity("unavailable"), "excluded", False),
)

PATIENT_A_ITEMS: tuple[SummaryItem, ...] = (
    SummaryItem("referral_reason", "2026-08-21", (Source(F_REFERRAL, 1),)),
    SummaryItem(
        "diagnosis", "acute cholecystitis (2026-07-30)", (Source(F_DISCHARGE, 1),)
    ),
    SummaryItem("cr", "1.8 mg/dL (2026-08-14)", (Source(F_LAB, 1),)),
    SummaryItem("bun", "28 mg/dL (2026-08-14)", (Source(F_LAB, 1),)),
    SummaryItem("medication", "metformin 500mg bid", (Source(F_OUTPATIENT, 2),)),
    SummaryItem("hba1c", None, (), searched_docs=5),
)

SCENARIOS = (
    "normal",
    "processing",
    "partial_failure",
    "failure",
    "delay",
    "disconnected",
)


class FixtureEngine:
    name = "fixture"

    def __init__(self, scenario: str = "normal", delay_seconds: float = 3.0) -> None:
        if scenario not in SCENARIOS:
            raise ValueError(scenario)
        self.scenario = scenario
        self.delay_seconds = delay_seconds

    async def _gate(self) -> None:
        if self.scenario == "disconnected":
            raise EngineDisconnected
        if self.scenario == "failure":
            raise EngineFailed("ENGINE_FAILED")
        if self.scenario == "delay":
            await asyncio.sleep(self.delay_seconds)

    def _files(self) -> tuple[FileResult, ...]:
        files = PATIENT_A_FILES
        if self.scenario == "processing":
            # 마지막 두 건이 아직 처리 중
            return (
                files[:3]
                + tuple(
                    replace(f, state="processing", in_summary=False) for f in files[3:5]
                )
                + files[5:]
            )
        if self.scenario == "partial_failure":
            return (
                files[:3]
                + (replace(files[3], state="failed", in_summary=False),)
                + files[4:]
            )
        return files

    async def identify(self, files: list[str]) -> list[FileResult]:
        await self._gate()
        known = {f.file: f for f in self._files()}
        return [
            known.get(name, FileResult(name, 1, Identity("not_found"), "done", False))
            for name in files
        ]

    async def summarize(self, files: list[str]) -> SummaryResult:
        await self._gate()
        chosen = tuple(f for f in self._files() if not files or f.file in files)
        ready = {f.file for f in chosen if f.state == "done" and f.in_summary}
        items = tuple(
            item
            for item in PATIENT_A_ITEMS
            if item.not_found or any(s.file in ready for s in item.sources)
        )
        return SummaryResult(chosen, items)
