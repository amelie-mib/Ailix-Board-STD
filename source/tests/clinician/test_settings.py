"""의료진 화면이 읽는 병원 설정 — 운영콘솔이 적용한 값을 그대로 읽는다(Q-C07)"""

from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.console import HospitalSetting
from app.services.clinician import settings as clinician_settings
from app.services.console import settings as console_settings

ORG = "hospital"


def row(name: str, value: object) -> HospitalSetting:
    return HospitalSetting(
        tenant=ORG,
        name=name,
        value=value,
        version=1,
        applied_at=datetime.now(UTC),
        applied_by="synthetic",
    )


async def test_defaults_when_store_is_empty(db_session: AsyncSession) -> None:
    settings.clinician_chat_enabled = False
    loaded = await clinician_settings.load(db_session, ORG)
    assert loaded.chat_installed is False
    assert loaded.record_chat is False  # 화면 G 기본: 질문 기능이 없는 구성
    assert loaded.review is True
    assert loaded.support_patient_check is True
    assert loaded.block_unverified_approve is False
    assert loaded.max_files == 300  # 03.10 ⑧과 같은 제품 고정 값
    assert loaded.upload_grace_minutes == 10
    assert loaded.dual_role_console is False
    assert loaded.approve_defaults == {"SPECIALIST": True, "RESIDENT": False}


async def test_file_size_is_the_smaller_of_hospital_and_engine(
    db_session: AsyncSession,
) -> None:
    settings.clinician_engine_max_file_size_mb = 50
    loaded = await clinician_settings.load(db_session, ORG)
    assert loaded.hospital_max_file_mb == 100
    assert loaded.max_file_mb == 50
    settings.clinician_engine_max_file_size_mb = 200
    db_session.add(row(console_settings.SESSION, {"maxFileSizeMB": 80}))
    await db_session.flush()
    loaded = await clinician_settings.load(db_session, ORG)
    assert loaded.max_file_mb == 80


async def test_console_keys_override_defaults(db_session: AsyncSession) -> None:
    settings.clinician_chat_enabled = True
    db_session.add(
        row(
            console_settings.REVIEW,
            {
                "reviewApproval": False,
                "qaEnabled": False,
                "sourceUnverifiedBlock": True,
            },
        )
    )
    db_session.add(row(console_settings.ACCESS, {"roleCheck": "DENY"}))
    db_session.add(
        row(
            console_settings.SESSION,
            {"clinicianIdleMin": 20, "uploadGraceMin": 0, "dualRoleConsole": True},
        )
    )
    await db_session.flush()
    loaded = await clinician_settings.load(db_session, ORG)
    assert loaded.review is False
    assert loaded.record_chat is False
    assert loaded.doc_pick_chat is False
    assert loaded.block_unverified_approve is True
    assert loaded.support_patient_check is False
    assert loaded.idle_minutes == 20
    assert loaded.upload_grace_minutes == 0
    assert loaded.dual_role_console is True


async def test_chat_needs_install_value(db_session: AsyncSession) -> None:
    """설치 chatEnabled 가 꺼져 있으면 병원 설정이 켜져 있어도 질문 기능이 없다"""
    settings.clinician_chat_enabled = False
    db_session.add(row(console_settings.REVIEW, {"qaEnabled": True}))
    await db_session.flush()
    loaded = await clinician_settings.load(db_session, ORG)
    assert loaded.record_chat is False


def test_browser_view_hides_engine_and_install_values() -> None:
    built = clinician_settings.build(clinician_settings.default_applied())
    view = built.for_browser()
    assert set(view) == {
        "chat",
        "docPickChat",
        "review",
        "blockUnverifiedApprove",
        "supportPatientCheck",
        "idleMinutes",
        "maxFiles",
        "maxFileMB",
    }
