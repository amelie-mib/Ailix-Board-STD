"""의료진 서비스 상태 사전 — 상태 이름 · 배지 톤 · 다음 행동의 단일 원본

기준: Figma 00.08 상태 사전(1861:36667)과 00.10 'StatusBadge 톤과 와이어에서 쓰는 말'.
옮긴 표는 docs/clinician/00-rules.md 「00.08 상태 사전」. 모든 화면은 여기서 읽는다 —
같은 상태 이름은 어디서나 같은 톤이다
(00.10 금지 17, tests/clinician/test_status_dictionary.py).

- 개발 값(code)은 00.08 의 '개발 값(제안)'.
  00.08 에 없는 이름의 값은 이 저장소의 제안이다
  (`proposed=True`). 개발(MAX) 확인 뒤 확정한다.
- tone 이 None 이면 00.10 톤 표에 없는 이름이다. 그 상태를 쓰는 블록을 만들 때 와이어의
  기준/StatusBadge 톤으로 채운다. 그 전에는 배지로 그리지 못한다
  (badge_tone() 이 막음, Q-C05).
- kind="meta" 는 배지가 아니라 보조 문구
  (00.10 3장: 다른 사람이 처리한 결과는 상태가 아님).
- kind="banner" 는 00.08 톤 칸이 '–'인 서비스 · 계정 상태. 배지가 아니라 화면 배너와
  비활성 버튼으로 보인다(새 접수 제한, 비밀번호 변경 필요).
- 다음 행동은 버튼(button)이나 링크(link) 이름. 상태 자체는 누르지 않는다(00.09).
"""

from dataclasses import dataclass, field
from typing import Literal

Tone = Literal["neutral", "success", "warning", "info", "error", "brand-soft"]
TONES: tuple[Tone, ...] = (
    "neutral",
    "success",
    "warning",
    "info",
    "error",
    "brand-soft",
)
Kind = Literal["badge", "meta", "banner"]


@dataclass(frozen=True)
class Action:
    kind: Literal["button", "link"]
    label_key: str
    screen: str | None = None


@dataclass(frozen=True)
class Status:
    code: str
    label_key: str
    subject: Literal["case", "file", "bundle", "item", "line", "service", "account"]
    tone: Tone | None
    kind: Kind = "badge"
    actions: tuple[Action, ...] = field(default_factory=tuple)
    proposed: bool = False


def _b(label_key: str, screen: str | None = None) -> Action:
    return Action("button", label_key, screen)


def _l(label_key: str, screen: str | None = None) -> Action:
    return Action("link", label_key, screen)


