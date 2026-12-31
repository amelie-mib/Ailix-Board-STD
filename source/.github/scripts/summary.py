"""junit 결과를 실행 요약 표 한 줄로 적는다: 시험 수 | 통과 | 실패 | 건너뜀(이유)"""

import os
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path


def main() -> None:
    label, path = sys.argv[1], Path(sys.argv[2])
    if not path.exists():
        line = f"{label} | 결과 파일 없음 | | | "
        total = 0
    else:
        cases = list(ET.parse(path).getroot().iter("testcase"))
        total = len(cases)
        bad = [
            c
            for c in cases
            if c.find("failure") is not None or c.find("error") is not None
        ]
        skips = Counter(
            s.get("message", "") for c in cases if (s := c.find("skipped")) is not None
        )
        why = ", ".join(f"{n}건 {m}" for m, n in skips.items())
        skipped = sum(skips.values())
        passed = total - len(bad) - skipped
        line = f"{label} | {total} | {passed} | {len(bad)} | {skipped} {why}"
        for case in bad:
            print(f"실패: {case.get('classname')}::{case.get('name')}")
    text = (
        "| 묶음 | 시험 수 | 통과 | 실패 | 건너뜀(이유) |\n|---|---|---|---|---|\n"
        f"| {line} |\n"
    )
    print(line)
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with open(target, "a", encoding="utf-8") as out:
            out.write(text)


if __name__ == "__main__":
    main()
