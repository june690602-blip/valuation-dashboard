"""투자지표 웹서버 — 정적 Meridian 페이지 + 실데이터 분석 API (표준 라이브러리만 사용).

실행:  python server.py           (기본 포트 5178)
        PORT=8000 python server.py

- 정적: web/ 폴더를 그대로 서빙 ('/' → stock.html)
- API : GET /api/analyze?market=KR&query=035420[&peer_count=9&news=0]
        → src.web.serialize.analyze() 결과 JSON (인프로세스 캐시 30분)
        GET /api/analyze_etf?market=US&query=SPY
        → src.web.serialize.analyze_etf() 결과 JSON (인프로세스 캐시 30분, 미국 ETF만)
        POST /api/feedback  {message, email?, page?}
        → 사용자 의견 접수(로그인 불필요). src.web.feedback 참조

Flask 등 추가 의존성 없음 — Streamlit 앱이 쓰는 패키지(pandas·yfinance…)만 있으면 된다.
"""
from __future__ import annotations

import json
import math
import os
import re
import sys
import threading
import time
import traceback
from collections import OrderedDict
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
sys.path.insert(0, str(ROOT))

# Windows 콘솔(cp949)이 못 그리는 문자(—·이모지 등)가 로그 print에서 예외를 던지면
# 요청 핸들러가 응답도 못 보내고 죽는다 → 인코딩 불가 문자는 '?'로 대체해 로그는 계속 흐르게.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(errors="replace")
        except Exception:
            pass

_CACHE: OrderedDict = OrderedDict()
_AI_CACHE: OrderedDict = OrderedDict()
_LOCK = threading.Lock()
_TTL = 1800     # 30분
_AI_TTL = 21600  # 6시간 (AI 결과는 헤드라인·펀더멘털이 크게 안 바뀌므로 길게 캐시)

# 항목 수 상한 — **TTL만으로는 아무것도 줄지 않는다.** 예전에는 평범한 dict였고 넣기만
# 했다. TTL은 '다시 쓸지'를 정할 뿐이라, 다시 찾지 않는 키는 프로세스가 죽을 때까지
# 남는다. 키는 검색어 원문·피어 수(5~15)·뉴스 여부·피어 편집으로 갈라지므로 **화면
# 조작만으로도** 늘어난다. 실측으로 분석 결과 하나가 1.9~3.0MB이고(같은 종목에 피어
# 수만 바꿔 13개를 만들자 +39MB), 파이썬은 한 번 올라간 메모리를 OS에 돌려주지 않는다.
# 512MB 인스턴스에서 그 고점은 그대로 남아 SIGKILL의 재료가 된다.
# 32인 근거: 최악이 32 × 3.0MB ≈ 95MB다. 30분 TTL 안에 서로 다른 종목을 32개 넘게
# 보는 경우는 드물고, 넘더라도 잃는 것은 속도뿐이다.
_CACHE_MAX = 32
_AI_CACHE_MAX = 32


# ── 요청 크기 상한 ───────────────────────────────────────────────────
# 피어 편집(add·exclude)은 GET 한 번에 실려 오고, `add` 하나가 곧 원천(야후) 호출 하나다.
# 이 IP의 야후 예산은 약 800회에서 끊긴 기록이 있다(ADR-0055) — 상한이 없으면 요청 하나로
# 그 예산을 태울 수 있고, 항목 조합마다 캐시 키도 갈라진다.
# 프런트(stock.js)는 X 버튼 한 번에 하나씩 빼고 입력칸에서 하나씩 더하며 자체 상한이 없다.
# 피어 표는 최대 15행(peer_count 5~15)이라 '빼기'는 표를 거의 다 비워도 20을 넘기 어렵고,
# '더하기'는 손으로 하나씩 치는 것이라 10이면 넉넉하다.
_PEER_ADD_MAX = 10
_PEER_EXCLUDE_MAX = 20
# 항목 하나는 코드·심볼 또는 한국 상장목록 이름이다(제외 키가 KR은 이름). 긴 이름도 들어가게 40자.
_PEER_ITEM_MAX_LEN = 40
# 포트폴리오 자산 하나가 시세 호출 하나다. 바스켓은 사람이 하나씩 담는 것이라 50이면 넉넉하다.
_PORTFOLIO_MAX_ASSETS = 50
# 원천 장애(503) 때 브라우저·프록시에 알려 줄 재시도 간격(초).
_RETRY_AFTER_SEC = 60

