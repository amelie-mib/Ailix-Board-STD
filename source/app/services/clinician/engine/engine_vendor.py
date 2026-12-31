"""AI 엔진사 엔진 연결 자리

의료진 v2.1.0 의 환자 정보 찾기 · 사전 요약 응답 모양은 아직 정해지지 않았다(Q-C10).
모양이 정해지면 app/services/engine.py 의 추출 호출을 감싸 base.py 의 모양으로 바꾼다.
그 전에는 호출하지 않고 실패로 알린다 — 지어낸 결과를 돌려주지 않는다.
"""

from .base import EngineFailed, FileResult, SummaryResult


class EngineVendorEngine:
    name = "engine_vendor"

    async def identify(self, files: list[str]) -> list[FileResult]:
        raise EngineFailed("ENGINE_NOT_CONNECTED")

    async def summarize(self, files: list[str]) -> SummaryResult:
        raise EngineFailed("ENGINE_NOT_CONNECTED")
