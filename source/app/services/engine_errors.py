"""엔진 오류 대응표(운영콘솔 04.02 · 의료진 04.11 공용, AI 엔진사 3차 회신 12-15)

엔진 오류 하나를 (계층, code) 로 대조해 제품 공통 코드와 분류를 정한다.

- 게이트웨이 계층: HTTP 4xx · 5xx 응답 본문의 `error.code`
- 작업 계층: 작업 조회 응답(HTTP 200)의 `error.code` 와 `error.step`

받은 code 는 그대로 비교한다(대소문자를 바꾸지 않는다). `error.message` 는 분기에 쓰지
않는다. 표에 없는 값은 '확인 필요'(UNKNOWN)이고 임시가 아닌 영구 규칙이다. 분류마다
쓰는 제품 공통 코드 이름은 그대로 둔다(console.jobs.CATEGORY_OF 가 분류로 바꾼다).

작업 하나에는 파일(문서를 쪽 수로 나눈 파트) 하나만 넣는다. 그래서 작업 계층 파일
문제는 늘 그 문서 탓이다. 파트로 나눈 문서는 파트가 모두 성공해야 성공이고, 하나라도
실패하면 문서가 실패하며 실패한 쪽 범위를 `failedPages` 로 남긴다(`part_pages`).
"""

from dataclasses import dataclass
from typing import Any

import httpx

# 분류(console.jobs 와 같은 이름)
SYSTEM, FILE, CHECK = "SYSTEM", "FILE", "UNKNOWN"
TOO_LONG, LICENSE, INTEGRATION = "TOO_LONG", "LICENSE", "INTEGRATION"
NO_RESPONSE = "NO_RESPONSE"

# 분류마다 읽기 결과에 남기는 제품 공통 코드(지금 쓰는 이름)
PRODUCT = {
    SYSTEM: "ENGINE_UNAVAILABLE",
    FILE: "CORRUPT",
    CHECK: "UNKNOWN",
    TOO_LONG: "CONTENT_TOO_LONG",
    LICENSE: "LICENSE_ERROR",
    INTEGRATION: "INTEGRATION_ERROR",
    NO_RESPONSE: "NO_RESPONSE",
}

GATEWAY, JOB, APP = "gateway", "job", "app"

# 게이트웨이 계층 code → 분류
GATEWAY_CODES = {
    "invalid_api_key": INTEGRATION,
    "invalid_license": LICENSE,
    "invalid_request_body": INTEGRATION,
    "invalid_path": INTEGRATION,
    "too_many_requests": SYSTEM,
    "gateway_timeout": NO_RESPONSE,
    "backend_error": SYSTEM,
    "server_error": SYSTEM,
    "unknown_error": SYSTEM,
}
# 05.03 라이선스를 바로 다시 조회하는 게이트웨이 code(invalid_api_key 는 아님)
RECHECK_LICENSE = frozenset({"invalid_license", "server_error"})

# 작업 계층 code → 분류. 조건(step, 작업의 문서 수)이 붙는 code 는 job_category 가 본다
JOB_SYSTEM = frozenset(
    {"model_server_error", "model_unavailable", "rate_limit_exceeded"}
)
# 원본에서 다시 올려 새 작업을 만든다(agent_service 가 한 번 바로 한다)
INPUT_FILE_DELETED = "input_file_deleted"
JOB_TOO_LONG = frozenset({"context_length_exceeded", "too_many_images"})
JOB_FILE = frozenset({"model_invalid_content", "image_content_policy_violation"})
JOB_INTEGRATION = frozenset(
    {"model_parameter_unsupported", "model_output_error", "model_access_denied"}
)
TIMEOUT_ERROR = "timeout_error"
INVALID_REQUEST = "invalid_request_error"

# 올리기 호출의 본문 code 없는 4xx 는 파일 문제
# (AI 엔진사 API 계층 code 표를 받으면 더한다)
UPLOAD_FILE_STATUSES = {415: "UNSUPPORTED", 413: "CORRUPT", 422: "CORRUPT"}

# 앱이 정하는 코드(엔진 code 가 아님). completed 인데 extract 행이나 content 가 없음.
# 실패로 세고 사유를 적으면 재처리한다(Q-128 확인 필요와 같은 갈래)
MISSING_RESULT = "MISSING_RESULT"
# 운영 확인 표식(04.02 에만 보이고 의료진 화면 상태를 바꾸지 않는다)
EMPTY_RESULT = "EMPTY_RESULT"  # completed 인데 필수 항목이나 모든 값이 빈 값
UNEXPECTED_FILE_ID = "UNEXPECTED_FILE_ID"  # source_files 에 보낸 적 없는 file_id
DUPLICATE_RESULT = "DUPLICATE_RESULT"  # 한 작업에 extract 행이 둘 이상
FLAGS = (EMPTY_RESULT, UNEXPECTED_FILE_ID, DUPLICATE_RESULT)


