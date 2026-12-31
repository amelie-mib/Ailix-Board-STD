"""ADM 04.02 ④ 원인 타일의 엔진 판정, ⑥ 실패 문서 행의 실패한 쪽 범위(화면 글자)"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MODULE = ROOT / "app" / "static" / "js" / "console" / "jobs.js"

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
globalThis.location = { search: '', pathname: '/console/jobs/JOB-1' };
const { causeNote, failedNote } = await import(url);
const failed = {
    errorCode: 'CONTENT_TOO_LONG', requestId: 'req-1', processingMs: 2500,
    engineVersion: '1.2', engineCode: 'context_length_exceeded', engineStep: 'parse',
    engineJobId: 'resp_1',
};
console.log(JSON.stringify({
    cause: causeNote(failed),
    old: causeNote({ ...failed, engineCode: null, engineJobId: null }),
    parts: failedNote({ errorCode: 'CORRUPT', failedPages: [{ from: 51, to: 100 }] }),
    whole: failedNote({ errorCode: 'CORRUPT', failedPages: [] }),
}));
"""


def test_cause_shows_engine_code_step_job_and_failed_pages() -> None:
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
    # 엔진 code 와 step 은 받은 그대로(소문자 snake_case 를 바꾸지 않음)
    assert out["cause"].endswith(
        "엔진 코드 context_length_exceeded, 단계 parse, 엔진 작업 resp_1"
    )
    assert "엔진 코드" not in out["old"]
    assert out["parts"] == "CORRUPT · 51 ~ 100쪽"
    assert out["whole"] == "CORRUPT"
