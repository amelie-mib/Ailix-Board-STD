"""의료진 서비스 AI 엔진 연결부

화면과 업무 로직은 ClinicianEngine 만 부른다. 실제 엔진(AI 엔진사)과
고정 응답(합성 환자 A, 00.06)은 설정 `CLINICIAN_ENGINE` 으로 바꾼다.
엔진 응답 모양 중 아직 모르는 것은
docs/design/ma-clinician-v210.md 「엔진 연결부 가정」에 적은 가정이다.
"""

from app.config import settings

from .base import (
    ClinicianEngine,
    EngineDisconnected,
    EngineFailed,
    FileResult,
    Identity,
    SummaryItem,
    SummaryResult,
)
from .fixture import FixtureEngine


def get_engine() -> ClinicianEngine:
    if settings.clinician_engine == "fixture":
        return FixtureEngine(settings.clinician_engine_scenario)
    from .engine_vendor import EngineVendorEngine

    return EngineVendorEngine()


__all__ = [
    "ClinicianEngine",
    "EngineDisconnected",
    "EngineFailed",
    "FileResult",
    "FixtureEngine",
    "Identity",
    "SummaryItem",
    "SummaryResult",
    "get_engine",
]