@dataclass(frozen=True)
class Verdict:
    """대응표로 정한 것. product 가 읽기 결과의 error_code 다"""

    product: str
    category: str
    layer: str
    code: str | None = None
    step: str | None = None
    http_status: int | None = None
    recheck_license: bool = False

    def engine(self) -> dict[str, Any]:
        """04.02 에 보일 엔진 쪽 값(engineCode · engineStep · httpStatus 등)"""
        return {
            "layer": self.layer,
            "code": self.code,
            "step": self.step,
            "httpStatus": self.http_status,
        }


def job_category(code: str | None, step: str | None) -> str:
    """작업 계층(HTTP 200 안의 error) 대조"""
    if code is None:
        return CHECK
    if code in JOB_SYSTEM or code == INPUT_FILE_DELETED:
        return SYSTEM
    if code == TIMEOUT_ERROR:
        # step 이 system 이면 1시간 방치 작업을 엔진이 강제로 끝낸 것
        return CHECK if step == "system" else TOO_LONG
    if code in JOB_TOO_LONG:
        return TOO_LONG
    if code in JOB_FILE or (code == INVALID_REQUEST and step == "parse"):
        # 작업에 파일은 하나라 그 문서 탓이다
        return FILE
    if code == INVALID_REQUEST or code in JOB_INTEGRATION:
        return INTEGRATION
    return CHECK


def _body_error(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        return {}
    error = body.get("error") if isinstance(body, dict) else None
    return error if isinstance(error, dict) else {}


def gateway_code(response: httpx.Response) -> str | None:
    """게이트웨이 오류 본문의 code. 없으면(null 포함) None"""
    code = _body_error(response).get("code")
    return code if isinstance(code, str) and code else None


def _is_upload(request: httpx.Request | None) -> bool:
    return (
        request is not None
        and request.method == "POST"
        and request.url.path.endswith("/v2/files")
    )


def gateway(status: int, code: str | None, *, upload: bool = False) -> Verdict:
    """게이트웨이 계층(HTTP 4xx · 5xx) 대조"""
    if code is None:
        if status >= 500:
            # 본문 없는 5xx: 게이트웨이 앞단에서 끊김
            return _verdict(NO_RESPONSE, GATEWAY, None, None, status)
        if upload and status in UPLOAD_FILE_STATUSES:
            return Verdict(
                UPLOAD_FILE_STATUSES[status], FILE, GATEWAY, None, "upload", status
            )
        return _verdict(CHECK, GATEWAY, None, None, status)
    category = GATEWAY_CODES.get(code, CHECK)
    return _verdict(
        category, GATEWAY, code, None, status, recheck=code in RECHECK_LICENSE
    )


def job(code: str | None, step: str | None) -> Verdict:
    category = job_category(code, step)
    return Verdict(PRODUCT[category], category, JOB, code, step)


def part_pages(index: int, per_part: int, total: int | None) -> dict[str, int]:
    """index 번째(1부터) 파트가 맡은 원본 쪽 범위. docs[].failedPages 의 한 칸"""
    first = (index - 1) * per_part + 1
    last = index * per_part
    if total:
        last = min(last, total)
    return {"from": first, "to": max(first, last)}


def no_response(status: int | None = None) -> Verdict:
    """연결 시간 초과 · 본문 없는 5xx · 잡 기한 초과"""
    return _verdict(NO_RESPONSE, GATEWAY, None, None, status)


def missing_result() -> Verdict:
    """completed 인데 extract 행이나 content 가 없다. 실패로 세고 재처리할 수 있다"""
    return Verdict(MISSING_RESULT, CHECK, APP, MISSING_RESULT, "extract")


def is_no_response(error: Exception) -> bool:
    """응답 없음: 시간 초과, 504, 본문 code 없는 5xx(게이트웨이 앞단에서 끊김)"""
    if isinstance(error, httpx.TimeoutException):
        return True
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        code = gateway_code(error.response)
        return status == 504 or (status >= 500 and code is None)
    return False


def of_error(error: Exception) -> Verdict:
    """엔진 호출이 끝내 실패한 오류 하나의 판정(작업 오류는 AgentJobError.verdict)"""
    if isinstance(error, httpx.HTTPStatusError):
        return of_http(error)
    if isinstance(error, httpx.TimeoutException):
        return no_response()
    # 연결 거부 등 엔진에 닿지 못함. 문서 탓이 아니다
    return _verdict(SYSTEM, GATEWAY, None, None, None)


def of_http(error: httpx.HTTPStatusError) -> Verdict:
    response = error.response
    return gateway(
        response.status_code, gateway_code(response), upload=_is_upload(error.request)
    )


def _verdict(
    category: str,
    layer: str,
    code: str | None,
    step: str | None,
    status: int | None,
    *,
    recheck: bool = False,
) -> Verdict:
    return Verdict(PRODUCT[category], category, layer, code, step, status, recheck)


def _blank(value: Any) -> bool:
    """빈 값: None, 공백뿐인 글, 속이 모두 빈 목록 · 객체. 좌표는 보지 않는다.
    밑줄 두 개로 시작하는 키(요약이 심는 경로 `__loc__`)는 값이 아니다"""
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, dict):
        if "_value" in value:
            # 엔진 값 한 칸({_value, page, coordinates}). 쪽과 좌표는 빈 값에도 온다
            return _blank(value["_value"])
        return all(_blank(v) for k, v in value.items() if not k.startswith("__"))
    if isinstance(value, list):
        return all(_blank(v) for v in value)
    return False


