"""무료 서버가 잠들지 않게 6분마다 자기 공개 주소를 두드린다 (ADR-0058).

Render 무료 웹서비스는 **들어오는 요청이 15분 없으면 꺼진다.** 다음 방문자가 켜지는 데
약 1분을 내고, 디스크가 휘발성이라 예열해 둔 캐시도 함께 사라진다.

**시간 예산**: 무료 인스턴스는 작업공간마다 월 750시간이고 한 대를 31일 내내 켜 두면
744시간이다. **같은 작업공간에 무료 웹서비스를 하나 더 만들면 한도를 넘고, 넘으면 그 달
말까지 전부 정지된다.** 그때는 `render.yaml`의 `KEEP_AWAKE`를 끌 것.

⚠ 이미 꺼진 서버는 스스로 못 깨운다 — 그때는 방문자가 깨운다. 이것은 꺼지지 않게 하는
장치이지 깨우는 장치가 아니다.
"""
from __future__ import annotations

import os
import threading
import time
from typing import Callable

# 한도가 15분이다. 한 번 실패해도(응답을 30초 기다리고) 다음 것이 13분에 닿는다.
INTERVAL_SEC = 360
PING_TIMEOUT_SEC = 30


def target_url(env=None) -> str | None:
    """두드릴 주소. 켜 달라고 하지 않았거나 공개 주소를 모르면 **None**(로컬이 그렇다)."""
    env = os.environ if env is None else env
    base = (env.get("RENDER_EXTERNAL_URL") or "").rstrip("/")   # Render가 넣어 준다
    return f"{base}/" if env.get("KEEP_AWAKE") == "1" and base else None


def _ping(url: str) -> None:
    import requests
    requests.head(url, timeout=PING_TIMEOUT_SEC).raise_for_status()           # 본문 없이 — 전송량을 안 쓴다


def _log(line: str) -> None:
    print(line, flush=True)     # 쌓아 두면 실패가 로그에 안 보인다


def run(url: str, ping: Callable = _ping, sleep: Callable = time.sleep,
        log: Callable = _log) -> None:
    while True:
        sleep(INTERVAL_SEC)
        try:
            ping(url)
        except Exception as e:  # noqa: BLE001 — 한 번의 실패가 이 장치를 끝내면 안 된다
            log(f"  [깨움] 실패(다음에 다시): {type(e).__name__}: {e}")


def start(env=None) -> threading.Thread | None:
    url = target_url(env)
    if url is None:
        return None
    print(f"  [깨움] {INTERVAL_SEC // 60}분마다 {url}", flush=True)
    thread = threading.Thread(target=run, args=(url,), daemon=True, name="keep-awake")
    thread.start()
    return thread
