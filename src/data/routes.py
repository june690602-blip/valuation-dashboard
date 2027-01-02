"""한 자료를 여러 주소로 받는다 — 앞이 죽으면 뒤로, 다 죽으면 새 주소를 찾아서 (ADR-0059).

네이버처럼 남의 화면 뒤에 있는 주소는 예고 없이 옮겨진다. 여기서 하는 일은 셋이다.

1. 적어 둔 주소를 차례로 부르고 **알맹이가 나오는 것**을 쓴다(200이어도 비었으면 죽은 것이다).
2. 전부 안 되면 대표 종목으로 주소가 죽었는지부터 가리고, 죽었으면 원천의 화면과 그 프로그램
   글을 읽어 **지금 쓰는 주소를 찾는다.** 찾은 것도 대표 종목의 알맹이가 나올 때만 쓴다.
   찾는 일은 배경에서 한다 — 방문자는 잠깐만 기다리고, 늦으면 다음 사람부터 새 주소를 쓴다.
3. 통한 주소를 기억한다 — 죽은 주소를 매번 먼저 두드리면 그 시간을 방문자가 낸다.

기억은 프로세스 안에만 있다. 찾아낸 주소를 코드에 적는 일은 매일 도는 검사가 알린다.
"""
from __future__ import annotations

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import quote, urljoin, urlsplit

import requests

from . import http_client

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
           "Referer": "https://finance.naver.com/"}
TIMEOUT_SEC = 8                  # 주소가 셋이면 세 번 기다린다 — 하나에 오래 매달리지 않는다
# 찾아낸 주소는 남의 화면 글에서 주운 것이다 — 이 회사들 것이 아니면 부르지 않는다.
TRUSTED = ("naver.com", "pstatic.net", "wisereport.co.kr")
PREFER_SEC = 3600.0              # 통한 주소를 먼저 쓰는 시간. 지나면 첫 주소를 다시 본다
VISITOR_WAIT_SEC = 10.0          # 새 주소를 찾는 동안 방문자가 기다려 주는 시간
ALIVE_SEC = 600.0                # 주소가 살아 있음을 확인했으면 이만큼은 다시 확인하지 않는다
HUNT_COOLDOWN_SEC = 3600.0       # 못 찾았으면 이만큼은 다시 찾지 않는다
MAX_SCRIPTS, MAX_CANDIDATES = 90, 12
_SCRIPT = re.compile(r'(?:https?:)?[^"\'\\ <>=]*?/[^"\'\\ <>=]+?\.js')


@dataclass(frozen=True)
class Hunt:
    """새 주소를 찾는 법 — 볼 화면들과, 그 글에서 주소 틀을 뽑는 함수."""
    pages: tuple[str, ...]
    find: Callable[[str], list[str]]


@dataclass(frozen=True)
class Route:
    name: str
    templates: tuple[str, ...]                       # `{code}` 같은 자리를 채워 부른다
    read: Callable[[requests.Response], object]      # 알맹이. 없으면 None
    hunt: Hunt | None = None
    sample: dict = field(default_factory=dict)       # 값이 확실히 있는 대표 종목의 자리값


class _Search:
    """배경에서 도는 찾기 한 번."""

    def __init__(self) -> None:
        self.started = time.time()
        self.done = threading.Event()
        self.again_at = 0.0
        self.template: str | None = None


_lock = threading.Lock()
_preferred: dict[str, tuple[str, float]] = {}
_found: dict[str, str] = {}
_searches: dict[str, _Search] = {}


def reset() -> None:
    """기억을 지운다(시험용)."""
    with _lock:
        for memory in (_preferred, _found, _searches):
            memory.clear()


def found() -> dict[str, str]:
    """스스로 찾아내 쓰고 있는 주소 — 코드에 옮겨 적어야 할 것들."""
    with _lock:
        return dict(_found)


def fill_in(template: str, fill: dict) -> str:
    for key, value in fill.items():
        template = template.replace("{" + key + "}", quote(str(value), safe="="))
    return template


def fetch(route: Route, **fill):
    """알맹이를 돌려준다. 모든 주소가 비었으면 None, 죽은 것이 있으면 그 예외."""
    tried = _order(route)
    value, error = _first_good(route, tried, fill)
    if value is None and route.hunt:
        new = _wait_for_new(route)
        if new and new not in tried:
            value, error = _first_good(route, [new], fill)
    if value is None and error is not None:
        raise error
    return value


