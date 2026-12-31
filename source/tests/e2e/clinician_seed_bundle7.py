"""묶음 7 브라우저 시험용 합성 접수 건. 값과 문서는 모두 합성이다.

묶음 4 접수 건에 'planned' 하나를 더한다. 계획(2절) · 최근 경과(3절)가 채워지고
진료 의뢰(1절)는 빠진 요약이라 절 번호를 다시 매기면 드러난다(12-22 PO 2).
    python -m tests.e2e.clinician_seed_bundle7
"""

import asyncio

from httpx import AsyncClient

from tests.clinician.approval_copy import with_plan_and_course
from tests.e2e import clinician_seed_bundle4
from tests.e2e.clinician_seed_bundle4 import BIRTH, NAME
from tests.e2e.clinician_seed_cases import confirm, upload
from tests.mediup.test_gate_api import _read


async def planned(client: AsyncClient, h: dict[str, str], refs: dict[str, str]) -> None:
    refs["planned"] = await upload(client, h)
    await _read([with_plan_and_course(NAME, BIRTH) for _ in range(2)])
    await confirm(client, h, refs["planned"])


if __name__ == "__main__":
    asyncio.run(clinician_seed_bundle4.main(planned))
