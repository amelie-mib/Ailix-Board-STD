"""역할과 권한 (ADM 02.04, 의료진 00.05)

운영 권한으로는 환자 원본 · 요약 · 대화에 닿지 않는다. 메뉴와 API 는 같은 표로 거른다.
"""

from typing import Literal, get_args

ServiceRole = Literal["clinician", "support", "intake"]
OpsRole = Literal[
    "operator", "account_manager", "policy_manager", "security_officer", "system_admin"
]
Position = Literal["SPECIALIST", "RESIDENT"]
Extra = Literal[
    "reprocess",
    "delete_run",
    "audit_export",
    "restore",
    "update_apply",
    "notice_post",
    "release_approve",
]

SERVICE_ROLES: tuple[str, ...] = get_args(ServiceRole)
OPS_ROLES: tuple[str, ...] = get_args(OpsRole)
POSITIONS: tuple[str, ...] = get_args(Position)
EXTRAS: tuple[str, ...] = get_args(Extra)
# 운영 전용 계정의 의료진 서비스 역할 자리
NO_SERVICE = "none"

# 의료진 화면 권한(00.05). 승인은 의료진 역할에만, 직위 기본값과 계정별 예외로 정한다
SERVICE_PERMISSIONS: dict[str, frozenset[str]] = {
    "clinician": frozenset(
        {"read", "intake", "edit", "copy", "export", "delete", "consult"}
    ),
    "support": frozenset({"read", "intake", "edit"}),
    "intake": frozenset({"intake"}),
}

OPERATOR, ACCOUNTS, POLICY, SECURITY, SYSTEM = OPS_ROLES
ALL_OPS = frozenset(OPS_ROLES)


def _roles(*names: str) -> frozenset[str]:
    return frozenset(names)


# 왼쪽 메뉴 8개(병원 운영)와 메뉴 아래 화면. ADM 02.04 역할 표의 기본 권한
# (운영자 = 현황 · 작업 확인, 계정관리자 = 사용자 · 역할 변경, 정책관리자 = 설정,
# 보안담당자 = 감사 조회 · 외부 지원 계정 승인, 시스템관리자 = 상태 · 백업 · 업데이트)에
# 화면마다 기획 머리(SCR-ADM-…)가 적은 역할을 더했다. 메뉴는 그 아래 화면 하나라도
# 열 수 있는 역할에게 보이고, 누르면 그 역할이 열 수 있는 첫 화면으로 간다.
# 아직 만들지 않은 묶음의 화면은 메뉴 첫 주소 하나에 모아 두었다(역할은 합집합).
MENU: tuple[tuple[str, tuple[tuple[str, str, frozenset[str]], ...]], ...] = (
    # 01.01 운영 역할 전체, 01.02 운영자 · 시스템관리자, 01.03 운영자 · 보안담당자
    (
        "overview",
        (
            ("01.01", "/console/overview", ALL_OPS),
            ("01.02", "/console/alerts", _roles(OPERATOR, SYSTEM)),
            ("01.03", "/console/usage", _roles(OPERATOR, SECURITY)),
        ),
    ),
    (
        "accounts",
        (
            ("02.01", "/console/accounts", _roles(ACCOUNTS)),
            ("02.04", "/console/roles", _roles(ACCOUNTS, SECURITY)),
            ("02.03", "/console/access-stop", _roles(ACCOUNTS)),
            ("02.06", "/console/reassign", _roles(ACCOUNTS)),
        ),
    ),
    # 병원 설정 화면은 운영 역할 모두 조회(Q-24). 편집은 API 가 화면 머리의 역할로 검사
    (
        "settings",
        (
            ("03", "/console/settings", ALL_OPS),
            ("03.02", "/console/settings/access", ALL_OPS),
            ("03.03", "/console/settings/review", ALL_OPS),
            ("03.03a", "/console/settings/channels", ALL_OPS),
            ("03.10", "/console/settings/session", ALL_OPS),
            ("03.09", "/console/intake", ALL_OPS),
            ("03.09a", "/console/folders", ALL_OPS),
            # 03.05 · 03.05a 정책관리자(병원 승인자는 Q-26), 03.05b '정책 조회 권한'
            ("03.05", "/console/apply", _roles(POLICY)),
            ("03.05a", "/console/apply/confirm", _roles(POLICY)),
            ("03.05b", "/console/apply/jobs", ALL_OPS),
            # 03.04 보존과 삭제(조회 전체, 편집 03.04a 정책관리자), 03.08 · 03.08a 삭제
            # 요청(정책관리자, 보안담당자), 03.06 충돌 비교, 03.07 변경 이력
            ("03.04", "/console/retention", ALL_OPS),
            ("03.04a", "/console/retention/edit", _roles(POLICY)),
            ("03.08", "/console/deletions", _roles(POLICY, SECURITY)),
            ("03.06", "/console/conflict", _roles(POLICY)),
            ("03.07", "/console/history", ALL_OPS),
        ),
    ),
    # 04.01 · 04.02 · 04.03 운영자(04.03 은 재처리 실행 권한도), 04.04 · 04.05 운영자 ·
    # 시스템관리자. 시스템관리자의 메뉴 첫 화면은 04.04
    (
        "jobs",
        (
            ("04.01", "/console/jobs", _roles(OPERATOR)),
            ("04.04", "/console/queue", _roles(OPERATOR, SYSTEM)),
            ("04.05", "/console/errors", _roles(OPERATOR, SYSTEM)),
        ),
    ),
    # 05.01 시스템관리자 · 운영자, 05.02 시스템관리자, 05.04 시스템관리자 · 정책관리자.
    # 정책관리자의 메뉴 첫 화면은 05.04
    (
        "health",
        (
            ("05.01", "/console/health", _roles(SYSTEM, OPERATOR)),
            ("05.02", "/console/health/detail", _roles(SYSTEM)),
            ("05.03", "/console/health/license", _roles(SYSTEM)),
            ("05.04", "/console/health/alerts", _roles(SYSTEM, POLICY)),
        ),
    ),
    # 06.01 보안담당자. 06.02 · 06.02a 는 추가 권한 '감사 내보내기'도 서버가 확인한다
    (
        "audit",
        (
            ("06.01", "/console/audit", _roles(SECURITY)),
            ("06.02", "/console/audit/export", _roles(SECURITY)),
            ("06.02a", "/console/audit/exports", _roles(SECURITY)),
        ),
    ),
    # 07 시스템 운영: 시스템관리자. 07.02 복구 · 07.04 업데이트 실행은 추가 권한
    # '복구' · '업데이트 적용'을 서버가 다시 본다. 07.07 ~ 07.09 는 작업 번호
    # 주소라 표에 두지 않는다(console_ui 가 07.01 과 같은 역할로 연다)
    (
        "system",
        (
            ("07.01", "/console/system/backups", _roles(SYSTEM)),
            ("07.05", "/console/system/backups/policy", _roles(SYSTEM)),
            ("07.02", "/console/system/restore", _roles(SYSTEM)),
            ("07.03", "/console/system/update", _roles(SYSTEM)),
            ("07.04", "/console/system/update/apply", _roles(SYSTEM)),
            ("07.06", "/console/system/setup", _roles(SYSTEM)),
        ),
    ),
    # 08.01 운영자 · 시스템관리자, 08.06a 운영자 · 시스템관리자(요청)와
    # 보안담당자(승인), 08.03 운영자(저장 · 게시는 추가 권한 '공지 게시'),
    # 08.02 시스템관리자 · 보안담당자(반출 승인). 08.02 는 08.01 ⑩ 에서만 들어와
    # 메뉴 첫 화면이 되지 않게 끝에 둔다
    (
        "support",
        (
            ("08.01", "/console/support", _roles(OPERATOR, SYSTEM)),
            ("08.06a", "/console/support/vendor", _roles(OPERATOR, SYSTEM, SECURITY)),
            ("08.03", "/console/support/notices", _roles(OPERATOR)),
            ("08.02", "/console/support/bundles", _roles(SYSTEM, SECURITY)),
        ),
    ),
)

