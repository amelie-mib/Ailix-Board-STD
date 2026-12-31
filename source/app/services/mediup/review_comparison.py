"""07.03 비교는 AI 원값으로 짝짓고, 화면과 새 초안에는 의료진의 실제 값을 쓴다."""

import copy
import hashlib
from collections import defaultdict
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from ulid import ULID

from app.models.mediup import Case, ReviewDraft, ReviewState, SummaryRevision
from app.services import audit_log
from app.services.mediup import approvals, compose, scope, status
from app.services.mediup.actor import Actor
from app.services.mediup.intake import CaseError
from app.services.mediup.review import fold

Item = dict[str, Any]
Sections = list[Item]


def _compact(value: str | None) -> str:
    return "".join((value or "").casefold().split())


def _origin(item: Item) -> Item:
    return {
        "name": _compact((item.get("fields") or {}).get("name")),
        "date": item.get("date") or (item.get("fields") or {}).get("date"),
        "anchors": sorted(
            {
                (c["documentId"], c["page"])
                for c in item.get("citations", [])
                if c.get("documentId") and type(c.get("page")) is int
            }
        ),
        "text": _compact(item.get("text")),
        "displayText": item.get("text"),
    }


def _shared(a: Item, b: Item) -> bool:
    return bool({tuple(x) for x in a["anchors"]} & {tuple(x) for x in b["anchors"]})


def _pair_score(a: Item, b: Item, structured: bool) -> float:
    if structured:
        if not a["name"] or a["name"] != b["name"]:
            return 0
        if a["date"] == b["date"]:
            return 1
        return 0.85 if _shared(a, b) else 0
    if not _shared(a, b) or not a["text"] or not b["text"]:
        return 0
    return SequenceMatcher(None, a["text"], b["text"], autojunk=False).ratio()


def _best(scores: list[tuple[float, int]]) -> int | None:
    ranked = sorted(scores, reverse=True)
    if not ranked or ranked[0][0] < 0.8:
        return None
    if len(ranked) > 1 and ranked[0][0] - ranked[1][0] < 0.08:
        return None
    return ranked[0][1]


def _pairs(
    old: list[Item], new: list[Item], origins: dict[str, Item], structured: bool
) -> dict[int, int]:
    # 이름 또는 원문 위치가 같은 후보 중 양쪽에서 유일한 최선을 짝짓는다.
    index: dict[object, list[int]] = defaultdict(list)
    new_origins = [_origin(item) for item in new]

    def keys(origin: Item) -> list[Any]:
        return (
            [origin["name"]]
            if structured and origin["name"]
            else ([] if structured else [tuple(x) for x in origin["anchors"]])
        )

    for j, origin in enumerate(new_origins):
        for key in keys(origin):
            index[key].append(j)
    forward: dict[int, list[tuple[float, int]]] = defaultdict(list)
    backward: dict[int, list[tuple[float, int]]] = defaultdict(list)
    for i, item in enumerate(old):
        orig = origins.get(item["itemId"])
        if orig is None:
            continue
        for j in {j for key in keys(orig) for j in index.get(key, [])}:
            score = _pair_score(orig, new_origins[j], structured)
            if score >= 0.8:
                # 동일한 AI 항목번호는 같은 점수의 복수 후보를 구분하는 보조 근거다.
                if item["itemId"] == new[j]["itemId"]:
                    score += 0.1
                forward[i].append((score, j))
                backward[j].append((score, i))
    return {
        i: best
        for i, scores in forward.items()
        if (best := _best(scores)) is not None and _best(backward[best]) == i
    }


def _change(before: Item | None, after: Item | None) -> str | None:
    if not before or before.get("deleted"):
        return "add" if after else None
    if after is None:
        return "remove"
    if (before.get("fields") or {}).get("unit") != (after.get("fields") or {}).get(
        "unit"
    ):
        return "unit"
    if before.get("date") != after.get("date"):
        return "date"
    if any(before.get(k) != after.get(k) for k in ("text", "fields", "referenceRange")):
        return "edit"
    if any(before.get(k) != after.get(k) for k in ("citations", "support")):
        return "source"
    return None


@dataclass
class Difference:
    section: str
    before: Item | None
    after: Item | None
    kind: str

    @property
    def key(self) -> str:
        ids = [
            self.section,
            (self.before or {}).get("itemId", ""),
            (self.after or {}).get("itemId", ""),
        ]
        return hashlib.sha256("|".join(ids).encode()).hexdigest()[:32]

    def view(self) -> Item:
        def side(item: Item | None) -> Item | None:
            if item is None or item.get("deleted"):
                return None
            return {
                k: item.get(k)
                for k in ("text", "fields", "date", "citations", "support")
            }

        return {
            "id": self.key,
            "sectionId": self.section,
            "change": self.kind,
            "current": side(self.before),
            "new": side(self.after),
        }


@dataclass
class Comparison:
    current: Sections
    origins: dict[str, Item]
    rows: list[Difference]