STATUSES: tuple[Status, ...] = (
    # --- 접수 건 -------------------------------------------------------
    Status(
        "PROCESSING",
        "clinician.status.processing",
        "case",
        "info",
        actions=(_l("clinician.action.view_progress", "04.02"),),
    ),
    Status(
        "NEEDS_PATIENT_CHECK",
        "clinician.status.needs_patient_check",
        "case",
        "warning",
        actions=(_b("clinician.action.check_and_open", "03.03"),),
    ),
    Status(
        "SUMMARY_READY",
        "clinician.status.summary_ready",
        "case",
        "success",
        actions=(_b("clinician.action.view_summary", "04.01"),),
    ),
    Status(
        "NEEDS_REINTAKE",
        "clinician.status.needs_reintake",
        "case",
        "error",
        actions=(_l("clinician.action.view_reason", "03.04"),),
    ),
    Status(
        "REINTAKEN",
        "clinician.status.reintaken",
        "case",
        "neutral",  # 03.01 와이어 기준/StatusBadge Tone=Neutral(12-16)
        actions=(_b("clinician.action.cancel_planned_delete"),),
    ),
    Status(
        "DELETE_REQUESTED",
        "clinician.status.delete_requested",
        "case",
        "warning",
        actions=(
            _b("clinician.action.cancel_delete_request"),
            _b("clinician.action.request_restore"),
        ),
    ),
    # 03.01 화면 B 와이어 Tone=Info(12-16)
    Status("RESTORE_REQUESTED", "clinician.status.restore_requested", "case", "info"),
    Status(
        "RESTORE_REJECTED",
        "clinician.status.restore_rejected",
        "case",
        "neutral",  # 03.01 화면 B 와이어 Tone=Neutral(12-16)
        actions=(_b("clinician.action.view_reason"),),
    ),
    Status(
        "DELETE_CANCELLED",
        "clinician.status.delete_cancelled",
        "case",
        None,
        kind="meta",
        actions=(_l("clinician.action.view_reason"),),
    ),
    Status(
        "UNASSIGNED",
        "clinician.status.unassigned",
        "case",
        None,
        actions=(_b("clinician.action.assign_clinician"),),
    ),
    Status("REASSIGN_PENDING", "clinician.status.reassign_pending", "case", None),
    Status("INTAKE_REJECTED", "clinician.status.intake_rejected", "bundle", None),
    Status(
        "ASSIGNEE_CHANGE_REQUESTED",
        "clinician.status.assignee_change_requested",
        "case",
        None,
        kind="meta",
    ),
    Status(
        "ASSIGNEE_CHANGE_REJECTED",
        "clinician.status.assignee_change_rejected",
        "case",
        None,
        kind="meta",
        actions=(_l("clinician.action.view_reject_reason", "03.01"),),
    ),
    # --- 파일(전송) ----------------------------------------------------
    Status("FILE_QUEUED", "clinician.status.file_queued", "file", None),
    Status("FILE_UPLOADING", "clinician.status.file_uploading", "file", None),
    Status("FILE_RECEIVED", "clinician.status.file_received", "file", None),
    Status(
        "FILE_FAILED",
        "clinician.status.file_failed",
        "file",
        None,
        actions=(_b("clinician.action.resend_failed"),),
    ),
    Status("FILE_REJECTED", "clinician.status.file_rejected", "file", "error"),
    # --- 파일(AI 환자 정보 찾기) ----------------------------------------
    Status("ID_SEARCHING", "clinician.status.id_searching", "file", "info"),
    Status("ID_FOUND", "clinician.status.id_found", "file", None),
    Status("ID_NOT_FOUND", "clinician.status.not_found", "file", "neutral"),
    Status(
        "ID_FAILED",
        "clinician.status.id_failed",
        "file",
        None,
        actions=(_b("clinician.action.view_failure_reason"),),
    ),
    # --- 파일(03.03 환자 확인 표) ---------------------------------------
    Status(
        "CHECK_RUNNING", "clinician.status.check_running", "file", None, proposed=True
    ),
    Status("CHECK_DONE", "clinician.status.check_done", "file", None, proposed=True),
    Status(
        "CHECK_UNAVAILABLE",
        "clinician.status.check_unavailable",
        "file",
        None,
        proposed=True,
    ),
    Status("MATCH", "clinician.status.match", "file", "success"),
    Status("MISMATCH", "clinician.status.mismatch", "file", "error"),
    Status("EXCLUDED", "clinician.status.excluded", "file", None),
    # --- 요약 항목, 문장, 검토 줄 --------------------------------------
    Status(
        "NOT_FOUND",
        "clinician.status.not_found",
        "item",
        "neutral",
        actions=(_b("clinician.action.view_searched_documents"),),
    ),
    Status(
        "SOURCE_CHECK_NEEDED",
        "clinician.status.source_check_needed",
        "item",
        "warning",
        actions=(_b("clinician.action.compare_source"),),
    ),
    Status(
        "EDITED",
        "clinician.status.edited",
        "line",
        "neutral",
        actions=(_b("clinician.action.go_to_line"),),
    ),
    Status(
        "TIME_CHECK",
        "clinician.status.time_check",
        "line",
        "warning",
        actions=(_b("clinician.action.go_to_line"),),
    ),
    Status(
        "SOURCE_MISMATCH",
        "clinician.status.source_mismatch",
        "line",
        None,
        actions=(_b("clinician.action.go_to_line"),),
    ),
    Status(
        "DRAFT_OPEN",
        "clinician.status.draft_open",
        "case",
        "info",
        actions=(_b("clinician.action.review"),),
    ),
    Status(
        "APPROVED",
        "clinician.status.approved",
        "case",
        "brand-soft",
        actions=(
            _b("clinician.action.view_approved"),
            _b("clinician.action.review_again"),
        ),
    ),
    # --- 00.08 톤 '–': 배지 없이 배너로 보이는 서비스 · 계정 상태 -------------
    # 새 접수 제한(12-14 D-01): 사유 LICENSE_EXPIRED · MAINTENANCE · STORAGE_FULL
    Status(
        "INTAKE_LIMITED",
        "clinician.status.intake_limited",
        "service",
        None,
        kind="banner",
        actions=(_b("clinician.intake.limit.recheck"),),
    ),
    # 비밀번호 변경 필요(12-14 D-05). 운영콘솔 '초대됨'과 같은 상태
    Status(
        "PASSWORD_CHANGE_REQUIRED",
        "clinician.status.password_change_required",
        "account",
        None,
        kind="banner",
        actions=(_b("clinician.action.change_password"),),
    ),
    # --- 00.10 톤 표에만 있는 이름(00.08 표 밖) ---------------------------
    Status(
        "FROM_ANSWER", "clinician.status.from_answer", "line", "neutral", proposed=True
    ),
    Status("EDITING", "clinician.status.editing", "line", "neutral", proposed=True),
    Status("READ_ONLY", "clinician.status.read_only", "case", "neutral", proposed=True),
    Status(
        "PATIENT_CONFIRMED",
        "clinician.status.patient_confirmed",
        "case",
        "success",
        proposed=True,
    ),
    Status("DONE", "clinician.status.done", "file", "success", proposed=True),
    Status("CHECKED", "clinician.status.checked", "line", "success", proposed=True),
    Status(
        "SUMMARIZING", "clinician.status.summarizing", "case", "info", proposed=True
    ),
    Status("FAILED", "clinician.status.failed", "file", "error", proposed=True),
    Status("NEW", "clinician.status.new", "line", "brand-soft", proposed=True),
)

BY_CODE: dict[str, Status] = {s.code: s for s in STATUSES}


class UndecidedTone(LookupError):
    """00.10 톤 표에 없는 이름. 와이어의 톤을 확인하기 전에는 배지로 그리지 않는다"""


def get(code: str) -> Status:
    return BY_CODE[code]


def badge_tone(code: str) -> Tone:
    status = BY_CODE[code]
    if status.kind != "badge":
        raise UndecidedTone(f"{code} 는 배지가 아니다({status.kind})")
    if status.tone is None:
        raise UndecidedTone(code)
    return status.tone


def for_browser() -> dict[str, dict[str, object]]:
    """화면에 심는 표(#cl-status). 이름은 i18n 키로 보내고 화면이 언어에 맞게 고른다"""
    return {
        s.code: {
            "label": s.label_key,
            "tone": s.tone,
            "kind": s.kind,
            "actions": [
                {"kind": a.kind, "label": a.label_key, "screen": a.screen}
                for a in s.actions
            ],
        }
        for s in STATUSES
    }