# 로그에 값이 남으면 안 되는 쿼리 파라미터. 관리 토큰은 이제 헤더로만 받지만, 옛 북마크·옛
# 페이지 캐시가 쿼리로 보낼 수 있다 — 로그에서 한 번 더 가린다.
_SECRET_PARAM_RE = re.compile(r"(?i)([?&](?:token|admin_token|api_key|key|password|secret)=)[^&\s\"']*")


def _redact_secrets(text: str) -> str:
    """로그 문자열에서 민감 파라미터 값을 `***`로 가린다(`?token=abc` → `?token=***`)."""
    return _SECRET_PARAM_RE.sub(r"\1***", text)


def _edit_list_error(csv: str, max_items: int, verb: str) -> str | None:
    """피어 편집 목록이 상한을 넘으면 사용자에게 보일 이유, 아니면 None.

    세는 기준은 서버가 실제로 쓰는 기준(`serialize._edit_tuple` — 빈칸·중복 제거)과 같다.
    """
    items = {p.strip() for p in str(csv or "").split(",") if p.strip()}
    if len(items) > max_items:
        return f"피어는 한 번에 {max_items}개까지 {verb} 수 있습니다(지금 {len(items)}개)."
    if any(len(p) > _PEER_ITEM_MAX_LEN for p in items):
        return f"피어 이름·코드는 {_PEER_ITEM_MAX_LEN}자까지입니다."
    return None


def _cacheable(data) -> bool:
    """오류 응답은 캐시하지 않는다 — 일시적 실패가 TTL(30분~6시간) 동안 눌러앉지 않게."""
    return not (isinstance(data, dict) and data.get("error"))


def _peek(store: OrderedDict, key, now: float):
    """살아 있으면 값, 아니면 None. 맞은 키는 뒤로 보내 LRU 순서를 지킨다."""
    with _LOCK:
        hit = store.get(key)
        if hit is None or now - hit[0] >= hit[2]:
            return None
        store.move_to_end(key)
        return hit[1]


def _remember(store: OrderedDict, key, data, now: float, ttl: int, cap: int):
    """값을 넣고 **만료분을 치운 뒤 상한을 지킨다.**

    만료 청소가 실질적인 몫이다 — 30분 TTL이면 어느 30분 창에 만들어진 것만 남는다.
    상한은 그 창 안에 몰려 들어올 때를 막는 뒷문이다(오래 안 쓴 것부터 버린다).
    """
    with _LOCK:
        store[key] = (now, data, ttl)
        store.move_to_end(key)
        for k in [k for k, (t, _d, tt) in store.items() if now - t >= tt]:
            del store[k]
        while len(store) > cap:
            store.popitem(last=False)

# ── 관리 페이지 무차별 대입 방어 ──────────────────────────────────────
# 관리 토큰은 시도 제한이 없으면 길이만이 유일한 방어선이다. 실패를 IP별로 세어 잠그면
# 자동 대입이 사실상 불가능해진다(초당 수천 번 → 분당 몇 번). 서버는 단일 프로세스라
# 메모리 dict로 충분하고, 재시작하면 초기화된다.
_ADMIN_FAILS: dict = {}          # {ip: (연속 실패 횟수, 마지막 실패 시각)}
_ADMIN_LOCK = threading.Lock()
_ADMIN_MAX_FAILS = 5             # 이 횟수까지는 허용(오타 여유)
_ADMIN_LOCK_SEC = 60             # 넘으면 잠그는 시간(초)
_ADMIN_PRUNE_MAX = 512           # 기록이 이보다 많아지면 만료분을 청소


def _first_forwarded_ip(header: str | None) -> str | None:
    """X-Forwarded-For에서 최초 클라이언트 IP만 뽑는다(Render 등 프록시 뒤 배포용)."""
    if not header:
        return None
    first = header.split(",")[0].strip()
    return first or None


