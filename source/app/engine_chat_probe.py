"""질문 기능 엔진 점검(온프렘 시험용, 커밋 J)

    python -m app.engine_chat_probe

합성 문서 한 쪽으로 질문 기능의 엔진 호출을 차례로 해 본다. 앱과 같은 설정(.env)과 같은
함수(`agent_service`, `engine_chat.read_answer`)를 쓴다.

  0 준비: 요약 작업으로 합성 문서의 엔진 사본을 남긴다
  1 대화 만들기  2 질문  3 답변 인용 읽기  4 작업 취소  5 대화 삭제
  6 파일 삭제(purge_derived)  7 파일 삭제 뒤 대화 조회  8 질문 대기 목록(04.04)

단계마다 결과, 실패하면 바꿀 설정 이름, 응답의 키 구조(키와 값의 종류)만 찍는다. 값 ·
답변 · 본문은 찍지 않고 파일로도 남기지 않는다. 문서와 질문은 합성이다. 끝나면(중간에
실패해도) 만든 대화와 파일을 지운다. 모든 단계가 통과하면 종료 코드 0.
"""

import asyncio
import sys
import time
from collections.abc import Callable
from typing import Any

import httpx

from app.config import settings
from app.services import engine, engine_errors
from app.services.agent_service import (
    CHAT_HEADERS,
    CHAT_SOURCE,
    RUNNING,
    AgentJobError,
    EngineQuotaExhausted,
    EngineThrottled,
    agent_service,
    agent_url,
)
from app.services.console.engine_check import synthetic_pdf
from app.services.engine_chat import Part, read_answer
from app.services.engine_gate import gate
from app.services.mediup import forms

QUESTION = "이 합성 문서의 첫 줄에 적힌 문장은 무엇입니까?"
SYSTEM = "합성 점검용 질문입니다. 문서에 적힌 내용으로만 답하십시오."
FAILS = (
    httpx.HTTPError,
    AgentJobError,
    EngineThrottled,
    EngineQuotaExhausted,
    KeyError,
    ValueError,
)


