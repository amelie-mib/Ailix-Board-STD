"""AI 엔진 연결부 — 합성 환자 A(00.06) 고정 응답과 상황 재현"""

import pytest

from app.config import settings
from app.services.clinician.engine import (
    EngineDisconnected,
    EngineFailed,
    FixtureEngine,
    get_engine,
)
from app.services.clinician.engine.fixture import PATIENT_A_FILES


async def test_patient_a_matches_00_06() -> None:
    result = await FixtureEngine().summarize([])
    assert len(result.files) == 6
    assert result.total_pages == 42
    assert len(result.summary_files) == 5
    assert sum(f.pages for f in result.summary_files) == 37
    excluded = [f for f in result.files if not f.in_summary]
    assert [f.identity.state for f in excluded] == ["unavailable"]
    hba1c = next(i for i in result.items if i.key == "hba1c")
    assert hba1c.not_found and hba1c.searched_docs == 5


async def test_every_found_item_has_a_source() -> None:
    result = await FixtureEngine().summarize([])
    for item in result.items:
        if not item.not_found:
            assert item.sources, item.key
            assert not item.needs_source_check


async def test_processing_and_partial_failure() -> None:
    processing = await FixtureEngine("processing").summarize([])
    assert [f.state for f in processing.files].count("processing") == 2
    partial = await FixtureEngine("partial_failure").summarize([])
    assert [f.state for f in partial.files].count("failed") == 1
    assert len(partial.summary_files) == 4
    assert all(
        any(s.file in {f.file for f in partial.summary_files} for s in i.sources)
        or i.not_found
        for i in partial.items
    )


async def test_failure_and_disconnect() -> None:
    with pytest.raises(EngineFailed):
        await FixtureEngine("failure").identify(["a.pdf"])
    with pytest.raises(EngineDisconnected):
        await FixtureEngine("disconnected").summarize([])


async def test_delay() -> None:
    engine = FixtureEngine("delay", delay_seconds=0.01)
    assert len(await engine.identify([PATIENT_A_FILES[0].file])) == 1


async def test_unknown_file_is_not_found() -> None:
    [result] = await FixtureEngine().identify(["unknown.pdf"])
    assert result.identity.state == "not_found"


async def test_engine_is_chosen_by_config() -> None:
    settings.clinician_engine = "fixture"
    settings.clinician_engine_scenario = "failure"
    engine = get_engine()
    assert engine.name == "fixture"
    with pytest.raises(EngineFailed):
        await engine.summarize([])
    settings.clinician_engine = "engine_vendor"
    engine_vendor = get_engine()
    assert engine_vendor.name == "engine_vendor"
    with pytest.raises(EngineFailed) as caught:
        await engine_vendor.summarize([])
    assert caught.value.code == "ENGINE_NOT_CONNECTED"


def test_unknown_scenario_is_rejected() -> None:
    with pytest.raises(ValueError):
        FixtureEngine("sometimes")