def _admin_reset_all() -> None:
    """실패 기록 전체 삭제(테스트·재시작용)."""
    with _ADMIN_LOCK:
        _ADMIN_FAILS.clear()


def _admin_lock_left(ip: str, now: float | None = None) -> int:
    """이 IP가 잠겨 있으면 남은 초, 아니면 0."""
    now = time.time() if now is None else now
    with _ADMIN_LOCK:
        fails, last = _ADMIN_FAILS.get(ip, (0, 0.0))
    if fails < _ADMIN_MAX_FAILS:
        return 0
    left = _ADMIN_LOCK_SEC - (now - last)
    return math.ceil(left) if left > 0 else 0


def _admin_note_fail(ip: str, now: float | None = None) -> None:
    """실패 1회 기록. 잠금이 이미 풀린 뒤의 실패는 1부터 다시 센다."""
    now = time.time() if now is None else now
    with _ADMIN_LOCK:
        fails, last = _ADMIN_FAILS.get(ip, (0, 0.0))
        if fails >= _ADMIN_MAX_FAILS and now - last > _ADMIN_LOCK_SEC:
            fails = 0
        _ADMIN_FAILS[ip] = (fails + 1, now)
        # 만료된 기록 청소 — 실패 IP가 계속 쌓여 메모리를 먹지 않게.
        if len(_ADMIN_FAILS) > _ADMIN_PRUNE_MAX:
            for k in [k for k, (_f, t) in _ADMIN_FAILS.items()
                      if now - t > _ADMIN_LOCK_SEC and k != ip]:
                del _ADMIN_FAILS[k]


def _admin_clear(ip: str) -> None:
    """인증 성공 — 이 IP의 실패 기록을 지운다."""
    with _ADMIN_LOCK:
        _ADMIN_FAILS.pop(ip, None)


def cached_analyze(market: str, query: str, peer_count: int, include_news: bool,
                   exclude: str = "", extra: str = "") -> dict:
    key = (market, query, peer_count, include_news, exclude, extra)
    now = time.time()
    hit = _peek(_CACHE, key, now)
    if hit is not None:
        return hit
    from src.web.serialize import analyze  # 지연 임포트(서버 기동을 빠르게)
    data = analyze(market, query, peer_count=peer_count, include_news=include_news,
                   exclude=exclude, extra=extra)
    _remember(_CACHE, key, data, now, _TTL, _CACHE_MAX)
    return data


def cached_analyze_etf(market: str, query: str) -> dict:
    key = ("etf", market, query)
    now = time.time()
    hit = _peek(_CACHE, key, now)
    if hit is not None:
        return hit
    from src.web.serialize import analyze_etf  # 지연 임포트(서버 기동을 빠르게)
    data = analyze_etf(market, query)
    if _cacheable(data):   # analyze_etf는 '못 찾음'을 사전으로 돌려준다 — 그건 담지 않는다
        _remember(_CACHE, key, data, now, _TTL, _CACHE_MAX)
    return data


def cached_generic(key: str, fn, ttl: int = _TTL) -> dict:
    """범용 캐시 — 채권 곡선·히스토리 등 파라미터 적은 결과에 사용."""
    now = time.time()
    hit = _peek(_CACHE, ("g", key), now)
    if hit is not None:
        return hit
    data = fn()
    if _cacheable(data):   # 포트폴리오의 '시세를 못 가져옴' 같은 일시적 실패는 담지 않는다
        _remember(_CACHE, ("g", key), data, now, ttl, _CACHE_MAX)
    return data


def cached_ai(kind: str, market: str, query: str, peer_count: int) -> dict:
    """Gemini AI 결과 캐시. kind: 'news'(뉴스 분석) | 'opinion'(종합 투자평가)."""
    key = (kind, market, query, peer_count)
    now = time.time()
    hit = _peek(_AI_CACHE, key, now)
    if hit is not None:
        return hit
    from src.web.serialize import ai_news, ai_opinion  # 지연 임포트
    fn = ai_news if kind == "news" else ai_opinion
    data = fn(market, query, peer_count=peer_count)
    if _cacheable(data):
        _remember(_AI_CACHE, key, data, now, _AI_TTL, _AI_CACHE_MAX)
    return data


