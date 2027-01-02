"""한 자료를 여러 주소로 받는다 — 앞이 죽으면 뒤로, 다 죽으면 새 주소를 찾아서 (ADR-0059).

네이버처럼 남의 화면 뒤에 있는 주소는 예고 없이 옮겨진다. 여기서 하는 일은 셋이다.

1. 적어 둔 주소를 차례로 부르고 **알맹이가 나오는 것**을 쓴다(200이어도 비었으면 죽은 것이다).
2. 전부 죽었으면 원천의 화면과 그 프로그램 글을 읽어 **지금 쓰는 주소를 찾는다.** 찾은 것도
   알맹이가 나올 때만 쓴다.
3. 통한 주소를 기억한다 — 죽은 주소를 매번 먼저 두드리면 그 시간을 방문자가 낸다.

기억은 프로세스 안에만 있다. 찾아낸 주소를 코드에 적는 일은 매일 도는 검사가 알린다.
"""
from __future__ import annotations

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable
from urllib.parse import quote, urljoin, urlsplit

import requests

from . import http_client

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
           "Referer": "https://finance.naver.com/"}
TIMEOUT_SEC = 15
# 찾아낸 주소는 남의 화면 글에서 주운 것이다 — 이 회사들 것이 아니면 부르지 않는다.
TRUSTED = ("naver.com", "pstatic.net", "wisereport.co.kr")
PREFER_SEC = 3600.0              # 통한 주소를 먼저 쓰는 시간. 지나면 첫 주소를 다시 본다
ALIVE_SEC = 24 * 3600.0          # 이 안에 된 적이 있으면 주소가 죽은 게 아니라 값이 없는 것이다
HUNT_COOLDOWN_SEC = 6 * 3600.0   # 못 찾았으면 한동안 다시 찾지 않는다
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


_lock = threading.Lock()
_hunting = threading.Lock()
_preferred: dict[str, tuple[str, float]] = {}
_found: dict[str, str] = {}
_alive_at: dict[str, float] = {}
_hunted_at: dict[str, float] = {}


def reset() -> None:
    """기억을 지운다(시험용)."""
    with _lock:
        for memory in (_preferred, _found, _alive_at, _hunted_at):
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
    value, error = _first_good(route, _order(route), fill)
    if value is None and route.hunt and not _alive(route):
        value, _ = _first_good(route, _search(route), fill, searched=True)
    if value is None and error is not None:
        raise error
    return value


def _first_good(route: Route, templates: list[str], fill: dict, searched: bool = False):
    error = None
    for template in templates:
        try:
            r = http_client.get(fill_in(template, fill), headers=HEADERS, timeout=TIMEOUT_SEC)
            r.raise_for_status()
            value = route.read(r)
        except (requests.RequestException, ValueError, LookupError, TypeError,
                AttributeError) as exc:      # 뒤의 넷은 응답의 모양이 바뀐 것이다
            error = exc
            continue
        if value is not None:
            _remember(route, template, searched)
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


def _alive(route: Route) -> bool:
    with _lock:
        return time.time() - _alive_at.get(route.name, 0.0) < ALIVE_SEC


def _remember(route: Route, template: str, searched: bool) -> None:
    now = time.time()
    with _lock:
        before = _preferred.get(route.name, (route.templates[0], 0.0))[0]
        _preferred[route.name] = (template, now + PREFER_SEC)
        _alive_at[route.name] = now
        if searched:
            _found[route.name] = template
    if template != before:
        how = "새 주소를 찾아" if searched else "다른 주소로"
        print(f"[주소] {route.name} - {how} 옮겼습니다: {template}", flush=True)


def _search(route: Route) -> list[str]:
    """원천의 화면과 프로그램 글을 읽어 부를 만한 새 주소를 모은다."""
    with _hunting:                     # 피어 열 곳이 한꺼번에 와도 한 번만 찾는다
        with _lock:
            if route.name in _found:   # 앞사람이 찾았다
                return [_found[route.name]]
            if time.time() - _hunted_at.get(route.name, 0.0) < HUNT_COOLDOWN_SEC:
                return []
            _hunted_at[route.name] = time.time()
        text = "\n".join(_page_text(page) for page in route.hunt.pages)
        fresh = [t for t in dict.fromkeys(route.hunt.find(text))
                 if t not in route.templates and _trusted(t)]
        return fresh[:MAX_CANDIDATES]


def _trusted(url: str) -> bool:
    parts = urlsplit(url)
    host = parts.hostname or ""
    return parts.scheme == "https" and any(host == d or host.endswith("." + d) for d in TRUSTED)


def _page_text(page: str) -> str:
    def body(url: str) -> tuple[str, str]:
        try:
            r = http_client.get(url, headers=HEADERS, timeout=TIMEOUT_SEC)
            r.raise_for_status()
            return r.url, r.text
        except requests.RequestException:
            return url, ""

    at, html = body(page)
    scripts = [u for u in dict.fromkeys(urljoin(at, s) for s in _SCRIPT.findall(html))
               if _trusted(u)][:MAX_SCRIPTS]
    with ThreadPoolExecutor(8) as pool:
        return "\n".join([html, *(text for _, text in pool.map(body, scripts))])