async def _build(
    db: AsyncSession, draft: ReviewDraft, target: SummaryRevision
) -> Comparison:
    base = await approvals.base_of(db, draft)
    if base.revision.revision_no >= target.revision_no:
        raise CaseError("COMPARISON_CHANGED", "mediup.api.comparison_changed", 409)
    current = fold(base.sections, draft.ops)
    origin_draft = draft
    if not draft.comparison and base.approval:
        prior = await db.get(ReviewDraft, base.approval.review_draft_id)
        if prior:
            origin_draft = prior
    origins = (origin_draft.comparison or {}).get("origins")
    if origins is None:
        origins = {
            item["itemId"]: _origin(item)
            for s in base.revision.sections or []
            for item in s["items"]
        }
    current_sections = {s["sectionId"]: s for s in current}
    new_sections = {s["sectionId"]: s for s in target.sections or []}
    rows: list[Difference] = []
    for sid in dict.fromkeys([*current_sections, *new_sections]):
        old = [
            x
            for x in current_sections.get(sid, {}).get("items", [])
            if x.get("authorship") != "human"
        ]
        new = new_sections.get(sid, {}).get("items", [])
        pairs = _pairs(old, new, origins, sid in compose.VALUE_FIELDS)
        used = set(pairs.values())
        candidates: list[tuple[Item | None, Item | None]] = [
            (item, new[pairs[i]] if i in pairs else None) for i, item in enumerate(old)
        ]
        candidates.extend((None, item) for j, item in enumerate(new) if j not in used)
        for before, after in candidates:
            kind = _change(before, after)
            if kind:
                rows.append(Difference(sid, before, after, kind))
    return Comparison(current, origins, rows)


def _target(snapshot: status.Snapshot, number: int) -> SummaryRevision:
    latest = snapshot.latest_done
    if (
        latest is None
        or latest.revision_no != number
        or latest.manifest_hash != snapshot.manifest_hash()
        or snapshot.latest is None
        or snapshot.latest.id != latest.id
    ):
        raise CaseError("COMPARISON_CHANGED", "mediup.api.comparison_changed", 409)
    return latest


async def preview(
    db: AsyncSession, snapshot: status.Snapshot, draft: ReviewDraft, number: int
) -> Item:
    if draft.state != ReviewState.OPEN:
        raise CaseError("REVIEW_CLOSED", "mediup.api.review_closed", 409)
    target = _target(snapshot, number)
    result = await _build(db, draft, target)
    base = await approvals.base_of(db, draft)
    readable = {m.slot.public_id for m in snapshot.members if m.openable}
    before = _evidence(base.revision, readable)
    after = _evidence(target, readable)
    for row in result.rows:
        if row.before and not row.before.get("deleted"):
            _check_sources(row.before, before)
        if row.after:
            _check_sources(row.after, after)
    return {
        "draftNo": draft.draft_no,
        "draftVersion": draft.revision,
        "source": scope.scope(snapshot.case, base.revision),
        "target": scope.scope(snapshot.case, target),
        "rows": [r.view() for r in result.rows],
    }


def _evidence(
    revision: SummaryRevision, readable: set[str]
) -> dict[str, tuple[str, int]]:
    return {
        m["documentId"]: (m["readingId"], m["pages"])
        for m in revision.manifest or []
        if m.get("included") and m.get("readingId") and m["documentId"] in readable
    }


def _check_sources(item: Item, evidence: dict[str, tuple[str, int]]) -> None:
    for citation in item.get("citations") or []:
        found = evidence.get(citation.get("documentId") or "")
        page = citation.get("page")
        allowed = found is not None and str(citation.get("factId") or "").startswith(
            f"{found[0]}:"
        )
        if page is None:
            allowed = allowed and citation.get("kind") == "document"
        else:
            allowed = (
                allowed
                and type(page) is int
                and found is not None
                and 1 <= page <= found[1]
            )
        if not allowed:
            raise CaseError(
                "COMPARISON_SOURCE_CHANGED", "mediup.api.comparison_source_changed", 409
            )