_ERR_MSG = "서버 처리 중 오류가 발생했습니다. 잠시 후 다시 시도해 주세요. (원인은 서버 콘솔 로그에 기록됩니다)"


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(WEB), **kwargs)

    def end_headers(self):  # noqa: N802
        # 정적 파일은 항상 재검증(no-cache) — 코드 수정·배포 직후 브라우저가
        # 옛 CSS/JS를 계속 보여주는 문제 방지. API는 _send_json이 no-store를 보냄.
        if not self.path.startswith("/api/"):
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def _send_json(self, obj, code: int = 200, headers: dict | None = None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _send_failure(self, e: Exception):
        """예상 밖 예외의 응답. 원천 장애면 503 + 문구 그대로, 아니면 500 고정 문구.

        원천 장애(`SourceUnavailable`)는 사용자가 고칠 수 있는 입력 오류(400)도, 우리 코드의
        버그(500)도 아니다 — 다시 시도하면 될 수 있다. 그 구분을 상태코드로 넘긴다.
        """
        from src.data.models import SourceUnavailable
        if isinstance(e, SourceUnavailable):
            print(f"[api] 원천 장애(503): {e}")
            return self._send_json({"error": str(e)}, 503,
                                   {"Retry-After": str(_RETRY_AFTER_SEC)})
        traceback.print_exc()
        return self._send_json({"error": _ERR_MSG}, 500)

    def do_GET(self):  # noqa: N802
        u = urlparse(self.path)
        if u.path == "/api/health":      # 매일 도는 자료 검사가 읽는다(scripts/check_sources.py)
            from src.web import health
            return self._send_json(health.snapshot())
        if u.path == "/api/analyze":
            q = parse_qs(u.query)
            market = (q.get("market", ["KR"])[0] or "KR").upper()
            query = (q.get("query", [""])[0] or "").strip()
            try:
                peer_count = max(5, min(15, int(q.get("peer_count", ["9"])[0])))
            except ValueError:
                peer_count = 9
            include_news = q.get("news", ["1"])[0] != "0"
            exclude = (q.get("exclude", [""])[0] or "").strip()
            extra = (q.get("add", [""])[0] or "").strip()
            if not query:
                return self._send_json({"error": "종목(query)을 입력하세요."}, 400)
            # 원천 호출 수·캐시 키 갈래를 묶는다 — 넘으면 조용히 자르지 않고 이유를 말한다.
            too_many = (_edit_list_error(extra, _PEER_ADD_MAX, "더할")
                        or _edit_list_error(exclude, _PEER_EXCLUDE_MAX, "뺄"))
            if too_many:
                return self._send_json({"error": too_many}, 400)
            try:
                t0 = time.time()
                data = cached_analyze(market, query, peer_count, include_news, exclude, extra)
                print(f"[api] {market} {query} → {data['meta']['name']} ({time.time() - t0:.1f}s)")
                return self._send_json(data)
            except ValueError as e:  # 종목 미탐색 등 사용자 입력 오류 — 안내 문구를 그대로 전달(서버 오류 아님)
                from src.data.models import IsETFError
                print(f"[api] {market} {query} → 입력 오류: {e}")
                payload = {"error": str(e)}
                if isinstance(e, IsETFError):
                    payload["kind"] = "etf"   # 프런트가 이걸 보고 ETF 분석으로 자동 재요청
                return self._send_json(payload, 400)
            except Exception as e:  # noqa: BLE001
                return self._send_failure(e)
        if u.path == "/api/analyze_etf":
            q = parse_qs(u.query)
            market = (q.get("market", ["US"])[0] or "US").upper()
            query = (q.get("query", [""])[0] or "").strip()
            if not query:
                return self._send_json({"error": "ETF 티커를 입력하세요."}, 400)
            try:
                t0 = time.time()
                data = cached_analyze_etf(market, query)
                if isinstance(data, dict) and data.get("error"):
                    return self._send_json(data, 400)
                print(f"[api-etf] {market} {query} → {data.get('name')} ({time.time() - t0:.1f}s)")
                return self._send_json(data)
            except ValueError as e:  # 티커 미탐색 등 사용자 입력 오류 — 안내 문구를 그대로 전달
                print(f"[api-etf] {market} {query} → 입력 오류: {e}")
                return self._send_json({"error": str(e)}, 400)
            except Exception as e:  # noqa: BLE001
                return self._send_failure(e)
        if u.path in ("/api/news_ai", "/api/opinion"):
            q = parse_qs(u.query)
            market = (q.get("market", ["KR"])[0] or "KR").upper()
            query = (q.get("query", [""])[0] or "").strip()
            try:
                peer_count = max(5, min(15, int(q.get("peer_count", ["9"])[0])))
            except ValueError:
                peer_count = 9
            if not query:
                return self._send_json({"error": "종목(query)을 입력하세요."}, 400)
            from src.data.gemini import is_available
            if not is_available():
                return self._send_json(
                    {"error": "Gemini API 키가 설정되지 않았습니다. .streamlit/secrets.toml에 "
                              "GEMINI_API_KEY를 넣으세요."}, 400)
            kind = "news" if u.path == "/api/news_ai" else "opinion"
            try:
                t0 = time.time()
                data = cached_ai(kind, market, query, peer_count)
                print(f"[ai:{kind}] {market} {query} ({time.time() - t0:.1f}s)")
                return self._send_json(data)
            except ValueError as e:  # 잘못된 market·종목 미탐색 — 입력 오류다(분석 API와 같은 분류)
                return self._send_json({"error": str(e)}, 400)
            except Exception as e:  # noqa: BLE001
                return self._send_failure(e)
        if u.path == "/api/progress":
            # 분석 진행 폴링(피어 수집 n/m) — 진행 중이 아니면 빈 객체
            q = parse_qs(u.query)
            market = (q.get("market", ["KR"])[0] or "KR").upper()
            query = (q.get("query", [""])[0] or "").strip()
            try:
                from src.web.serialize import get_progress
                return self._send_json(get_progress(market, query) or {})
            except Exception:  # noqa: BLE001
                return self._send_json({})
        if u.path == "/api/risk-profile":
            try:
                from src.analysis.risk_profile import risk_profile_config
                return self._send_json(risk_profile_config())
            except Exception:  # noqa: BLE001
                traceback.print_exc()
                return self._send_json({"error": _ERR_MSG}, 500)
        if u.path == "/api/market":
            try:
                from src.web.serialize import market_params
                return self._send_json(cached_generic("market", market_params, ttl=3600))
            except Exception:  # noqa: BLE001
                traceback.print_exc()
                return self._send_json({"error": _ERR_MSG}, 500)
        if u.path == "/api/bond":
            try:
                from src.web.serialize import bond_data
                return self._send_json(cached_generic("bond", bond_data))
            except Exception:  # noqa: BLE001
                traceback.print_exc()
                return self._send_json({"error": _ERR_MSG}, 500)
        if u.path == "/api/bond_history":
            q = parse_qs(u.query)
            market = (q.get("market", ["KR"])[0] or "KR").upper()
            try:
                tenor = int(q.get("tenor", ["10"])[0])
            except ValueError:
                tenor = 10
            try:
                from src.web.serialize import bond_history
                return self._send_json(
                    cached_generic(f"bh:{market}:{tenor}", lambda: bond_history(market, tenor)))
            except Exception:  # noqa: BLE001
                traceback.print_exc()
                return self._send_json({"error": _ERR_MSG}, 500)
        if u.path == "/api/analytics-config":
            # 추적 스니펫용 공개 ID(GA 측정 ID·Clarity 프로젝트 ID) — 원래 페이지에 공개되는 값
            try:
                from src.data.analytics import tracking_config
                return self._send_json(cached_generic("anacfg", tracking_config, ttl=600))
            except Exception:  # noqa: BLE001
                return self._send_json({"ga": None, "clarity": None})
        if u.path == "/api/admin/stats":
            # 관리 페이지 통계 — ADMIN_TOKEN 필수(미설정이면 잠금). 키·토큰은 서버 밖으로 안 나간다.
            # 토큰은 **헤더로만** 받는다. 쿼리(`?token=`)는 요청줄째 서버 로그·프록시 로그·
            # 브라우저 히스토리·리퍼러에 평문으로 남는다 — 받는 한 그 길이 열려 있다.
            import hmac
            q = parse_qs(u.query)
            in_query = "token" in q
            supplied = (self.headers.get("X-Admin-Token", "") or "").strip()
            expected = (os.environ.get("ADMIN_TOKEN", "") or "").strip()
            if not expected:
                try:
                    from src.data.analytics import _secret
                    expected = (_secret("ADMIN_TOKEN") or "").strip()
                except Exception:  # noqa: BLE001
                    expected = ""
            if not expected:
                return self._send_json({"error": "ADMIN_TOKEN이 설정되지 않아 관리 페이지가 잠겨 있습니다. "
                                                 "서버 환경변수(또는 secrets.toml)에 ADMIN_TOKEN을 넣어 주세요."}, 403)
            # 무차별 대입 방어 — 프록시(Render) 뒤에서는 X-Forwarded-For가 실제 방문자 IP다.
            ip = (_first_forwarded_ip(self.headers.get("X-Forwarded-For"))
                  or self.client_address[0])
            left = _admin_lock_left(ip)
            if left:
                return self._send_json(
                    {"error": f"로그인 시도가 너무 많습니다. {left}초 후 다시 시도해 주세요."}, 429)
            if in_query:
                # 값은 비교하지 않고 거부한다. 다만 **실패로는 센다** — 쿼리도 추측 대입에 쓰일 수
                # 있고, 안 세면 잠금을 돌아가는 길이 된다(옛 북마크라면 몇 번 안에 안내를 본다).
                _admin_note_fail(ip)
                return self._send_json(
                    {"error": "토큰을 주소(?token=)로 보내면 받지 않습니다. "
                              "X-Admin-Token 헤더로 보내세요(관리 페이지를 새로고침하면 됩니다)."}, 401)
            if not supplied or not hmac.compare_digest(supplied, expected):
                _admin_note_fail(ip)
                return self._send_json({"error": "관리 토큰이 올바르지 않습니다."}, 401)
            _admin_clear(ip)
            try:
                from src.data.analytics import admin_stats
                # 인프로세스 5분 캐시 — 새로고침 연타가 외부 API(특히 Clarity 10회/일)를 때리지 않게
                return self._send_json(cached_generic("adminstats", admin_stats, ttl=300))
            except Exception:  # noqa: BLE001
                traceback.print_exc()
                return self._send_json({"error": _ERR_MSG}, 500)
        if u.path == "/api/suggest":
            # 종목 자동완성 — 타이핑마다 호출되므로 (market,q)로 짧게 캐시. 실패해도 빈 목록.
            q = parse_qs(u.query)
            market = (q.get("market", ["KR"])[0] or "KR").upper()
            term = (q.get("q", [""])[0] or "").strip()
            if not term:
                return self._send_json({"items": []})
            try:
                from src.web.serialize import suggest
                items = cached_generic(f"sug:{market}:{term.lower()}",
                                       lambda: suggest(market, term), ttl=300)
                return self._send_json({"items": items})
            except Exception:  # noqa: BLE001
                return self._send_json({"items": []})
        if u.path in ("/", "/index.html"):
            self.path = "/home.html"   # 진입점 = 홈(랜딩). 주식 페이지는 nav·예시카드로 이동.
        # 디자인 시안(preview-*.html)은 화면이 아니라 작업 흔적이다 — 링크는 없지만
        # web/ 폴더를 통째로 서빙하므로 주소를 치면 그대로 열린다. 홈 리디자인 시안 6장이
        # 옛 면책 문구를 단 채 열리던 게 R3 발견 11이었다(#70). 지금은 .gitignore가
        # 저장소에서 막고 있어 배포본에는 없지만, **로컬에 남아 있으면 여전히 열린다.**
        # 규칙을 파일 유무가 아니라 서버에 둔다 — 새 시안을 만들어도 자동으로 막힌다.
        if Path(u.path).name.startswith("preview-"):
            self.send_error(404, "Not Found")
            return None
        return super().do_GET()

    def do_POST(self):  # noqa: N802
        u = urlparse(self.path)
        if u.path == "/api/risk-profile":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length).decode("utf-8") if length else "{}"
                req = json.loads(body or "{}")
                if not isinstance(req, dict):
                    return self._send_json({"error": "JSON 객체가 필요합니다."}, 400)
                answers = req.get("answers")
                if not isinstance(answers, list):
                    return self._send_json({"error": "answers 배열이 필요합니다."}, 400)
                from src.analysis.risk_profile import grade, profile_to_dict
                return self._send_json(profile_to_dict(grade(answers)))
            except (ValueError, TypeError) as e:
                return self._send_json({"error": str(e)}, 400)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
                return self._send_json({"error": _ERR_MSG}, 500)
        if u.path == "/api/feedback":
            # 사용자 의견 접수 — 로그인 없이 누구나. 본문이 커도 서버가 흔들리지 않게 상한을 둔다.
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = 0
            if length > 16384:
                return self._send_json({"error": "내용이 너무 깁니다."}, 413)
            try:
                body = self.rfile.read(length).decode("utf-8", "replace") if length else "{}"
                req = json.loads(body or "{}")
            except Exception:  # noqa: BLE001
                return self._send_json({"error": "잘못된 요청 형식입니다."}, 400)
            from src.web.feedback import RateLimited, submit
            try:
                return self._send_json(submit(req, self.address_string()))
            except RateLimited as e:
                return self._send_json({"error": str(e)}, 429)
            except ValueError as e:
                return self._send_json({"error": str(e)}, 400)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
                return self._send_json({"error": _ERR_MSG}, 500)
        if u.path == "/api/portfolio":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length).decode("utf-8") if length else "{}"
                req = json.loads(body or "{}")
            except Exception as e:  # noqa: BLE001
                return self._send_json({"error": f"요청 파싱 실패: {e}"}, 400)
            assets = req.get("assets") if isinstance(req, dict) else None
            if isinstance(assets, list) and len(assets) > _PORTFOLIO_MAX_ASSETS:
                # 자산 하나가 시세 호출 하나다 — 조용히 자르면 사용자가 모르는 채 결과가 바뀐다.
                return self._send_json(
                    {"error": f"포트폴리오는 한 번에 {_PORTFOLIO_MAX_ASSETS}개 자산까지 분석할 수 있습니다"
                              f"(지금 {len(assets)}개)."}, 400)
            try:
                from src.web.serialize import portfolio_analyze
                t0 = time.time()
                data = cached_generic("pf:" + str(abs(hash(body))), lambda: portfolio_analyze(req))
                print(f"[pf] {len(req.get('assets', []))} assets ({time.time() - t0:.1f}s)")
                return self._send_json(data)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
                return self._send_json({"error": _ERR_MSG}, 500)
        return self._send_json({"error": "not found"}, 404)

    def log_message(self, fmt, *args):  # 정적 요청 로그는 조용히
        if "/api/" not in (self.path or ""):
            return
        # 요청줄에 쿼리가 통째로 실린다 — 민감 파라미터 값은 가리고 찍는다.
        print("[web]", self.address_string(), _redact_secrets(fmt % args))


