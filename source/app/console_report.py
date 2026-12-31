"""백업 작업과 설치 도구가 운영콘솔에 결과를 보고한다 (ADM 07.01, 07.07 · 07.09)

    python -m app.console_report backup --result CREATED \
        --scope DB,FILES,SETTINGS,AUDIT,CHAT \
        --key-ref "HSM-01/slot3" --storage SEPARATE --db-at 2026-12-15T02:00:00+09:00 \
        --files-at 2026-12-15T02:20:00+09:00 --size 123456789 --duration 1500 \
        --request-id <백업 작업 번호>
    python -m app.console_report ops OPS-041 --phase APPLY --state RUNNING
    python -m app.console_report ops OPS-041 --phase MIGRATE --state FAILED \
        --failure POWER
    python -m app.console_report ops OPS-041 --phase VERIFY --state DONE \
        --engine-version 1.4.0 --model-version AIPACK-2026.12
    python -m app.console_report check OPS-041 --key SYNTHETIC --result PASSED

같은 서버 안에서만 돈다(네트워크 없음). 백업 파일 · 키 값 · 문서 내용은 받지 않는다.
보고가 끊기면 운영콘솔은 그 작업을 '상태 확인 필요'로 보이고 완료로 단정하지 않는다.
"""

import argparse
import asyncio
import sys
from datetime import datetime

from app.config import settings
from app.models.database import async_session_maker
from app.services.console import backups, operations


def _times(args: argparse.Namespace) -> dict[str, str]:
    out = {}
    for key, value in (("DB", args.db_at), ("FILES", args.files_at)):
        if value:
            out[key] = datetime.fromisoformat(value).isoformat()
    return out


async def report_backup(tenant: str, args: argparse.Namespace) -> str:
    scope = [s for s in args.scope.split(",") if s]
    unknown = [s for s in scope if s not in backups.SCOPE]
    if unknown:
        raise ValueError(f"scope: {unknown}")
    failed = [s for s in (args.failed or "").split(",") if s]
    async with async_session_maker() as db:
        # 같은 작업 번호를 다시 보고해도 기록과 감사는 한 번
        again = await backups.by_request(db, tenant, args.request_id)
        if again is not None:
            return backups.label(again.seq)
        run = await backups.add(
            db,
            tenant,
            request_id=args.request_id,
            kind=backups.MENINBLOX,
            source=backups.REPORT,
            started_at=datetime.fromisoformat(args.started_at)
            if args.started_at
            else None,
            finished_at=datetime.fromisoformat(args.finished_at)
            if args.finished_at
            else None,
            result=args.result,
            scope=scope,
            failed_scope=failed,
            scope_times=_times(args),
            key_ref=args.key_ref,
            encrypted=not args.unencrypted,
            storage=args.storage,
            size_bytes=args.size,
            duration_seconds=args.duration,
            created_by="system:backup",
        )
        from app.services import audit_log

        audit_log.record(
            db,
            audit_log.UPDATE,
            run.id,
            actor="backup",
            entity="BackupRun",
            detail={
                "event": "EVT-BACKUP-RUN",
                "tenant": tenant,
                "backupRef": backups.label(run.seq),
                "kind": run.kind,
                "source": backups.REPORT,
                "result": run.result,
                "failedScope": failed,
                "keyMissing": backups.key_missing(run),
            },
            principal_ref=None,
        )
        await db.commit()
        return backups.label(run.seq)


async def report_ops(tenant: str, args: argparse.Namespace) -> str:
    async with async_session_maker() as db:
        op = await operations.report(
            db,
            tenant,
            args.ref,
            phase=args.phase,
            state=args.state,
            failure=args.failure,
            note=args.note,
            engine_version=args.engine_version,
            model_version=args.model_version,
        )
        await db.commit()
        return f"{operations.label(op.seq)} {op.state}"


async def report_check(tenant: str, args: argparse.Namespace) -> str:
    async with async_session_maker() as db:
        op = await operations.report_check(
            db, tenant, args.ref, key=args.key, result=args.result, detail=args.note
        )
        await db.commit()
        return f"{operations.label(op.seq)} {args.key} {args.result}"


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(
        description="운영콘솔에 백업 · 운영 작업 결과를 보고한다"
    )
    sub = top.add_subparsers(dest="what", required=True)
    b = sub.add_parser("backup")
    b.add_argument("--request-id", required=True)
    b.add_argument("--result", required=True, choices=backups.RESULTS)
    b.add_argument("--scope", required=True)
    b.add_argument("--failed", default="")
    b.add_argument("--key-ref")
    b.add_argument("--unencrypted", action="store_true")
    b.add_argument("--storage", choices=(backups.SAME_DEVICE, backups.SEPARATE))
    b.add_argument("--started-at")
    b.add_argument("--finished-at")
    b.add_argument("--db-at")
    b.add_argument("--files-at")
    b.add_argument("--size", type=int)
    b.add_argument("--duration", type=int)
    o = sub.add_parser("ops")
    o.add_argument("ref")
    o.add_argument("--phase", required=True)
    o.add_argument(
        "--state",
        required=True,
        choices=(operations.ACTIVE, operations.DONE, operations.STOPPED),
    )
    o.add_argument("--failure", choices=operations.FAILURE_KINDS)
    o.add_argument("--note", default="")
    # 07.04 ⑦ 업데이트 뒤 엔진 GET /version 값과 모델(AI Pack) 버전
    o.add_argument("--engine-version")
    o.add_argument("--model-version")
    c = sub.add_parser("check")
    c.add_argument("ref")
    c.add_argument("--key", required=True)
    c.add_argument("--result", required=True, choices=operations.CHECK_RESULTS)
    c.add_argument("--note", default="")
    return top


async def main(argv: list[str]) -> int:
    args = parser().parse_args(argv)
    tenant = settings.mediup_console_tenant
    if not tenant:
        print("운영콘솔이 꺼져 있습니다(MEDIUP_CONSOLE_TENANT).", file=sys.stderr)
        return 2
    run = {"backup": report_backup, "ops": report_ops, "check": report_check}[args.what]
    try:
        print(await run(tenant, args))
    except (ValueError, operations.Refused) as exc:
        print(f"보고하지 못했습니다: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
