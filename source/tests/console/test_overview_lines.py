"""ADM 01.01 ② 준비 현황 배너 첫 줄: Figma 문구 그대로, 접수 건마다 한 곳에만 센다"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MODULE = ROOT / "app" / "static" / "js" / "console" / "overview.js"

SCRIPT = """
import { readFileSync } from 'node:fs';
const [catalog, url] = process.argv.slice(-2);
const text = readFileSync(catalog, 'utf8');
globalThis.document = {
    getElementById: (id) => (id === 'i18n' ? { textContent: text } : null),
    documentElement: { lang: 'ko' },
    querySelector: () => null,
    addEventListener: () => {},
    body: { dataset: {} },
};
globalThis.window = globalThis;
globalThis.location = { search: '', pathname: '/console' };
const { readinessLines } = await import(url);
const out = {
    all: readinessLines({
        total: 40, ready: 33, unreadable: 2, processing: 2, failed: 1, reintake: 2,
        unassigned: 0,
    }),
    none: readinessLines({
        total: 5, ready: 5, unreadable: 0, processing: 0, failed: 0, reintake: 0,
        unassigned: 0,
    }),
};
console.log(JSON.stringify(out));
"""


def test_first_line_counts_unreadable_cases_once() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is needed to run browser modules")
    catalog = str(ROOT / "app" / "i18n" / "ko.json")
    result = subprocess.run(
        [node, "--input-type=module", "-", catalog, MODULE.as_uri()],
        input=SCRIPT,
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    # Figma 01.01 조건별 노출 문구 첫 줄, 항목 순서 그대로
    assert out["all"][0] == (
        "오늘 진료 예정 문서 접수 40건 중 요약 준비 33건, "
        "요약할 내용을 읽지 못함 2건, 처리 중 2건, 처리 실패 1건, "
        "재접수 필요 2건이 있습니다."
    )
    # 0건 항목은 뺀다
    assert "읽지 못함" not in out["none"][0]
