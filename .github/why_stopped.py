"""자동 수리의 클로드가 왜 멈췄는지 한 줄로 낸다 — `stopped=...` (sources.yml이 읽는다)."""
from __future__ import annotations

import json
import re
import sys

LOGIN = ("클로드 로그인이 풀려 있습니다. PC에서 `claude setup-token`을 실행해 나온 값을 저장소 비밀 "
         "`CLAUDE_CODE_OAUTH_TOKEN`에 다시 넣어 주세요.")
LIMIT = "클로드 구독 사용량을 다 써서 멈췄습니다. 내일 아침 검사 때 다시 해 봅니다."
TURNS = "정해 둔 횟수 안에 끝내지 못했습니다. 사람이 봐야 합니다."
OTHER = "클로드가 도중에 멈췄습니다. 까닭은 실행 기록에 있습니다."

RULES = [
    (LOGIN, r"\b401\b|authenticat|oauth|invalid (api key|bearer)|/login|token.*(expired|revoked)|expired.*token"),
    (LIMIT, r"\b429\b|limit|out of .*usage|credit balance"),
]


def last_result(text: str) -> dict:
    try:
        rows = json.loads(text)
    except ValueError:
        return {}
    rows = rows if isinstance(rows, list) else [rows]
    return next((r for r in reversed(rows) if isinstance(r, dict) and r.get("type") == "result"), {})


def explain(result: dict) -> str:
    if result.get("subtype") == "error_max_turns":
        return TURNS
    said = str(result.get("result") or result.get("errors") or "")
    return next((why for why, pattern in RULES if re.search(pattern, said, re.I)), OTHER)


def main() -> int:
    try:
        with open(sys.argv[1], encoding="utf-8") as f:
            result = last_result(f.read())
    except OSError:
        result = {}
    said = re.sub(r"\S*(sk-ant-|gh[pos]_)\S*", "***", str(result.get("result") or result.get("errors") or "없음"))
    print("클로드가 남긴 말:", " ".join(said.split())[:300], file=sys.stderr)
    print(f"stopped={explain(result)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
