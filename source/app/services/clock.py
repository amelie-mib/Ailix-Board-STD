"""현재 시각과 병원 날짜를 읽는 한 곳(ADM 04.01 '시각과 날짜 기준')

저장은 UTC 다. '오늘', 직접 입력 날짜, 진료 예정일은 병원 시간대(설치 값
MEDIUP_HOSPITAL_TIMEZONE, 기본 Asia/Seoul)로 센다. 시험은 now 를 고정 시계로 바꾼다.
"""

from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

from app.config import settings


def now() -> datetime:
    return datetime.now(UTC)


def zone() -> ZoneInfo:
    return ZoneInfo(settings.mediup_hospital_timezone)


def today() -> date:
    """병원 날짜로 오늘"""
    return now().astimezone(zone()).date()


def day_start(value: date) -> datetime:
    """병원 날짜 value 의 0시(UTC)"""
    return datetime.combine(value, time.min, zone()).astimezone(UTC)


def aware(value: datetime) -> datetime:
    """SQLite 는 시간대 없이 돌려준다. 저장은 UTC 라 UTC 를 붙인다"""
    return value if value.tzinfo else value.replace(tzinfo=UTC)
