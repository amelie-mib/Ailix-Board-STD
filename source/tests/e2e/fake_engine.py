"""AI 엔진사 엔진 자리에 띄우는 합성 서버. 앱의 접수 → 처리 전 구간을 실제로 태운다

`agent_service` 가 쓰는 v2 응답 모양만 낸다: 에이전트 찾기, 파일 올리기, 작업 만들기,
작업 읽기, 지우기. 값은 모두 합성이고 올라온 파일의 내용은 읽지 않는다.
"""

import json
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
from typing import Any

from tests.mediup.engine_result import record


def extract_row(result: dict[str, Any]) -> dict[str, Any]:
    """정보추출 응답 모양 → 작업의 extract 단계 행"""
    message = result["choices"][0]["message"]
    return {
        "name": "extract",
        "content": message["content"],
        "additional_values": message["tool_calls"][0]["function"]["arguments"],
    }


@contextmanager
def fake_engine(result: dict[str, Any] | None = None) -> Iterator[str]:
    row = extract_row(result or record())
    numbers = count(1)

    class Handler(BaseHTTPRequestHandler):
        def reply(self, body: dict[str, Any], status: int = 200) -> None:
            data = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def drain(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length") or 0))

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?")[0]
            if found := re.fullmatch(r"/v2/responses/([^/]+)", path):
                self.reply(
                    {"id": found[1], "status": "completed", "output": [row]},
                )
            else:
                self.reply({"data": [], "total_count": 0, "has_more": False})

        def do_POST(self) -> None:  # noqa: N802
            self.drain()
            kind = self.path.split("?")[0].rsplit("/", 1)[-1]
            self.reply({"id": f"{kind}-{next(numbers)}", "status": "queued"})

        def do_DELETE(self) -> None:  # noqa: N802
            self.reply({"deleted": True, "purged_response_ids": []})

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
