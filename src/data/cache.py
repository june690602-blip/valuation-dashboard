"""간단한 파일 캐시 + 같은 것을 동시에 두 번 만들지 않기 위한 도구.

- DataFrame은 parquet, 그 외(dict/list)는 json으로 저장
- ttl이 지나면 다시 받아오되, 원천 API가 실패하면 만료된 캐시라도 반환(stale-ok)
- streamlit 없이도 동작해야 하므로 st.cache_data에 의존하지 않는다
- `single_flight_memo` — 파일이 아니라 **메모리**에 기억하는 쪽. 같은 락 아이디어다.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import threading
import time
from collections import OrderedDict
from functools import wraps
from pathlib import Path

import pandas as pd

CACHE_DIR = Path(__file__).resolve().parents[2] / "data" / "cache"

# 키마다 락 하나 — **같은 것을 동시에 두 번 만들지 않는다**(single-flight).
#
# 왜 필요했나: 서버는 `ThreadingHTTPServer`라 요청마다 스레드가 뜨고, 기동 직후엔
# 예열 스레드(`server._warm_coefficients`)가 같은 함수를 부른다. 락이 없으면 캐시가
# 빈 상태에서 **예열 + 방문자 N명이 각자 전 종목 수집을 시작한다** — 한국 2,871종목을
# 12 워커로 긁는 일이 동시에 여러 벌 돈다. yfinance는 평상시에도 성공률 62%(레이트리밋)라
# 부하가 겹치면 실패·재시도가 쌓여 **혼자 돌 때 58초짜리가 몇십 분이 된다.**
#
# 락은 **키 단위**다. 전역 락 하나로 묶으면 KR 계수를 만드는 동안 무관한 AI 피어 캐시까지
# 멈춘다 — 고치려던 것보다 나쁜 병목을 만든다.
#
# ⚠ 한계: 프로세스 안에서만 유효하다. 인스턴스를 여러 개로 늘리면 인스턴스마다 한 벌씩
# 만든다(파일 락이 아니다). 지금 배포는 단일 인스턴스라 이걸로 충분하고, 늘릴 때는
# 계수를 저장소에 구워 넣는 쪽(이슈 #131의 1번)이 답이지 파일 락이 아니다.
_KEY_LOCKS: dict[str, threading.Lock] = {}
_KEY_LOCKS_GUARD = threading.Lock()


def _lock_for(key: str) -> threading.Lock:
    with _KEY_LOCKS_GUARD:
        lock = _KEY_LOCKS.get(key)
        if lock is None:
            lock = _KEY_LOCKS[key] = threading.Lock()
        return lock


# `single_flight_memo`의 TTL 시계. **벽시계가 아니라 단조 시계**다 — 서버 시각이 NTP 보정
# 등으로 뒤로 가도 항목이 '미래에 저장된 것'이 되어 영원히 안 낡는 일이 없다.
# 모듈 속성으로 두고 호출 때마다 찾아 쓰는 것은 테스트가 갈아 끼울 수 있게 하려는 것이다
# (`time.monotonic` 자체를 바꾸면 스레드 락의 대기 시간까지 흔들린다).
_clock = time.monotonic


def single_flight_memo(maxsize: int = 8, ttl_sec: float | None = None):
    """`lru_cache`처럼 기억하되, **같은 키를 동시에 두 번 계산하지 않는다**(ADR-0047).

    **`ttl_sec`가 있으면 저장한 지 그만큼 지난 항목은 miss로 본다.** 수명은 *저장한
    시각*부터 재고 **적중해도 늘지 않는다.** 이게 없어서 실제로 물었다(2026-11 감사):
    `_pipeline`에 만료가 없었고 적중마다 `move_to_end` 하므로, **자주 조회되는 종목일수록
    영원히 안 밀려났다** — 운영의 삼성전자가 두 달 넘게 9월 23일 주가(기동 예열 때 담긴
    값)로 나갔다. 서버의 30분 캐시는 제대로 만료됐는데, 다시 계산할 때 이 메모가 옛 `d`를
    꺼냈다. 만료된 항목은 발견한 자리에서 지워 메모리를 돌려준다.
    `None`(기본값)이면 예전처럼 크기로만 밀려난다 — **살아 있는 시장 데이터를 담는 메모라면
    반드시 TTL을 줄 것.**

    `lru_cache`는 호출 **중에** 락을 잡지 않는다. 그래서 같은 종목을 두 사람이 동시에
    조회하면 둘 다 miss를 보고 **둘 다** 파이프라인을 돌린다. 이 데코레이터는
    `file_cache`가 파일 쪽에서 하던 것(키 단위 락 + 락 안에서 재확인)을 메모리 쪽에
    그대로 편다.

    락이 **키 단위**인 것이 요점이다 — 전역 락 하나로 묶으면 삼성전자를 계산하는 동안
    무관한 종목까지 줄을 서서, 고치려던 것보다 나쁜 병목이 된다.

    **실패는 기억하지 않는다.** 한 번의 레이트리밋이 그 종목을 계속 죽이면 안 된다
    (`file_cache`가 빈 응답을 저장하지 않는 것과 같은 이유).

    **키는 시그니처로 정규화한다** — 여기서 `lru_cache`와 갈린다. lru_cache는 철자를
    구별해서, 기본값을 생략한 호출과 적어 준 호출이 **다른 항목**이 된다. 그 차이가
    실제로 물었다: `_pipeline`은 `analyze()`가 `exclude`·`extra`를 적어 7인자로,
    AI 헬퍼가 생략해 5인자로 부르고 있어서 도크스트링이 약속한 *"AI 버튼은 캐시
    적중으로 빠르다"* 가 **한 번도 맞은 적이 없었다.** 값이 같으면 같은 항목으로 본다.

    ⚠ **프로세스 안에서만 유효하다.** 인스턴스를 여러 개로 늘리면 인스턴스마다 한 벌씩
    만든다. 지금 배포는 단일 인스턴스(`render.yaml`)라 이걸로 충분하고, 늘릴 때 답은
    파일 락이 아니라 공유 캐시(Redis 등)다.
    """

    def deco(fn):
        # 시그니처는 데코레이트 시점에 한 번만 읽는다(호출마다 다시 읽으면 낭비다).
        sig = inspect.signature(fn)
        store: OrderedDict = OrderedDict()
        locks: dict = {}
        waiting: dict = {}
        guard = threading.Lock()

        def hit(key):
            """(맞았나, 값) — `guard`를 잡은 채 부른다. 만료된 항목은 지우고 miss."""
            if key in store:
                stored_at, value = store[key]
                if ttl_sec is not None and _clock() - stored_at >= ttl_sec:
                    del store[key]
                    return False, None
                store.move_to_end(key)   # 밀려나는 순서만 바꾼다 — 수명은 늘지 않는다
                return True, value
            return False, None

        @wraps(fn)
        def wrapper(*args, **kwargs):
            try:
                bound = sig.bind(*args, **kwargs)
                bound.apply_defaults()
                key = tuple(bound.arguments.items())
            except TypeError:
                # 시그니처에 안 맞는 호출 — 캐시가 판단할 일이 아니므로 원본이
                # 자기 TypeError를 내게 둔다.
                return fn(*args, **kwargs)
            with guard:
                ok, cached = hit(key)
                if ok:
                    return cached
                lock = locks.get(key)
                if lock is None:
                    lock = locks[key] = threading.Lock()
                waiting[key] = waiting.get(key, 0) + 1
            try:
                with lock:
                    # 기다리는 동안 앞선 호출자가 이미 채웠으면 그걸 쓴다 —
                    # 그것이 이 락이 노리는 전부다(두 번 만들지 않는 것).
                    with guard:
                        ok, cached = hit(key)
                    if ok:
                        return cached
                    result = fn(*args, **kwargs)   # 예외는 그대로 올린다(기억하지 않는다)
                    with guard:
                        store[key] = (_clock(), result)
                        store.move_to_end(key)
                        while len(store) > maxsize:
                            store.popitem(last=False)
                    return result
            finally:
                # 아무도 안 기다리면 락을 치운다 — 안 그러면 종목 수만큼 쌓인다.
                with guard:
                    waiting[key] -= 1
                    if waiting[key] <= 0:
                        waiting.pop(key, None)
                        locks.pop(key, None)

        def cache_clear():
            with guard:
                store.clear()

        wrapper.cache_clear = cache_clear
        wrapper.ttl_sec = ttl_sec   # 사용처가 수명을 갖는지 테스트가 확인한다
        return wrapper

    return deco


# 원천 하나가 이 시간을 넘으면 한 줄 남긴다 (ADR-0052).
#
# **왜 필요한가**: 느린 *실패*는 예외로 남지만 느린 *성공*은 아무 흔적도 안 남긴다.
# 2026-08-13에 첫 조회가 50초 걸린 일이 있었는데, 로그에도 화면에도 아무것도 없어
# 원인을 특정하지 못했다 — 자는 서버·예열 경합·코드 경로를 하나씩 재서 배제하는 데
# 몇 시간이 들었고 그러고도 추정으로 끝났다. 이 한 줄이 있었으면 5분이었다.
#
# 8초인 근거: 실측한 개별 원천은 0.2~4.9초다(Gemini 분류 3.7~4.9 · DART 3.3~3.8 ·
# 시세 1.5~2.7 · 네이버 0.3). 8초는 그 바깥이라 정상 조회에서는 조용하다.
#
# `file_cache`에 두는 이유: 원천 20개가 전부 이 데코레이터를 지난다. 한 곳이면 된다.
SLOW_SOURCE_SEC = 8.0


def _key(name: str, args, kwargs) -> str:
    raw = json.dumps([args, kwargs], default=str, ensure_ascii=False, sort_keys=True)
    return f"{name}_{hashlib.md5(raw.encode()).hexdigest()[:12]}"


def _is_fresh(path: Path, ttl_hours: float) -> bool:
    return path.exists() and (time.time() - path.stat().st_mtime) < ttl_hours * 3600


def age_hours(name: str, *args, **kwargs) -> float | None:
    """그 자료를 마지막으로 **새로 받은** 지 몇 시간인가. 받은 적이 없으면 None.

    원천이 죽으면 `file_cache`는 묵은 것을 대신 준다 — 값만 봐서는 살아 있는지 알 수 없다.
    """
    key = _key(name, args, kwargs)
    made = [p.stat().st_mtime for p in (CACHE_DIR / f"{key}.parquet", CACHE_DIR / f"{key}.json")
            if p.exists()]
    return (time.time() - max(made)) / 3600 if made else None


def file_cache(name: str, ttl_hours: float = 24.0, validate=None):
    """함수 결과를 파일로 캐시하는 데코레이터. 반환형은 DataFrame 또는 json 직렬화 가능 객체.

    validate: 결과가 '실질이 있는지' 검사하는 콜러블. 무료 API가 레이트리밋으로
    빈 값을 성공처럼 반환할 때가 있는데, 검사에 실패한 결과는 캐시에 저장하지 않고
    (오염 방지) 기존 캐시(만료 포함)가 검사를 통과하면 그것을 대신 반환한다.
    """

    def deco(fn):
        def fresh_hit(pq: Path, js: Path):
            """(맞았나, 값) — 살아 있고 검사를 통과하는 캐시."""
            for path in (pq, js):
                if _is_fresh(path, ttl_hours):
                    cached = _load(path)
                    if validate is None or validate(cached):
                        return True, cached
                    break  # 과거에 저장된 빈 캐시 → 무시하고 다시 받아온다
            return False, None

        @wraps(fn)
        def wrapper(*args, **kwargs):
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            key = _key(name, args, kwargs)
            pq, js = CACHE_DIR / f"{key}.parquet", CACHE_DIR / f"{key}.json"
            hit, cached = fresh_hit(pq, js)
            if hit:
                return cached
            # 여기부터가 '만들어야 하는' 경로다. 락을 잡고 **다시 확인한다** —
            # 기다리는 동안 앞선 호출자가 이미 채웠으면 그걸 쓰면 되고, 그것이
            # 이 락이 노리는 전부다(두 번 만들지 않는 것).
            with _lock_for(key):
                hit, cached = fresh_hit(pq, js)
                if hit:
                    return cached
                return _build(fn, args, kwargs, pq, js, validate, name)

        def cached_only(*args, **kwargs):
            """받아 둔 것이 살아 있으면 그것, 없으면 None — **원천을 부르지 않는다.**"""
            key = _key(name, args, kwargs)
            return fresh_hit(CACHE_DIR / f"{key}.parquet", CACHE_DIR / f"{key}.json")[1]

        wrapper.cached = cached_only
        return wrapper

    return deco


def _note_if_slow(name: str, started: float, how: str = "") -> None:
    """느린 원천을 **한 줄로** 남긴다. 정상 조회에서는 아무것도 안 찍는다.

    ⚠ 여기서 나는 예외가 조회를 죽이면 안 된다 — 진단 장치가 본 기능을 무너뜨리는 것은
    없는 것보다 나쁘다.
    """
    try:
        took = time.time() - started
        if took >= SLOW_SOURCE_SEC:
            print(f"  [느림] {name or '(이름 없음)'} {took:.1f}초{' ' + how if how else ''}",
                  flush=True)
    except Exception:  # noqa: BLE001
        pass


def _build(fn, args, kwargs, pq: Path, js: Path, validate, name: str = ""):
    """원천을 실제로 부르고 저장한다. **키 락을 잡은 채** 불린다."""
    started = time.time()
    try:
        result = fn(*args, **kwargs)
    except Exception:
        _note_if_slow(name, started, "실패")
        # 원천 실패 시 만료된 캐시라도 사용
        for path in (pq, js):
            if path.exists():
                return _load(path)
        raise
    _note_if_slow(name, started)
    if validate is not None and not validate(result):
        # 빈 결과 — 저장하지 않고, 검사를 통과하는 이전 캐시가 있으면 그걸 반환
        for path in (pq, js):
            if path.exists():
                old = _load(path)
                if validate(old):
                    return old
        return result
    _save(result, pq, js)
    return result


def _load(path: Path):
    if path.suffix == ".parquet":
        return pd.read_parquet(path)
    return json.loads(path.read_text(encoding="utf-8"))


def _save(result, pq: Path, js: Path):
    try:
        if isinstance(result, pd.DataFrame):
            result.to_parquet(pq)
        else:
            js.write_text(json.dumps(result, ensure_ascii=False, default=str), encoding="utf-8")
    except Exception:
        pass  # 캐시 저장 실패는 치명적이지 않음
