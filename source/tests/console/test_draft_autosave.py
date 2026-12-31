"""ADM 00.03 ⑥ 설정 초안 자동 저장(K-16)

30초 간격, 경고 때 즉시 저장, 겹쳐 저장하지 않음.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

MODULE = (
    Path(__file__).resolve().parents[2]
    / "app"
    / "static"
    / "js"
    / "console"
    / "draft-autosave.js"
)

SCRIPT = """
const intervals = [];
globalThis.setInterval = (fn, ms) => {
    intervals.push({ fn, ms });
    return intervals.length;
};
globalThis.clearInterval = () => {};
const mod = await import(process.argv.at(-1));
const check = (cond, text) => { if (!cond) { console.error(text); process.exit(1); } };

// 등록 전에는 저장할 것이 없다
check((await mod.flushDraft()) === undefined, 'no editor yet');

let dirty = false;
let ready = true;
let saves = 0;
let release;
mod.autosave({
    dirty: () => dirty,
    ready: () => ready,
    save: () => {
        saves += 1;
        return new Promise((resolve) => { release = resolve; });
    },
});
check(intervals.length === 1 && intervals[0].ms === 30000, 'one 30s interval');

// 바뀐 값이 없으면 저장하지 않는다
await mod.flushDraft();
check(saves === 0, 'clean draft is not saved');

// 화면 오류가 있으면(ready false) 저장하지 않는다
dirty = true; ready = false;
await mod.flushDraft();
check(saves === 0, 'invalid draft is not saved');

// 30초 간격 저장과 경고 때 즉시 저장이 겹쳐도 한 번만 보낸다
ready = true;
intervals[0].fn();
const warning = mod.flushDraft();
check(saves === 1, 'interval and warning share one save');
release();
await warning;

// 저장이 실패해도 다음 간격에 다시 저장한다
const failing = async () => { saves += 1; throw new Error('409'); };
mod.autosave({ dirty: () => true, save: failing });
await mod.flushDraft();
await mod.flushDraft();
check(saves === 3, 'failed save is retried on the next flush');
console.log('ok');
"""


def test_draft_autosave_saves_dirty_drafts_once() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is needed to run browser modules")
    result = subprocess.run(
        [node, "--input-type=module", "-", MODULE.as_uri()],
        input=SCRIPT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"