def _merge(
    result: Comparison,
    selected: set[str],
    snapshot: status.Snapshot,
    target: SummaryRevision,
) -> tuple[Sections, dict[str, Item]]:
    sections = copy.deepcopy(result.current)
    by_section = {s["sectionId"]: s for s in sections}
    for section in target.sections or []:
        if section["sectionId"] not in by_section:
            empty = {**copy.deepcopy(section), "items": []}
            sections.append(empty)
            by_section[empty["sectionId"]] = empty
    origins = copy.deepcopy(result.origins)
    occupied = {item["itemId"] for s in sections for item in s["items"]}
    # 위치는 기존 초안의 순서를 보존하고 새 항목만 대상 절 끝에 붙인다.
    for row in result.rows:
        if row.key not in selected:
            continue
        if row.before and row.before.get("mismatchedSources"):
            raise CaseError(
                "SOURCE_MISMATCH", "mediup.api.comparison_resolve_source", 409
            )
        items = by_section[row.section]["items"]
        insert_at = len(items)
        if row.before is not None:
            old = next(i for i in items if i["itemId"] == row.before["itemId"])
            insert_at = items.index(old)
            items.pop(insert_at)
            if row.after is None:
                # 나중에 같은 원본과 다시 비교할 때 삭제 선택을 추적한다.
                old.update(deleted=True, checked=False)
                items.insert(insert_at, old)
                continue
        if row.after:
            item = copy.deepcopy(row.after)
            if row.before is not None:
                item["itemId"] = row.before["itemId"]
            elif item["itemId"] in occupied:
                # 다른 원문에 재사용한 번호를 분리하고 기존 줄의 번호를 보존한다.
                item["itemId"] = str(ULID())
            occupied.add(item["itemId"])
            item["checked"] = False
            if not item.get("citations"):
                item["support"] = "needs_check"
                item["comparisonEvidenceRequired"] = True
            items.insert(insert_at, item)
            origins[item["itemId"]] = _origin(row.after)
    evidence = _evidence(
        target, {m.slot.public_id for m in snapshot.included if m.openable}
    )
    ids: set[str] = set()
    for s in sections:
        for item in s["items"]:
            if item["itemId"] in ids:
                raise CaseError(
                    "COMPARISON_AMBIGUOUS", "mediup.api.comparison_ambiguous", 409
                )
            ids.add(item["itemId"])
            if item.get("deleted"):
                continue
            _check_sources(item, evidence)
            origin = origins.get(item["itemId"])
            if origin:
                item["comparisonOriginalAiText"] = origin["displayText"]
    return fold(sections, []), origins


async def apply(
    db: AsyncSession,
    snapshot: status.Snapshot,
    draft: ReviewDraft,
    number: int,
    version: int,
    selected: list[str],
    actor: Actor,
) -> tuple[ReviewDraft, bool]:
    case_id, draft_id = snapshot.case.id, draft.id
    await approvals._lock(db, case_id)
    db.expire_all()
    case = await db.get(Case, case_id)
    locked_draft = await db.get(ReviewDraft, draft_id)
    if case is None or locked_draft is None:
        raise CaseError("COMPARISON_CHANGED", "mediup.api.comparison_changed", 409)
    draft = locked_draft
    fresh = await status.snapshot(db, case)
    if fresh.identity != "confirmed":
        raise CaseError(
            "IDENTITY_NOT_CONFIRMED", "mediup.api.identity_not_confirmed", 403
        )
    chosen = set(selected)
    if not chosen or len(chosen) != len(selected):
        raise CaseError("COMPARISON_SELECTION", "mediup.api.comparison_selection", 422)
    target = _target(fresh, number)
    derived = await db.scalar(
        select(ReviewDraft).where(ReviewDraft.compared_from_id == draft.id)
    )
    if derived is not None:
        prev = derived.comparison or {}
        if (
            derived.state == ReviewState.OPEN
            and prev.get("targetNo") == number
            and prev.get("version") == version
            and prev.get("selected") == sorted(chosen)
            and derived.opened_by_ref == actor.ref
        ):
            return derived, False
        raise CaseError("COMPARISON_CHANGED", "mediup.api.comparison_changed", 409)
    if draft.state != ReviewState.OPEN or version != draft.revision:
        raise CaseError("REVIEW_CHANGED", "mediup.api.comparison_changed", 412)
    result = await _build(db, draft, target)
    if not chosen <= {row.key for row in result.rows}:
        raise CaseError("COMPARISON_SELECTION", "mediup.api.comparison_selection", 422)
    sections, origins = _merge(result, chosen, fresh, target)
    source = await approvals.base_of(db, draft)
    draft.state = ReviewState.ABANDONED
    await db.flush()
    options = {
        "targetId": target.id,
        "targetNo": number,
        "sourceNo": source.revision.revision_no,
        "version": version,
        "parent": draft.public_id,
        "selected": sorted(chosen),
        "sections": sections,
        "origins": origins,
    }
    new = ReviewDraft(
        public_id=str(ULID()),
        case_id=draft.case_id,
        draft_no=draft.draft_no + 1,
        base_kind=draft.base_kind,
        base_id=draft.base_id if source.approval else target.id,
        compared_from_id=draft.id,
        comparison=options,
        reopen_reason_code=draft.reopen_reason_code,
        reopen_note=draft.reopen_note,
        ops=[],
        revision=0,
        state=ReviewState.OPEN,
        opened_by_display=actor.display,
        opened_by_ref=actor.ref,
    )
    db.add(new)
    audit_log.record(
        db,
        audit_log.CREATE,
        new.public_id,
        actor=actor.display,
        entity=approvals.REVIEW_ENTITY,
        detail={
            "operation": "open",
            "event": "REVIEW_COMPARISON_APPLIED",
            "caseId": case.public_id,
            "parent": draft.public_id,
            "from": source.revision.revision_no,
            "to": number,
            "decisions": [
                {
                    "before": (r.before or {}).get("itemId"),
                    "after": (r.after or {}).get("itemId"),
                    "selected": r.key in chosen,
                }
                for r in result.rows
            ],
            "key": actor.key_fingerprint,
        },
    )
    await db.commit()
    return new, True
