"""ADM 04.04 단계 이름은 04.01 과 같다(12-21 PO 정정 5)"""

import json
import re
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
NAMES = {
    "RECEIVED": "접수 완료",
    "MATCHING": "환자 정보 찾기",
    "SUMMARY": "요약 만들기",
}


def test_queue_uses_the_job_stage_names() -> None:
    scripts = APP / "static" / "js" / "console"
    jobs = (scripts / "jobs.js").read_text(encoding="utf-8")
    texts = json.loads((APP / "i18n" / "ko.json").read_text(encoding="utf-8"))
    keys = dict(re.findall(r"^    ([A-Z]+): '(console\.jobs\.stage_\w+)',", jobs, re.M))
    assert {stage: texts[keys[stage]] for stage in NAMES} == NAMES
    # 04.04 는 이름을 따로 두지 않고 04.01 의 stageText 로 그린다
    queue = (scripts / "queue.js").read_text(encoding="utf-8")
    assert "import { stageText } from './jobs.js';" in queue
    assert "stageText(row.stage)" in queue
    old = ("엔진 응답", "문서 분석", "접수 확인")
    names = [v for k, v in texts.items() if re.match(r"console\.(jobs|queue)\.", k)]
    assert not [v for v in names if v in old]
