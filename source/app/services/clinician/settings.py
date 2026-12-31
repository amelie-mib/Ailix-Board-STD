"""의료진 화면이 읽는 병원 설정과 설치 설정

병원 설정은 운영콘솔이 적용한 값(app/services/console/settings.py 의 applied)을 그대로
읽는다. 키 이름과 기본값은 운영콘솔 코드가 정하고, 의료진 쪽은 새 키를 만들지 않는다.

| ADM 항목 | 운영콘솔 키(묶음 · 키) | Applied 필드 |
|---|---|---|
| 03.02 ⑬ 진료지원 환자 확인 | access.roleCheck | role_check |
| 03.03 검토와 승인 | review.reviewApproval | review_approval |
| 03.03 기록에 질문하기 | review.qaEnabled | qa_enabled |
| 03.03 문서를 골라 질문하기 | review.qaDocSelect | qa_doc_select |
| 03.03 미대조 줄 승인 차단 | review.sourceUnverifiedBlock | source_unverified_block |
| 03.03 ④ 직위별 승인 권한 기본값 | review.approverDefault | approve_defaults |
| 03.10 ① 자동 로그아웃 | session.clinicianIdleMin | clinician_idle_min |
| 03.10 ③ 전송 중 유예 | session.uploadGraceMin | upload_grace_min |
| 03.10 ⑤ 겸임 계정의 운영콘솔 열기 | session.dualRoleConsole | dual_role_console |
| 03.10 ⑨ 파일 하나의 크기 | session.maxFileSizeMB | max_file_size_mb |

한 번에 올리는 파일 수는 병원 설정이 아닌 제품 고정 값이라 운영콘솔 03.10 ⑧과 같은
값(app/services/console/policy.py 의 intake_limits · MAX_FILES_PER_INTAKE)을
읽는다. 설치 설정값(chatEnabled, engineMaxFileSizeMB)은 app/config.py 에서만 읽는다.
"""

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.services.console import policy as console_policy
from app.services.console import settings as console_settings


@dataclass(frozen=True)
class ClinicianSettings:
    chat_installed: bool  # 설치 chatEnabled
    record_chat: bool  # 화면 G: 질문 기능이 꺼지면 묻기 묶음 · 질문 패널을 숨김
    doc_pick_chat: bool
    review: bool  # 화면 H: 검토와 승인이 꺼지면 검토 묶음을 숨김
    block_unverified_approve: bool
    support_patient_check: bool
    dept_intake_view: bool
    approve_defaults: dict[str, bool]
    idle_minutes: int
    upload_grace_minutes: int
    dual_role_console: bool
    max_files: int
    hospital_max_file_mb: int
    engine_max_file_mb: int

    @property
    def max_file_mb(self) -> int:
        """실제 한도 = min(병원 값, 엔진 값). 03.02 문구와 접수 검사가 같은 값을 쓴다"""
        return min(self.hospital_max_file_mb, self.engine_max_file_mb)

    def for_browser(self) -> dict[str, object]:
        return {
            "chat": self.record_chat,
            "docPickChat": self.doc_pick_chat,
            "review": self.review,
            "blockUnverifiedApprove": self.block_unverified_approve,
            "supportPatientCheck": self.support_patient_check,
            "idleMinutes": self.idle_minutes,
            "maxFiles": self.max_files,
            "maxFileMB": self.max_file_mb,
        }


def build(applied: console_settings.Applied) -> ClinicianSettings:
    chat_installed = settings.clinician_chat_enabled
    record_chat = chat_installed and applied.qa_enabled
    return ClinicianSettings(
        chat_installed=chat_installed,
        record_chat=record_chat,
        doc_pick_chat=record_chat and applied.qa_doc_select,
        review=applied.review_approval,
        block_unverified_approve=applied.source_unverified_block,
        support_patient_check=applied.role_check != "DENY",
        dept_intake_view=applied.dept_intake_view,
        approve_defaults=applied.approve_defaults,
        idle_minutes=applied.clinician_idle_min,
        upload_grace_minutes=applied.upload_grace_min,
        dual_role_console=applied.dual_role_console,
        max_files=console_policy.MAX_FILES_PER_INTAKE,
        hospital_max_file_mb=applied.max_file_size_mb,
        engine_max_file_mb=settings.clinician_engine_max_file_size_mb,
    )


def default_applied() -> console_settings.Applied:
    """저장소를 읽지 않는 화면(미리보기)의 값. 운영콘솔 기본값과 같다"""
    return console_settings.Applied(
        clinician_idle_min=settings.mediup_session_idle_minutes,
        console_idle_min=settings.operator_idle_minutes,
        dual_role_console=False,
        approve_defaults={"SPECIALIST": True, "RESIDENT": False},
        dept_intake_view=False,
    )


async def load(db: AsyncSession, tenant: str) -> ClinicianSettings:
    """값을 읽지 못하면 예외가 그대로 올라간다. 부르는 쪽이 허용으로 처리하지 않는다"""
    return build(await console_settings.applied(db, tenant))
