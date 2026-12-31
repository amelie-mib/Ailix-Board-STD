"""시험용: 2절(계획) · 3절(최근 경과)이 채워진 합성 엔진 응답

12-22 PO 2 의 사례(2 · 3절만 고르면 '2.' · '3.')를 만들려고 쓴다. 기본 합성 문서
(`tests.mediup.engine_result.record`)는 2 · 3절 재료가 없어 승인본에서 빠진다.
승인본은 append-only 라 승인 뒤에 고칠 수 없으므로 엔진 응답에서 채운다.
"""

import json
from typing import Any

from tests.mediup.engine_result import completion, leaf, record

PLAN = "3개월 뒤 외래 추적 관찰"
COURSE = "혈압약 복용 뒤 혈압 안정"


def with_plan_and_course(
    name: str = "김합성", birth: str = "1960-01-02"
) -> dict[str, Any]:
    """기본 합성 문서 한 벌에 계획 한 줄 · 경과 한 줄을 더한 엔진 응답"""
    base = record(name, birth)
    message = base["choices"][0]["message"]
    values = json.loads(message["content"])
    located = json.loads(message["tool_calls"][0]["function"]["arguments"])
    values["plans"] = [{"plan": PLAN, "record_date": "2026-08-21"}]
    values["course"] = [{"summary": COURSE, "record_date": "2026-08-21"}]
    located["plans"] = [{"plan": leaf(PLAN, 1, 0.7)}]
    located["course"] = [{"summary": leaf(COURSE, 1, 0.75)}]
    return completion(values, located)
