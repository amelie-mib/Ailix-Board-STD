"""질문 기능 엔진 점검(app.engine_chat_probe, 커밋 J). 모의 엔진 · 합성 문서

점검은 단계마다 결과, 바꿀 설정, 응답의 키 구조만 찍는다. 답변 원문과 값은 찍지 않는다.
"""

import json
from typing import Any

import httpx
import pytest

from app import engine_chat_probe
from app.config import settings
from app.services import agent_service
from tests.test_agent_service import FakeEngine, _missing

SECRET = "ZQX합성답변표지"  # 답변 원문. 점검 출력에 나오면 안 된다
TALK = "conv-zqx1"  # 대화 번호(값). 출력에 나오면 안 된다


class ChatEngine(FakeEngine):
    """요약은 FakeEngine, 질문 · 대화 · 취소 · 작업 목록은 여기서 답한다"""

    def __init__(self, *, talk_path_missing: bool = False, keeps: bool = False):
        super().__init__(["completed"])
        self.talk_path_missing = talk_path_missing
        self.keeps = keeps
        self.talks: set[str] = set()
        self.chat_jobs: dict[str, str] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        if path.startswith("/v2/conversations"):
            assert request.headers["X-EngineVendor-Memory-Enabled"] == "false"
        if method == "POST" and path == "/v2/conversations":
            self.seen.append(f"{method} {path}")
            if self.talk_path_missing:
                return httpx.Response(404, json={"error": {"code": "not_found"}})
            self.talks.add(TALK)
            return httpx.Response(
                200,
                json={"id": TALK, "object": "conversation", "created_at": 1},
            )
        if method == "POST" and path == "/v2/responses":
            body = json.loads(request.content)
            if "conversation" in body:
                assert body["metadata"] == {"source": "chat"}
                job_id = f"chat-{len(self.chat_jobs) + 1}"
                self.chat_jobs[job_id] = body["input"][1]["content"][0]["file_id"]
                return httpx.Response(200, json={"id": job_id, "status": "queued"})
        if method == "GET" and path.startswith("/v2/responses/chat-"):
            job_id = path.rsplit("/", 1)[1]
            return httpx.Response(200, json=self._answer(job_id))
        if method == "POST" and path.endswith("/cancel"):
            self.seen.append(f"{method} {path}")
            return httpx.Response(200, json={"status": "cancelled"})
        if method == "DELETE" and path.startswith("/v2/conversations/"):
            self.seen.append(f"{method} {path}")
            if not self.keeps:
                self.talks.discard(path.rsplit("/", 1)[1])
            return httpx.Response(200, json={"deleted": True})
        if method == "GET" and path.startswith("/v2/conversations/"):
            if path.rsplit("/", 1)[1] in self.talks:
                return httpx.Response(200, json={"id": TALK, "object": "conversation"})
            return _missing()
        if method == "GET" and path == "/v2/agents/agt_1/jobs":
            return httpx.Response(
                200, json={"object": "list", "total_count": 0, "data": []}
            )
        return super().__call__(request)

    def _answer(self, job_id: str) -> dict[str, Any]:
        box = [{"x": 0.1, "y": 0.1}, {"x": 0.9, "y": 0.1}]
        box += [{"x": 0.9, "y": 0.2}, {"x": 0.1, "y": 0.2}]
        return {
            "id": job_id,
            "status": "completed",
            "output": [
                {
                    "type": "message",
                    "content": [
                        {
                            "type": "output_text",
                            "text": SECRET,
                            "annotations": [
                                {
                                    "file_id": self.chat_jobs[job_id],
                                    "page": 1,
                                    "coordinates": box,
                                    "index": 3,
                                }
                            ],
                        }
                    ],
                }
            ],
        }


def _serve(monkeypatch: pytest.MonkeyPatch, fake: FakeEngine) -> None:
    real = httpx.AsyncClient
    monkeypatch.setattr(settings, "engine_vendor_base_url", "https://studio.test")
    monkeypatch.setattr(settings, "agent_poll_seconds", 0)
    monkeypatch.setattr(settings, "clinician_chat_enabled", False)
    monkeypatch.setattr(agent_service.agent_service, "_agent_id", None)
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda *a, **k: real(*a, transport=httpx.MockTransport(fake), **k),
    )


async def test_the_probe_walks_every_step_and_prints_keys_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = ChatEngine()
    _serve(monkeypatch, fake)
    lines: list[str] = []

    assert await engine_chat_probe.run(lines.append)

    out = "\n".join(lines)
    for step in (
        "0 준비",
        "1 대화 만들기",
        "2 질문",
        "3 답변 인용 읽기",
        "4 작업 취소",
    ):
        assert f"[{step}" in out
    for step in ("5 대화 삭제", "6 파일 삭제", "7 파일 삭제 뒤 대화 조회", "8 질문"):
        assert f"[{step}" in out
    assert "실패" not in out.replace("실패한 단계", "")
    assert "인용 1건(쪽 1 · 좌표 1 · 삽입 위치 1)" in out
    assert "키 output[].content[].annotations[].page: int" in out
    assert "키 output[].content[].text: str" in out
    assert "키 output[].content[].annotations[].coordinates[].x: float" in out
    assert SECRET not in out
    assert TALK not in out
    assert "file-1" not in out
    assert fake.seen.index("DELETE /v2/conversations/" + TALK) < fake.seen.index(
        "DELETE /v2/files/file-1"
    )


async def test_a_conversation_left_after_the_file_is_deleted_names_the_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = ChatEngine(keeps=True)
    _serve(monkeypatch, fake)
    lines: list[str] = []

    assert not await engine_chat_probe.run(lines.append)

    out = "\n".join(lines)
    assert "[7 파일 삭제 뒤 대화 조회] 실패 · HTTP 200" in out
    assert "바꿀 설정: 대화가 남음: ENGINE_CHAT_CONVERSATION_DELETE_PATH" in out
    assert "키 object: str" in out
    assert TALK not in out


async def test_a_missing_conversation_path_stops_and_still_cleans_the_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = ChatEngine(talk_path_missing=True)
    _serve(monkeypatch, fake)
    lines: list[str] = []

    assert not await engine_chat_probe.run(lines.append)

    out = "\n".join(lines)
    assert "[1 대화 만들기] 실패 · HTTP 404 not_found" in out
    assert "바꿀 설정: ENGINE_CHAT_CONVERSATIONS_PATH" in out
    assert "[2 질문" not in out
    assert "DELETE /v2/files/file-1" in fake.seen
