"""의료진 브라우저 시험용 DB 를 만들고 합성 계정을 심는다. 값은 모두 합성이다.

`clinician_server` 픽스처가 서버를 띄우기 전에 같은 env 로 부른다:
    python -m tests.e2e.clinician_seed
"""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from app.models import Base
from app.models.database import async_session_maker, engine
from app.models.local_account import LocalAccount
from app.services.console import accounts
from app.services.mediup import local_credentials as local

TENANT = "hospital"
PASSWORD = "Synthetic Pass 508."
# (아이디, 이름, 역할, 직위, 소속, 운영 역할, 겸임, 상태)
PEOPLE = [
    ("doc01", "김의료", "clinician", "SPECIALIST", "내과", [], False, "active"),
    ("doc02", "이의료", "clinician", "SPECIALIST", "내과", [], False, "active"),
    ("int01", "정접수", "intake", None, "진료협력센터", [], False, "active"),
    (
        "dual01",
        "한겸임",
        "clinician",
        "SPECIALIST",
        "내과",
        ["account_manager"],
        True,
        "active",
    ),
    ("new01", "오신규", "clinician", "SPECIALIST", "외과", [], False, "temporary"),
    ("new02", "유신규", "clinician", "SPECIALIST", "외과", [], False, "temporary"),
]


async def main() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    now = datetime.now(UTC)
    async with async_session_maker() as db:
        for login, name, role, position, dept, ops, dual, state in PEOPLE:
            db.add(
                LocalAccount(
                    tenant=TENANT,
                    login=login,
                    subject="u_" + uuid4().hex,
                    issue_request=str(uuid4()),
                    display=name,
                    department=dept,
                    role=role,
                    position=position,
                    ops_roles=ops,
                    extra_permissions=[],
                    dual_console=dual,
                    dept_intake_view=False,
                    # 운영콘솔이 계정을 만들 때와 같은 권한 상한(직위 기본 승인값)
                    ceiling=accounts.clinical_ceiling(role, position == "SPECIALIST"),
                    password_hash=await local.hash_secret(PASSWORD),
                    credential_tag="local:" + uuid4().hex,
                    state=state,
                    version=1,
                    failures=0,
                    initial_until=now + timedelta(hours=72)
                    if state == "temporary"
                    else None,
                    operation=str(uuid4()),
                    actor="seed",
                    created_at=now,
                )
            )
        await db.commit()
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