def _first_good(route: Route, templates: list[str], fill: dict):
    error = None
    for template in templates:
        try:
            # 찾아낸 주소는 신뢰를 확인한 그 자리에서만 답을 받는다 — 딴 곳으로 넘기면 버린다
            r = http_client.get(fill_in(template, fill), headers=HEADERS, timeout=TIMEOUT_SEC,
                                allow_redirects=template in route.templates)
            r.raise_for_status()
            value = route.read(r)
        except (requests.RequestException, ValueError, LookupError, TypeError,
                AttributeError) as exc:      # 뒤의 넷은 응답의 모양이 바뀐 것이다
            error = exc
            continue
        if value is not None:
            _remember(route, template)
            return value, None
    return None, error


def _order(route: Route) -> list[str]:
    with _lock:
        known = [*route.templates, *filter(None, [_found.get(route.name)])]
        template, until = _preferred.get(route.name, ("", 0.0))
    if template in known and time.time() < until:
        known.remove(template)
        known.insert(0, template)
    return known


def _remember(route: Route, template: str) -> None:
    new = template not in route.templates
    with _lock:
        before = _preferred.get(route.name, (route.templates[0], 0.0))[0]
        _preferred[route.name] = (template, time.time() + PREFER_SEC)
        if new:
            _found[route.name] = template
    if template != before:
        how = "새 주소를 찾아" if new else "다른 주소로"
        print(f"[주소] {route.name} - {how} 옮겼습니다: {template}", flush=True)


def _wait_for_new(route: Route) -> str | None:
    """찾기를 (안 돌고 있으면) 시작하고 잠깐 기다린다. 피어 열 곳이 함께 와도 찾기는 하나다."""
    with _lock:
        search = _searches.get(route.name)
        if search is None or (search.done.is_set() and time.time() >= search.again_at):
            search = _searches[route.name] = _Search()
            threading.Thread(target=_run, args=(route, search), daemon=True).start()
    search.done.wait(max(0.0, search.started + VISITOR_WAIT_SEC - time.time()))
    return search.template


def _run(route: Route, search: _Search) -> None:
    rest = HUNT_COOLDOWN_SEC
    try:
        if _first_good(route, _order(route), route.sample)[0] is not None:
            rest = ALIVE_SEC                # 주소는 멀쩡하다. 그 종목에만 값이 없는 것이다
        else:
            search.template = find_new(route)
    except Exception as exc:  # noqa: BLE001 — 배경 스레드다. 여기서 삼키지 않으면 흔적도 없다
        print(f"[주소] {route.name} - 새 주소를 찾다 멈춤: {type(exc).__name__}", flush=True)
    finally:
        search.again_at = time.time() + rest
        search.done.set()


def find_new(route: Route) -> str | None:
    """원천의 화면과 프로그램 글에서 새 주소를 찾아 대표 종목으로 확인한다. 없으면 None."""
    text = "\n".join(_page_text(page) for page in route.hunt.pages)
    fresh = [t for t in dict.fromkeys(route.hunt.find(text))
             if t not in route.templates and _trusted(t)]
    for template in fresh[:MAX_CANDIDATES]:
        if _first_good(route, [template], route.sample)[0] is not None:
            return template
    return None


def _trusted(url: str) -> bool:
    parts = urlsplit(url)
    host = parts.hostname or ""
    return parts.scheme == "https" and any(host == d or host.endswith("." + d) for d in TRUSTED)


def _page_text(page: str) -> str:
    def body(url: str, follow: bool = False) -> tuple[str, str]:
        try:
            r = http_client.get(url, headers=HEADERS, timeout=TIMEOUT_SEC, allow_redirects=follow)
            r.raise_for_status()
            return r.url, r.text
        except requests.RequestException:
            return url, ""

    at, html = body(page, follow=True)      # 우리가 적은 화면이다. 옮겨졌으면 따라가야 한다
    scripts = [u for u in dict.fromkeys(urljoin(at, s) for s in _SCRIPT.findall(html))
               if _trusted(u)][:MAX_SCRIPTS]
    with ThreadPoolExecutor(8) as pool:
        return "\n".join([html, *(text for _, text in pool.map(body, scripts))])
