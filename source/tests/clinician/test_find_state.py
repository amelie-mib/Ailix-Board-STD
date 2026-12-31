"""03.02a '환자 정보 찾기' 열의 서버 값(명세 ⑨, 12-22 PO).

문서접수와 의료진이 같은 값을 본다.
"""

from typing import Any, cast

import pytest

from app.services.mediup import facts, status
from app.services.mediup.delegated_intake import find_state


def _segment(name: str | None, birth: str | None) -> facts.Segment:
    return facts.Segment(1, 1, None, None, None, name, birth)


def _member(
    state: str,
    identity: facts.Identity | None = None,
    segments: list[facts.Segment] | None = None,
) -> status.Member:
    slot = cast(Any, object())
    return status.Member(
        slot=slot, reading=None, segments=segments or [], identity=identity, state=state
    )


@pytest.mark.parametrize("state", ["received", "processing"])
def test_still_finding_gives_no_value(state: str) -> None:
    assert find_state(_member(state)) is None
    assert find_state(None) is None


def test_failed_reading_is_not_found_processing_failed() -> None:
    assert find_state(_member("failed")) == "check"


def test_name_and_birth_read_is_found_even_when_another_file_differs() -> None:
    both = [_segment("윤바다", "1990-01-01")]
    assert find_state(_member("included", facts.Identity.MATCH, both)) == "found"
    # 다른 환자 판정은 03.03 · 03.04 몫이다. 찾기 열은 읽었는지만 본다
    assert find_state(_member("excluded", facts.Identity.MISMATCH, both)) == "found"


@pytest.mark.parametrize(
    "segments",
    [[], [_segment("윤바다", None)], [_segment(None, "1990-01-01")]],
)
def test_missing_name_or_birth_is_not_found(segments: list[facts.Segment]) -> None:
    for identity in (facts.Identity.UNVERIFIABLE, facts.Identity.MISMATCH):
        assert find_state(_member("excluded", identity, segments)) == "not_found"


def test_check_needed_is_never_given() -> None:
    values = {
        find_state(_member(state, identity, segs))
        for state in ("included", "excluded", "failed")
        for identity in facts.Identity
        for segs in ([], [_segment("a", "1990-01-01")], [_segment("a", None)])
    }
    assert values <= {"found", "not_found", "check"}
    assert find_state(_member("included", facts.Identity.MISMATCH, [])) == "not_found"
