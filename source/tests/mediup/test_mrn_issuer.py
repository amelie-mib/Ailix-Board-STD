"""08.04 등록번호 발급기관은 접수에 명시한 값만 환자 확인 후 돌려준다."""

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.mediup import Case
from app.services.mediup import intake
from tests.mediup.engine_result import record
from tests.mediup.test_gate_api import FILENAME, _confirm, _read
from tests.mediup.test_intake_api import _declare, _pdf, _put


@pytest.fixture(autouse=True)
def summary_on() -> None:
    settings.mediup_features = ["summary"]


@pytest.mark.parametrize("issuer", ["합성 발급병원", None])
async def test_only_confirmed_patient_displays_explicit_issuer(
    client: AsyncClient, db_session: AsyncSession, issuer: str | None
) -> None:
    extra = {"mrnIssuer": issuer} if issuer else {}
    created = await _declare(client, ["one"], mrn="S-123", **extra)
    assert created.status_code == 201
    case_id = created.json()["caseId"]
    repeat = await _declare(client, ["one"], mrn="S-123", **extra)
    assert repeat.status_code == 200 and repeat.json()["caseId"] == case_id
    changed = await _declare(client, ["one"], mrn="S-123", mrnIssuer="다른 합성기관")
    assert changed.status_code == 422
    if issuer is None:
        case = await db_session.scalar(select(Case).where(Case.public_id == case_id))
        assert case
        # 이전 클라이언트의 기존 접수 요청 해시와 같은 값을 쓴다.
        assert case.request_hash == intake.request_hash(
            {
                "uploads": [{"uploadKey": "one"}],
                "mrn": "S-123",
                "replaces": None,
                "replaceReason": None,
                "reuseDocuments": False,
                "deleteReplaced": False,
            }
        )
    put = await _put(
        client, case_id, "one", [(FILENAME, _pdf("issuer"), "application/pdf")]
    )
    assert put.status_code == 201
    await _read([record()])
    path = f"/api/v1/cases/{case_id}/patient"
    locked = await client.get(path)
    assert locked.status_code == 403 and "S-123" not in locked.text
    await _confirm(client, case_id)
    response = await client.get(path)
    assert response.status_code == 200 and response.json()["mrn"] == "S-123"
    assert response.json().get("mrnIssuer") == issuer
    listing = await client.get("/api/v1/cases")
    assert "S-123" not in listing.text and "mrnIssuer" not in listing.text


@pytest.mark.parametrize("mrn,issuer", [(None, "합성기관"), ("S-123", "기관\n2")])
async def test_issuer_needs_a_number_and_one_line(
    client: AsyncClient,
    mrn: str | None,
    issuer: str,
) -> None:
    rejected = await _declare(client, ["one"], mrn=mrn, mrnIssuer=issuer)
    assert rejected.status_code == 422
    assert rejected.json()["error"]["code"] == "INVALID_MRN_ISSUER"