def _warm_coefficients() -> None:
    """업종 회귀 계수를 미리 만들어 둔다. **`_warm_cache`의 워커 스레드에서 불린다.**

    왜: 실측한 첫 분석 131초 중 **112.6초**가 이 계수 산출이었다(피어 수집은 0.1초).
    계수는 유니버스 전 종목의 배수 스냅숏이라 무겁지만 캐시가 24시간이고 시장 구조라
    느리게 변한다 — 즉 **하루 한 번 누군가는 반드시 112초를 낸다**. 그 한 명이 방문자가
    아니라 서버가 되게 한다. 캐시가 살아 있으면 즉시 끝나므로 재시작 비용도 없다.

    실패해도 조용히 넘어간다(계수가 없으면 판정은 피어 중앙값으로 물러난다 —
    `coefficients_or_none`의 계약).
    """
    from src.data.universe_multiples import coefficients_or_none
    from src.web.prewarm import mem_note
    for market in ("KR", "US"):
        t0 = time.time()
        try:
            got = coefficients_or_none(market)
        except Exception as e:  # noqa: BLE001 — 예열 실패가 서버를 막으면 안 된다
            print(f"  [예열] {market} 회귀 계수 실패(무시): {e}", flush=True)
            continue
        took = time.time() - t0
        state = "캐시" if took < 1 else f"{took:.0f}초 걸려 새로 만듦"
        print(f"  [예열] {market} 회귀 계수 {'준비됨' if got else '없음(피어 중앙값 폴백)'} — {state}"
              f"{mem_note()}", flush=True)


