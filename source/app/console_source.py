"""서버에 연결해 둔 폴더를 받는 곳으로 등록한다 (ADM 03.09, 설치 작업)

    python -m app.console_source --name "외래 스캔" --path /srv/mediup-intake/opd \
        --depts 진료협력센터,의무기록팀

운영콘솔의 [받는 곳 추가]는 `\\\\서버\\공유\\폴더` 만 받는다. NFS 처럼 앱이 바로
접속하지 않는 저장소는 설치 담당이 서버에 연결하고(`MEDIUP_INTAKE_ROOTS` 아래) 이
명령으로 등록한다. 설정 초안만 만들므로 정책관리자가 적용 전 확인(03.05)에서
적용해야 쓰인다.
"""

import argparse
import asyncio
import sys

from app.config import settings
from app.exceptions import AppException
from app.models.database import async_session_maker
from app.services.console import intake


async def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="서버 폴더를 받는 곳으로 등록한다")
    parser.add_argument("--name", required=True)
    parser.add_argument("--path", required=True)
    parser.add_argument("--profile", choices=intake.AUTO, default=intake.SCAN)
    parser.add_argument("--depts", required=True, help="담당 부서(쉼표로 구분)")
    args = parser.parse_args(argv)
    tenant = settings.mediup_console_tenant
    if not tenant:
        print("운영콘솔이 꺼져 있습니다(MEDIUP_CONSOLE_TENANT).", file=sys.stderr)
        return 2
    depts = [d.strip() for d in args.depts.split(",") if d.strip()]
    try:
        async with async_session_maker() as db:
            ref = await intake.register_folder(
                db, tenant, args.name.strip(), args.path, args.profile, depts
            )
            await db.commit()
    except (ValueError, AppException) as exc:
        print(f"등록하지 못했습니다: {exc}", file=sys.stderr)
        return 1
    print(f"{ref} 설정 초안에 더했습니다. 운영콘솔 적용 전 확인에서 적용해 주세요.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