def required_fields(schema: dict[str, Any]) -> list[str]:
    """추출 스키마 설정의 필수 항목(JSON Schema 맨 위 `required`). 없으면 빈 목록"""
    inner = (schema.get("json_schema") or {}).get("schema") or {}
    found = inner.get("required")
    if not isinstance(found, list):
        return []
    return [name for name in found if isinstance(name, str)]


# EMPTY_RESULT 사유(H-2, 04.01 [PO 확정 12-15]). 작업에 하나만, 앞쪽이 먼저
ALL_EMPTY = "ALL_EMPTY"  # 이름과 생년월일을 포함해 모든 값이 빈 값
CONTENT_EMPTY = "CONTENT_EMPTY"  # 문서 머리(환자 정보)만 있고 요약 항목이 모두 빈 값
REQUIRED_EMPTY = "REQUIRED_EMPTY"  # 병원이 정한 필수 항목 일부가 빈 값
EMPTY_REASONS = (ALL_EMPTY, CONTENT_EMPTY, REQUIRED_EMPTY)
# 04.02 '의료진 화면'(표식 행마다 한 줄). 표식 자체는 의료진 상태를 바꾸지 않는다
EXCLUDED, NO_CONTENT, UNCHANGED = "EXCLUDED", "NO_CONTENT", "UNCHANGED"
CLINICIAN_VIEW = {ALL_EMPTY: EXCLUDED, CONTENT_EMPTY: NO_CONTENT}
# 접수 건 줄: 모든 문서가 ALL_EMPTY 면 재접수 필요, 모두 CONTENT_EMPTY 면 내용 없음
REINTAKE = "REINTAKE"
CASE_VIEW = {ALL_EMPTY: REINTAKE, CONTENT_EMPTY: NO_CONTENT}
# 읽기 스키마의 문서 머리(문서 종류 · 발행 기관 · 환자 이름 · 생년월일 등). 요약 항목이
# 아니다(`mediup.forms.HEADERS`)
HEADERS = "record_headers"


@dataclass(frozen=True)
class Empty:
    """빈 결과 사유. items 는 REQUIRED_EMPTY 의 항목 이름(값은 싣지 않는다)"""

    reason: str
    items: tuple[str, ...] = ()

    def view(self) -> dict[str, Any]:
        return {"reason": self.reason, "items": list(self.items)}


def empty_reason(values: dict[str, Any], schema: dict[str, Any]) -> Empty | None:
    """completed 읽기의 빈 결과 사유. 빈 결과가 아니면 None(H-2)

    값은 extract 행 content 에서 읽은 것이다. 빈 값에도 쪽과 좌표가 붙어 오므로 좌표로
    값 유무를 판단하지 않는다(별첨2 H). 필수 항목은 코드에 박지 않고 추출 스키마의
    `required` 에서 읽고, 없으면 REQUIRED_EMPTY 는 나오지 않는다. 판정은 여기 하나이고
    의료진 화면은 이 값을 모아 쓴다.
    """
    if _blank(values):
        return Empty(ALL_EMPTY)
    if _blank({k: v for k, v in values.items() if k != HEADERS}):
        return Empty(CONTENT_EMPTY)
    missing = tuple(n for n in required_fields(schema) if _blank(values.get(n)))
    if missing:
        return Empty(REQUIRED_EMPTY, missing)
    return None


def empty_result(values: dict[str, Any], schema: dict[str, Any]) -> bool:
    """EMPTY_RESULT 표식이 붙는지(04.02 표식)"""
    return empty_reason(values, schema) is not None


def clinician_view(code: str, reason: str | None) -> str:
    """04.02 표식 행의 '의료진 화면' 값"""
    if code == EMPTY_RESULT and reason in CLINICIAN_VIEW:
        return CLINICIAN_VIEW[reason]
    return UNCHANGED
