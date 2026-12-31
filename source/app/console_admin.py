"""설치 때 첫 계정관리자를 만든다 (ADM 02.05 의 '초기 관리자')

    python -m app.console_admin --login admin01 --name "이운영"

쓸 수 있는 계정관리자가 이미 있으면 만들지 않는다. 그 뒤의 계정은 운영콘솔 02.05 에서
만든다. 처음 쓸 비밀번호는 이 명령의 출력에만 한 번 나오고, 첫 로그인 때 바꿔야 한다.
초기 관리자를 잃었을 때의 복구는 병원 절차(현장 신원 확인과 2인 승인)를 따른다.
"""

import argparse
import asyncio
import re
import sys
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.database import async_session_maker
from app.models.local_account import LocalAccount
from app.services import audit_log
from app.services.console import roles
from app.services.mediup import local_credentials as local

LOGIN = re.compile(r"[A-Za-z0-9._-]{3,64}")
OPS = ("account_manager", "system_admin")


class Refused(Exception):
    pass


async def create_manager(
    db: AsyncSession, tenant: str, login: str, name: str, dept: str | None
) -> str:
    """첫 계정관리자 계정을 만들고 처음 쓸 비밀번호를 돌려준다"""
    from app.routers.console_accounts import other_managers, tenant_rows

    if not LOGIN.fullmatch(login):
        raise Refused("아이디는 영문, 숫자, 마침표, 밑줄, 하이픈 3 ~ 64자입니다.")
    if not 1 <= len(name.strip()) <= 80:
        raise Refused("이름은 1 ~ 80자입니다.")
    if await other_managers(db, tenant, ""):
        raise Refused(
            "쓸 수 있는 계정관리자가 이미 있습니다. 운영콘솔에서 만들어 주세요."
        )
    if any(r.login == login.casefold() for r in await tenant_rows(db, tenant)):
        raise Refused("이미 쓰는 아이디입니다.")
    now = datetime.now(UTC)
    initial = local.temporary_secret()
    row = LocalAccount(
        tenant=tenant,
        login=login.casefold(),
        subject="u_" + uuid4().hex,
        issue_request=str(uuid4()),
        display=name.strip(),
        department=dept,
        role=roles.NO_SERVICE,
        position=None,
        ops_roles=list(OPS),
        extra_permissions=[],
        dual_console=False,
        dept_intake_view=False,
        ceiling=[],
        password_hash=await local.hash_secret(initial),
        credential_tag="local:" + uuid4().hex,
        state="temporary",
        initial_until=now + timedelta(hours=settings.mediup_temp_password_hours),
        version=1,
        failures=0,
        operation=str(uuid4()),
        actor="install",
        created_at=now,
    )
    db.add(row)
    audit_log.record(
        db,
        audit_log.CREATE,
        row.subject,
        actor="install",
        entity="ConsoleAccount",
        detail={"event": "USER_CREATED", "role": row.role, "opsRoles": list(OPS)},
        principal_ref="install",
    )
    await db.commit()
    return initial


async def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="첫 계정관리자를 만든다")
    parser.add_argument("--login", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--dept")
    args = parser.parse_args(argv)
    tenant = settings.mediup_console_tenant
    if not tenant or not settings.mediup_features:
        print("MEDIUP_CONSOLE_TENANT 와 MEDIUP_FEATURES 를 먼저 설정해 주세요.")
        return 2
    async with async_session_maker() as db:
        try:
            initial = await create_manager(db, tenant, args.login, args.name, args.dept)
        except Refused as error:
            print(error)
            return 1
    print(f"아이디 {args.login.casefold()} 의 처음 쓸 비밀번호: {initial}")
    print("이 값은 다시 볼 수 없습니다. 첫 로그인 때 바꿔야 합니다.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