def _warm_cache() -> None:
    """기동 직후 백그라운드에서 캐시를 채운다 — 계수 → 쇼케이스 종목·금리 (ADR-0048).

    **Render의 파일시스템은 디스크를 붙이지 않으면 휘발성이다** — 공식 문서가
    *"배포·재시작할 때마다 로컬 파일 변경이 사라진다"*고 적는다. 즉 `data/cache/`는
    배포할 때마다 통째로 빈다. 실측한 완전 콜드는 **12.33초**이고, 예열이 없으면
    그 12초는 언제나 **첫 방문자(채용담당자)** 가 낸다.

    계수를 **먼저** 채운다. ①⑤의 적정 배수가 거기 걸려 있어(판정 가중의 77%) 종목
    예열이 그것을 기다리는 편이 낫고, 순서를 뒤집으면 종목 예열이 각자 계수를 만들려
    든다 — `file_cache`의 키 락이 막아 주긴 하지만 기다리는 자리가 늘 뿐이다.

    데몬 스레드라 서버 종료를 막지 않는다. 예열 중에도 서버는 정상 응답한다(같은 종목을
    방문자가 먼저 누르면 `file_cache`의 키 락에서 만나 결과를 나눠 쓴다 — 두 벌 받지
    않는다).

    ⚠ **디스크를 붙이는 쪽은 택하지 않았다.** Render 디스크는 인스턴스를 하나로 묶고
    **무중단 배포를 없앤다**(새 인스턴스를 띄우기 전에 기존 것을 멈춘다). 예열은 공짜이고
    그 둘을 잃지 않는다. 근거는 ADR-0048에 있다.
    """
    def run():
        started = time.time()
        try:
            _warm_coefficients()
            from src.web.prewarm import warm_all
            warm_all(log=lambda line: print(f"  [예열]{line}", flush=True))
        except Exception as e:  # noqa: BLE001 — 예열이 서버를 데려가면 안 된다
            # 개별 실패는 아래 계층이 이미 삼킨다. 여기까지 온 것은 예상 밖이므로
            # **한 줄로 남기고 넘어간다** — 조용히 죽으면 예열이 도는 줄로 오해한다.
            print(f"  [예열] 중단됨(무시): {type(e).__name__}: {e}", flush=True)
        from src.web.prewarm import mem_note as _m
        print(f"  [예열] 완료 — 총 {time.time() - started:.0f}초{_m()}", flush=True)

    threading.Thread(target=run, daemon=True, name="warm-cache").start()


def main():
    port = int(os.environ.get("PORT", "5178"))
    # 기본은 로컬 전용(127.0.0.1) — 로컬 분석 도구가 같은 네트워크에 노출되지 않게.
    # 프리뷰·컨테이너·배포처럼 외부 접속이 필요하면 HOST=0.0.0.0 으로 명시해 연다.
    host = os.environ.get("HOST", "127.0.0.1")
    httpd = ThreadingHTTPServer((host, port), Handler)
    print(f"투자지표 웹서버 실행 → http://localhost:{port}/  (바인딩 {host}:{port})")
    if host == "127.0.0.1":
        print("  외부(다른 기기)에서 접속하려면: HOST=0.0.0.0 로 실행")
    print(f"  API 예: http://localhost:{port}/api/analyze?market=KR&query=035420")
    print("  (Ctrl+C 로 종료)")
    _warm_cache()
    from src.web import keep_awake
    keep_awake.start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n종료.")


if __name__ == "__main__":
    main()
