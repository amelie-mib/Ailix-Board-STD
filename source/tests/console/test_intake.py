"""ADM 03.09 문서 인입 경로 (TEST-ADM-INT-01, 설정 초안 · 받는 곳 확인 · 권한)"""

import json
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.audit_events import AuditEvent
from app.models.console import HospitalSetting, HospitalSettingDraft
from app.services.console import intake
from app.services.console import settings as hospital
from app.services.console.intake_store import LocalStore
from tests.console.conftest import API, BROWSER, HOST, clinical_login, login, make


async def audit(db: AsyncSession, event: str) -> list[dict]:
    rows = await db.scalars(select(AuditEvent).order_by(AuditEvent.id))
    return [r.detail for r in rows if r.detail and r.detail.get("event") == event]


@pytest.fixture
def root(tmp_path: Path) -> Path:
    base = tmp_path / "intake"
    (base / "scan").mkdir(parents=True)
    settings.mediup_intake_roots = [str(base)]
    return base


async def folder(db: AsyncSession, path: Path, name: str = "스캔 받는 곳") -> str:
    """서버 폴더 방식의 받는 곳이 든 설정 초안. 설치 명령이 만드는 값과 같다"""
    shown = await intake.current(db, "hospital")
    source = intake.Source(intake.new_ref(), name, str(path), "scan", ("진료협력센터",))
    after = replace(shown.config, sources=(*shown.config.sources, source))
    await hospital.save_draft(
        db, "hospital", hospital.INTAKE, after.dump(), shown.version, "seed", "seed"
    )
    await db.commit()
    return source.ref


def body(version: int, **over: object) -> dict:
    value: dict = {
        "profiles": {"direct": True, "scan": False, "export": False, "bulk": False},
        "sources": [],
        "keepDays": 7,
        "pollMin": 5,
        "cutoff": "07:00",
        "manifestMap": {},
        "expectedVersion": version,
        "requestId": str(uuid4()),
    }
    value.update(over)
    return value


async def people(db: AsyncSession) -> None:
    await make(db, "pol01", "정정책", ops=["policy_manager"], dept="의료정보팀")
    await make(db, "sys01", "한시스", ops=["system_admin"], dept="의료정보팀")
    # 받는 곳 추가는 시스템관리자, 인입 방식은 정책관리자(12-21 PO). 겸하면 둘 다 한다
    await make(
        db,
        "adm01",
        "남겸임",
        ops=["policy_manager", "system_admin"],
        dept="의료정보팀",
    )
    await make(db, "ops01", "오운영", ops=["operator"], dept="의료정보팀")
    await make(db, "40115", "정접수", role="intake", dept="진료협력센터")


async def test_scan_applied_opens_today_for_clinicians(
    client: AsyncClient, db_session: AsyncSession, root: Path
) -> None:
    """TEST-ADM-INT-01: 스캔 동시 저장을 적용하면 의료진 첫 화면이 '오늘 진료'"""
    await people(db_session)
    await make(
        db_session,
        "10231",
        "김의료",
        role="clinician",
        position="SPECIALIST",
        dept="내과",
    )
    clinical = await clinical_login(client, "10231")
    before = await client.get(HOST + "/api/v1/clinical-account", headers=clinical)
    assert before.json()["firstScreen"] == "DEFAULT"

    assert (await login(client, "pol01")).status_code == 200
    seen = await client.get(API + "/intake", headers=BROWSER)
    assert seen.status_code == 200 and seen.headers["cache-control"] == "no-store"
    data = seen.json()
    assert data["state"] == "applied" and data["version"] == 0
    assert data["config"]["profiles"] == {
        "direct": True,
        "scan": False,
        "export": False,
        "bulk": False,
    }
    assert data["config"]["keepDays"] == 7 and data["config"]["settleSec"] == 60
    assert data["departments"] == ["진료협력센터"]
    # 있던 받는 곳의 경로는 시스템관리자만 바꾼다(12-21)
    assert data["can"] == {"edit": True, "paths": False, "check": True}

    # 서버 폴더 방식의 새 받는 곳은 설치 명령으로만 더한다(12-21 PO, SMB 직접 접속)
    await folder(db_session, root / "scan")
    [source] = (await client.get(API + "/intake", headers=BROWSER)).json()["config"][
        "sources"
    ]
    on = {"direct": True, "scan": True, "export": False, "bulk": False}
    assert (await login(client, "adm01")).status_code == 200
    saved = await client.put(
        API + "/intake",
        headers=BROWSER,
        json=body(1, profiles=on, sources=[source]),
    )
    assert saved.status_code == 200, saved.text
    draft = saved.json()
    assert draft["state"] == "draft" and draft["version"] == 2
    ref = draft["config"]["sources"][0]["sourceRef"]
    assert ref.startswith("src_")
    # 초안만으로는 의료진 화면이 바뀌지 않는다
    still = await client.get(HOST + "/api/v1/clinical-account", headers=clinical)
    assert still.json()["firstScreen"] == "DEFAULT"
    changed = await audit(db_session, "INTAKE_CONFIG_CHANGED")
    assert [c["changed"] for c in changed] == [["profiles"]]
    # 감사에는 받는 곳 이름만 남고 경로는 없다
    assert [c["sources"] for c in changed] == [["스캔 받는 곳"]]
    assert str(root) not in str(changed)
    assert changed[0]["draft"] is True

    # 적용(ADM 03.05, 묶음 4)이 부를 함수
    await hospital.apply_draft(db_session, "hospital", hospital.INTAKE, "seed")
    await db_session.commit()
    after = await client.get(HOST + "/api/v1/clinical-account", headers=clinical)
    assert after.json()["firstScreen"] == "TODAY"
    applied = (await client.get(API + "/intake", headers=BROWSER)).json()
    assert applied["state"] == "applied" and applied["version"] == 2
    assert applied["summary"]["profiles"] == ["direct", "scan"]
    assert applied["firstScreen"] == "TODAY"