# 화면 주소 → (메뉴, 열 수 있는 역할). 서버가 화면 요청마다 이 표로 검사한다
SCREENS: dict[str, tuple[str, frozenset[str]]] = {
    path: (menu, allowed) for menu, screens in MENU for _, path, allowed in screens
}

# 로그인 뒤 첫 화면. 계정관리자는 02.01 [PO 결정], 운영자 · 시스템관리자는 01.01
# (01.01 머리 '첫 화면: 운영자, 시스템관리자'). 그 밖은 02.04 기본 권한의 메뉴
FIRST_SCREEN: tuple[tuple[str, str], ...] = (
    (ACCOUNTS, "/console/accounts"),
    (OPERATOR, "/console/overview"),
    (SYSTEM, "/console/overview"),
    (POLICY, "/console/settings"),
    (SECURITY, "/console/audit"),
)


def menu_for(roles: frozenset[str]) -> list[dict[str, str]]:
    items = []
    for key, screens in MENU:
        href = next((path for _, path, allowed in screens if roles & allowed), None)
        if href is not None:
            items.append({"key": key, "href": href})
    return items


def first_screen(roles: frozenset[str]) -> str:
    for role, path in FIRST_SCREEN:
        if role in roles:
            return path
    return "/console/overview"


# 추가 권한 7종(02.04 ⑦)과 붙일 수 있는 운영 역할(02.04 역할 표 '추가 권한과 제약')
EXTRA_BASE: dict[str, str] = {
    "reprocess": OPERATOR,
    "delete_run": POLICY,
    "audit_export": SECURITY,
    "restore": SYSTEM,
    "update_apply": SYSTEM,
    "notice_post": OPERATOR,
    "release_approve": SECURITY,
}


def conflicts(ops: set[str], extras: set[str], pairs: list[list[str]]) -> bool:
    """02.04 역할 조합: 같은 사람에게 '요청'과 '승인'을 함께 주는지"""
    held = ops | extras
    return any(set(pair) <= held for pair in pairs)