def shape(value: Any, depth: int = 0) -> Any:
    """키 구조. dict 는 키마다 종류, list 는 원소 종류를 합친 것 하나. 값은 버린다"""
    if depth > 16:
        return "…"
    if isinstance(value, dict):
        return {str(k): shape(v, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        merged: dict[str, Any] = {}
        kinds: list[Any] = []
        for item in value:
            found = shape(item, depth + 1)
            if isinstance(found, dict):
                merged.update(found)
            elif found not in kinds:
                kinds.append(found)
        return [merged] if merged else kinds
    if value is None:
        return "null"
    return type(value).__name__


def flat(tree: Any, prefix: str = "") -> list[str]:
    """키 구조를 한 줄씩(경로: 종류)"""
    if isinstance(tree, dict):
        out: list[str] = []
        for key, sub in tree.items():
            out.extend(flat(sub, f"{prefix}.{key}" if prefix else key))
        return out or [f"{prefix}: {{}}"]
    if isinstance(tree, list):
        if not tree:
            return [f"{prefix}[]: 빈 목록"]
        out = []
        for sub in tree:
            out.extend(flat(sub, f"{prefix}[]"))
        return out
    return [f"{prefix}: {tree}"]


class Probe:
    def __init__(self, write: Callable[[str], None] = print) -> None:
        self.write = write
        self.passed = True

    def step(
        self,
        name: str,
        ok: bool,
        setting: str,
        note: str = "",
        body: Any = None,
    ) -> None:
        self.passed = self.passed and ok
        mark = "통과" if ok else "실패"
        self.write(f"[{name}] {mark}{(' · ' + note) if note else ''}")
        if not ok:
            self.write(f"  바꿀 설정: {setting}")
        if body is not None:
            for line in flat(shape(body)):
                self.write(f"  키 {line}")

    def error(self, name: str, setting: str, error: Exception) -> None:
        self.step(name, False, setting, _code(error))


def _code(error: Exception) -> str:
    """오류 종류와 엔진 code 만(메시지 · 본문은 찍지 않는다)"""
    if isinstance(error, httpx.HTTPStatusError):
        code = engine_errors.gateway_code(error.response)
        return f"HTTP {error.response.status_code} {code or ''}".strip()
    if isinstance(error, AgentJobError):
        return f"작업 실패 {error.code} {error.step or ''}".strip()
    return type(error).__name__


async def _prepare(probe: Probe) -> str | None:
    """요약 작업으로 합성 문서 사본을 남긴다(질문 기능을 켠 설치와 같다)"""
    settings.clinician_chat_enabled = True
    try:
        with engine.copies() as kept:
            await agent_service.extract(synthetic_pdf(), forms.current().extraction())
    except FAILS as error:
        probe.error("0 준비(요약 작업)", "ENGINE_VENDOR_BASE_URL · ENGINE_VENDOR_API_KEY", error)
        return None
    file_id = str(kept[-1]["fileId"]) if kept else None
    probe.step(
        "0 준비(요약 작업)",
        file_id is not None,
        "CLINICIAN_CHAT_ENABLED(사본이 남지 않음)",
    )
    return file_id


async def run(write: Callable[[str], None] = print) -> bool:
    probe = Probe(write)
    model = settings.engine_chat_model or "(비움: 요약 에이전트)"
    write(f"엔진 {settings.engine_vendor_base_url} · ENGINE_CHAT_MODEL {model}")
    file_id = await _prepare(probe)
    if file_id is None:
        return False
    conversation: str | None = None
    try:
        async with agent_service._client() as client:
            conversation = await _talk(probe, client, file_id)
    finally:
        await _clean(probe, file_id, conversation)
    write("결과: " + ("모두 통과" if probe.passed else "실패한 단계가 있음"))
    return probe.passed


async def _talk(probe: Probe, client: httpx.AsyncClient, file_id: str) -> str | None:
    # 1 대화 만들기
    path = settings.engine_chat_conversations_path
    try:
        made = await agent_service._send(
            client,
            "POST",
            path,
            json={"metadata": {"source": CHAT_SOURCE}},
            headers=CHAT_HEADERS,
        )
        body = made.json()
        conversation = str(body["id"])
    except FAILS as error:
        probe.error("1 대화 만들기", "ENGINE_CHAT_CONVERSATIONS_PATH", error)
        return None
    probe.step("1 대화 만들기", True, "", f"HTTP {made.status_code}", body)

    # 2 질문
    deadline = time.monotonic() + settings.agent_job_timeout_seconds
    try:
        model = await agent_service._chat_model(client)
        if model is None:
            raise AgentJobError("chat_agent_missing")
        started = await gate.pace()
        job = await agent_service._chat_job(
            client, model, conversation, [file_id], QUESTION, SYSTEM, deadline
        )
        gate.accepted()
        if job.get("status") in RUNNING:
            job = await agent_service._wait(client, str(job["id"]), deadline, started)
    except FAILS as error:
        probe.error("2 질문", "ENGINE_CHAT_MESSAGE_PATH · ENGINE_CHAT_MODEL", error)
        return conversation
    done = job.get("status") == "completed"
    probe.step(
        "2 질문",
        done,
        "ENGINE_CHAT_MESSAGE_PATH · ENGINE_CHAT_MODEL",
        f"작업 상태 {job.get('status')}",
        job,
    )

    # 3 답변 인용 읽기
    text, citations, dropped = read_answer(job, [Part(file_id, 0, 1, 0)])
    paged = sum(1 for c in citations if c.page is not None)
    boxed = sum(1 for c in citations if c.polygons)
    placed = sum(1 for c in citations if c.index is not None)
    probe.step(
        "3 답변 인용 읽기",
        bool(text) and bool(citations) and paged == len(citations),
        "설정 없음: 위 2 의 키 구조로 engine_chat.read_answer 를 고친다(Q-295)",
        f"답변 {len(text)}자 · 인용 {len(citations)}건(쪽 {paged} · 좌표 {boxed}"
        f" · 삽입 위치 {placed}) · 범위 밖 {dropped}건",
    )

    # 4 작업 취소: 질문을 하나 더 내고 바로 취소한다
    try:
        second = await agent_service._chat_job(
            client, str(model), conversation, [file_id], QUESTION, SYSTEM, deadline
        )
        [(_, code)] = await agent_service.cancel([str(second["id"])])
    except FAILS as error:
        probe.error("4 작업 취소", "ENGINE_CANCEL_PATH", error)
        return conversation
    probe.step(
        "4 작업 취소",
        code is None,
        "ENGINE_CANCEL_PATH",
        "엔진이 받음" if code is None else f"code {code}",
    )
    return conversation


async def _clean(probe: Probe, file_id: str, conversation: str | None) -> None:
    # 5 대화 삭제
    if conversation is not None:
        [(_, code)] = await agent_service.delete_conversations([conversation])
        probe.step(
            "5 대화 삭제",
            code is None,
            "ENGINE_CHAT_CONVERSATION_DELETE_PATH",
            "" if code is None else f"code {code}",
        )
    # 6 파일 삭제
    try:
        [record] = await agent_service.purge([(file_id, [])])
    except FAILS as error:
        probe.error("6 파일 삭제(purge_derived)", "-", error)
        return
    probe.step(
        "6 파일 삭제(purge_derived)",
        record["state"] == "checking",
        "설정 없음(/v2/files/{id}?purge_derived=true 고정). AI 엔진사에 문의",
        f"상태 {record['state']} · 지운 작업 {len(record['purgedResponseIds'])}건",
    )
    # 7 파일 삭제 뒤 대화 조회: 지웠으면 404
    if conversation is not None:
        path = settings.engine_chat_conversation_delete_path.replace(
            "{id}", conversation
        )
        async with agent_service._client() as client:
            try:
                found = await client.get(agent_url(path), headers=CHAT_HEADERS)
            except httpx.HTTPError as error:
                probe.error("7 파일 삭제 뒤 대화 조회", "-", error)
            else:
                gone = found.status_code == 404
                probe.step(
                    "7 파일 삭제 뒤 대화 조회",
                    gone,
                    "대화가 남음: ENGINE_CHAT_CONVERSATION_DELETE_PATH 와 대화 기억"
                    " 머리글(X-EngineVendor-Memory-Enabled) 확인",
                    f"HTTP {found.status_code}",
                    None if gone else _json(found),
                )
    # 8 질문 대기 목록(04.04)
    try:
        listed = await agent_service.jobs(CHAT_SOURCE, RUNNING)
    except FAILS as error:
        probe.error("8 질문 대기 목록(04.04)", "ENGINE_JOBS_PATH", error)
        return
    probe.step("8 질문 대기 목록(04.04)", True, "ENGINE_JOBS_PATH", "", listed)


def _json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None


def main() -> None:
    sys.exit(0 if asyncio.run(run()) else 1)


if __name__ == "__main__":
    main()