async def test_intake_draft_validation_and_roles(
    client: AsyncClient,
    db_session: AsyncSession,
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 실제 연결 확인은 test_source_check_and_guide(리눅스)가 본다
    monkeypatch.setattr(LocalStore, "probe", LocalStore.available)
    await people(db_session)
    ref = await folder(db_session, root / "scan")
    source = {
        "sourceRef": ref,
        "name": "스캔 받는 곳",
        "path": str(root / "scan"),
        "profile": "scan",
        "deptRefs": ["진료협력센터"],
    }
    assert (await login(client, "adm01")).status_code == 200

    async def put(code: int = 422, **over: object) -> dict:
        res = await client.put(API + "/intake", headers=BROWSER, json=body(1, **over))
        assert res.status_code == code, res.text
        return res.json()["error"]

    # 새 받는 곳과 바꾼 경로는 연결 확인을 거치지 않으면 저장하지 않는다(INT-04)
    for path in (root.parent, root / "scan" / ".." / "..", root / "none"):
        moved = await put(400, sources=[{**source, "path": str(path)}])
        assert moved["code"] == "SOURCE_NOT_VERIFIED"
    fresh = await put(400, sources=[source, {**source, "sourceRef": None}])
    assert fresh["code"] == "SOURCE_NOT_VERIFIED"
    empty = await put(sources=[{**source, "deptRefs": []}])
    assert empty["code"] == "INTAKE_DEPT_REQUIRED"
    assert empty["message"] == (
        "담당 부서가 없으면 담당 미지정 건을 지정할 사람이 없습니다."
    )
    unknown = await put(sources=[{**source, "deptRefs": ["내과"]}])
    assert unknown["code"] == "INTAKE_DEPT_UNKNOWN"
    assert (await put(keepDays=30))["code"] == "KEEP_DAYS"
    assert (await put(pollMin=2))["code"] == "POLL_MINUTES"
    assert (await put(cutoff="09:00"))["code"] == "CUTOFF"
    export = {"direct": True, "scan": False, "export": True, "bulk": False}
    assert (await put(profiles=export))["code"] == "MANIFEST_REQUIRED"
    fixed = await client.put(
        API + "/intake",
        headers=BROWSER,
        json=body(1, profiles={**export, "direct": False}),
    )
    assert fixed.status_code == 422

    first = body(1, sources=[source])
    ok = await client.put(API + "/intake", headers=BROWSER, json=first)
    assert ok.status_code == 200
    # 같은 요청을 다시 보내면 처음 결과, 옛 버전으로 보내면 409
    again = await client.put(API + "/intake", headers=BROWSER, json=first)
    assert again.status_code == 200 and again.json()["version"] == 2
    stale = await client.put(API + "/intake", headers=BROWSER, json=body(1))
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "SETTINGS_CHANGED"

    async def edit(version: int, path: Path, **over: object) -> Response:
        value = {
            "name": "스캔 받는 곳",
            "path": str(path),
            "mode": "scan",
            "departmentIds": ["진료협력센터"],
            "expectedVersion": version,
            "requestId": str(uuid4()),
            **over,
        }
        return await client.put(
            API + f"/intake/sources/{ref}", headers=BROWSER, json=value
        )

    async def verify(path: Path) -> dict:
        res = await client.post(
            API + "/intake/check",
            headers=BROWSER,
            json={"path": str(path), "sourceRef": ref},
        )
        assert res.status_code == 200, res.text
        return res.json()

    # 시스템관리자는 확인을 통과한 경로로 바꾼다. 확인한 값과 다르면 저장하지 않는다
    (root / "scan2").mkdir()
    assert (await login(client, "sys01")).status_code == 200
    sys_view = (await client.get(API + "/intake", headers=BROWSER)).json()
    assert sys_view["can"] == {"edit": False, "paths": True, "check": True}
    bare = await edit(2, root / "scan2")
    assert bare.status_code == 400
    assert bare.json()["error"]["code"] == "SOURCE_NOT_VERIFIED"
    other = (await verify(root / "scan"))["verificationId"]
    assert (await edit(2, root / "scan2", verificationId=other)).status_code == 400
    token = (await verify(root / "scan2"))["verificationId"]
    path_only = await edit(2, root / "scan2", verificationId=token)
    assert path_only.status_code == 200, path_only.text
    renamed = await edit(3, root / "scan2", name="다른 이름")
    assert renamed.status_code == 403
    assert renamed.json()["error"]["code"] == "INTAKE_FIELD_FORBIDDEN"
    moved = {**source, "path": str(root / "scan2")}
    on = {"direct": True, "scan": True, "export": False, "bulk": False}
    for over in ({"profiles": on, "sources": [moved]}, {"sources": []}):
        refused = await client.put(
            API + "/intake", headers=BROWSER, json=body(3, **over)
        )
        assert refused.status_code == 403
        assert refused.json()["error"]["code"] == "INTAKE_FIELD_FORBIDDEN"

    # 정책관리자는 이름 · 방식 · 부서를 고치지만 있던 받는 곳의 경로는 못 바꾼다
    assert (await login(client, "pol01")).status_code == 200
    pol_view = (await client.get(API + "/intake", headers=BROWSER)).json()
    assert pol_view["can"] == {"edit": True, "paths": False, "check": True}
    blocked = await client.put(
        API + "/intake", headers=BROWSER, json=body(3, sources=[source])
    )
    for res in (blocked, await edit(3, root / "scan", verificationId=token)):
        assert res.status_code == 403
        assert res.json()["error"]["code"] == "INTAKE_PATH_FORBIDDEN"
    renamed = await edit(3, root / "scan2", name="외래 스캔")
    assert renamed.status_code == 200, renamed.text

    # 운영자는 읽기만 한다
    assert (await login(client, "ops01")).status_code == 200
    read = await client.get(API + "/intake", headers=BROWSER)
    assert read.status_code == 200
    assert read.json()["can"] == {"edit": False, "paths": False, "check": False}
    denied = await client.put(API + "/intake", headers=BROWSER, json=body(4))
    assert denied.status_code == 403
    no_check = await client.post(API + f"/intake/sources/{ref}/check", headers=BROWSER)
    assert no_check.status_code == 403
    page = await client.get(HOST + "/console/intake")
    assert page.status_code == 200 and 'data-screen="intake"' in page.text

    # 초안은 하나이고 적용된 값은 아직 없다
    drafts = list(await db_session.scalars(select(HospitalSettingDraft)))
    assert [d.version for d in drafts] == [4]
    assert (
        await db_session.scalar(
            select(HospitalSetting).where(HospitalSetting.name == "intake")
        )
        is None
    )


async def test_source_check_and_guide(
    client: AsyncClient, db_session: AsyncSession, root: Path
) -> None:
    await people(db_session)
    assert (await login(client, "sys01")).status_code == 200
    ref = await folder(db_session, root / "scan")

    async def check(path: Path) -> dict:
        res = await client.post(
            API + "/intake/check",
            headers=BROWSER,
            json={"path": str(path), "sourceRef": ref},
        )
        assert res.status_code == 200, res.text
        return res.json()

    good = await check(root / "scan")
    assert good["status"] == "OK" and good["errorRef"] is None
    missing = await check(root / "none")
    assert missing["status"] == "UNREACHABLE" and "verificationId" not in missing
    assert missing["errorRef"].startswith("INT-")
    assert (await check(root.parent))["status"] == "UNREACHABLE"
    # 확인용 파일을 남기지 않는다
    assert list((root / "scan").iterdir()) == []

    assert (await login(client, "adm01")).status_code == 200
    source = {
        "sourceRef": ref,
        "name": "스캔 받는 곳",
        "path": str(root / "scan"),
        "profile": "scan",
        "deptRefs": ["진료협력센터"],
    }
    on = {"direct": True, "scan": True, "export": False, "bulk": False}
    saved = await client.put(
        API + "/intake", headers=BROWSER, json=body(1, profiles=on, sources=[source])
    )
    assert saved.status_code == 200, saved.text
    checked = await client.post(API + f"/intake/sources/{ref}/check", headers=BROWSER)
    assert checked.status_code == 200 and checked.json()["status"] == "OK"
    row = next(
        s
        for s in (await client.get(API + "/intake", headers=BROWSER)).json()["sources"]
    )
    assert row["status"] == "OK" and row["checkedAt"]
    unknown = await client.post(
        API + "/intake/sources/src_000000000000/check", headers=BROWSER
    )
    assert unknown.status_code == 404
    events = await audit(db_session, "INTAKE_SOURCE_CHECKED")
    assert str(root) not in str(events)
    assert [e["status"] for e in events] == ["OK", "UNREACHABLE", "UNREACHABLE", "OK"]

    guide = await client.get(API + "/intake/guide", headers=BROWSER)
    assert guide.status_code == 200
    assert guide.headers["content-type"].startswith("text/plain")
    assert "attachment" in guide.headers["content-disposition"]
    text = guide.content.decode("utf-8-sig")
    assert "등록번호_진료예정일" in text and "HIS와 EMR에는 접근하지 않습니다" in text


@pytest.mark.posix_only
async def test_the_setup_command_registers_a_server_folder(
    db_session: AsyncSession, root: Path
) -> None:
    """[받는 곳 추가]가 받지 않는 서버 폴더(NFS 등)는 설치 명령으로 초안에 더한다"""
    await people(db_session)

    async def register(path: Path, depts: str = "진료협력센터") -> str:
        return await intake.register_folder(
            db_session, "hospital", "외래 스캔", str(path), "scan", [depts]
        )

    for path, depts in (
        (root.parent, "진료협력센터"),
        (root / "none", "진료협력센터"),
        (root / "scan", "없는 부서"),
    ):
        with pytest.raises(ValueError):
            await register(path, depts)
    ref = await register(root / "scan")
    await db_session.commit()
    with pytest.raises(ValueError, match="이미 등록된"):
        await register(root / "scan")
    shown = await intake.current(db_session, "hospital")
    assert shown.draft and [s.ref for s in shown.config.sources] == [ref]
    assert (await intake.applied(db_session, "hospital")).sources == ()
    [event] = await audit(db_session, "INTAKE_CONFIG_CHANGED")
    assert event["sources"] == ["외래 스캔"] and str(root) not in str(event)


def test_new_install_uses_direct_intake_only() -> None:
    """12-22 PO: 새로 설치한 병원은 직접 접수만. 저장된 병원 설정값은 그대로 읽는다"""
    profiles = intake.load(None).dump()["profiles"]
    assert profiles == {"direct": True, "scan": False, "export": False, "bulk": False}
    assert intake.Config().active_sources() == []
    saved = intake.load({"profiles": {"scan": True, "export": True}}).dump()
    assert saved["profiles"]["scan"] is True and saved["profiles"]["export"] is True


def test_intake_copy_follows_figma_v210() -> None:
    """12-22 PO: 03.09 제목 아래 설명, 안내 배너, 두 방식 설명, 하단 안내(Figma)"""
    ko = json.loads(
        (Path(__file__).parents[2] / "app/i18n/ko.json").read_text(encoding="utf-8")
    )
    assert ko["console.intake.subtitle"].endswith(
        "기본은 직접 접수이고, 다른 방식은 병원이 필요할 때 선택합니다."
    )
    assert ko["console.intake.banner"].endswith(
        "인입 방식에 따라 병원 전산 담당자의 설정이 필요할 수 있습니다."
    )
    assert ko["console.intake.direct_desc"].startswith("기본 방식.")
    assert ko["console.intake.scan_desc"].startswith("선택 방식.")
    assert ko["console.intake.footnote"].startswith(
        "자동 인입은 지정한 폴더의 파일을 읽습니다."
    )
