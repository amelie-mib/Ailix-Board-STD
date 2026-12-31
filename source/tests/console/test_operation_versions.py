"""ADM 07.04 ⑦ 업데이트 전후 엔진 · 모델(AI Pack) 버전 비교(화면 글자)"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MODULE = ROOT / "app" / "static" / "js" / "console" / "system.js"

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
globalThis.location = { search: '', pathname: '/console/system/operations/OPS-1' };
const { healthRows, versionRows } = await import(url);
console.log(JSON.stringify({
    changed: versionRows({ versions: {
        before: { engine: '1.3.0', model: 'AIPACK-1' },
        after: { engine: '1.4.0', model: 'AIPACK-1' },
    } }),
    missing: versionRows({ versions: { before: { engine: null } } }),
    health: healthRows([
        { key: 'VERSIONS', result: 'PASSED' }, { key: 'SCHEMA', result: 'FAILED' },
        { key: 'AUTH', result: 'PASSED' }, { key: 'SYNTHETIC', result: 'PENDING' },
        { key: 'PRESERVE', result: 'PASSED' }, { key: 'BACKUP', result: 'PASSED' },
    ]).map((row) => [row.key, row.result]),
}));
"""


def test_versions_compare_before_and_after_the_update() -> None:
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
    assert [
        (r["label"], r["before"], r["after"], r["changed"]) for r in out["changed"]
    ] == [
        ("엔진", "1.3.0", "1.4.0", True),
        ("모델(AI Pack)", "AIPACK-1", "AIPACK-1", False),
    ]
    # 받지 못한 값은 '확인 불가'로 두고 모델 행은 값이 있을 때만 보인다
    assert [r["key"] for r in out["missing"]] == ["engine"]
    assert out["missing"][0]["after"] == out["missing"][0]["before"]
    assert out["missing"][0]["changed"] is False
    # 07.09 [재개 확인] 묶음: 하나라도 실패면 실패, 하나라도 남았으면 검증 전
    assert out["health"] == [
        ["VERSIONS", "FAILED"],
        ["FEATURES", "PENDING"],
        ["PRESERVE", "PASSED"],
        ["BACKUP", "PASSED"],
    ]
