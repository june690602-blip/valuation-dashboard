"""서버 경계 방어 — 2026-11 감사에서 나온 셋을 지킨다.

㉠ 관리 토큰은 **헤더로만** 받는다. 쿼리(`?token=`)로 받으면 요청줄째 서버 로그·프록시
   로그·리퍼러에 평문으로 남는다(`log_message`가 `/api/` 요청줄을 그대로 찍었다).
㉡ 분석 API의 `add`·`exclude`에 상한을 둔다 — GET 한 번에 코드 수천 개를 넣으면 그만큼
   야후 호출이 생기고(이 IP의 예산은 약 800회에서 끊긴다) 캐시 키도 끝없이 갈라진다.
㉢ 원천 장애(`SourceUnavailable`)는 사용자 입력 오류(400)가 아니라 503이고, 오류 응답은
   서버 캐시에 눌러앉지 않는다.

서버를 띄우지 않는다 — 소켓 없이 `Handler`를 만들어 `do_GET`/`do_POST`를 직접 부른다.
"""
from __future__ import annotations

import contextlib
import email.message
import io
import json
import os
import unittest
from unittest import mock

import server

_TOKEN = "test-admin-token-0123456789"


def _call(method: str, path: str, headers: dict | None = None, body: bytes = b""):
    """소켓 없이 핸들러를 한 번 돌리고 (상태코드, 헤더 dict, JSON 본문, 로그 문자열)을 돌려준다."""
    h = server.Handler.__new__(server.Handler)
    h.path = path
    h.command = method
    h.request_version = "HTTP/1.1"
    h.requestline = f"{method} {path} HTTP/1.1"
    msg = email.message.Message()
    for k, v in (headers or {}).items():
        msg[k] = v
    if body:
        msg["Content-Length"] = str(len(body))
    h.headers = msg
    h.client_address = ("127.0.0.1", 50000)
    h.rfile = io.BytesIO(body)
    h.wfile = io.BytesIO()
    h.directory = str(server.WEB)
    h.close_connection = True
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        getattr(h, f"do_{method}")()
    raw = h.wfile.getvalue()
    head, _, payload = raw.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    code = int(lines[0].split()[1])
    hdrs = {}
    for line in lines[1:]:
        k, _, v = line.partition(":")
        hdrs[k.strip().lower()] = v.strip()
    data = json.loads(payload.decode("utf-8")) if payload else None
    return code, hdrs, data, out.getvalue()


class AdminTokenTransportTests(unittest.TestCase):
    def setUp(self):
        server._admin_reset_all()
        server._CACHE.clear()
        self._env = mock.patch.dict(os.environ, {"ADMIN_TOKEN": _TOKEN})
        self._env.start()
        self._stats = mock.patch.object(server, "cached_generic",
                                        lambda *a, **k: {"ok": True})
        self._stats.start()

    def tearDown(self):
        self._stats.stop()
        self._env.stop()
        server._admin_reset_all()

    def test_header_token_passes(self):
        code, _h, data, _log = _call("GET", "/api/admin/stats", {"X-Admin-Token": _TOKEN})
        self.assertEqual(code, 200)
        self.assertEqual(data, {"ok": True})

    def test_wrong_header_token_is_401(self):
        code, _h, _d, _log = _call("GET", "/api/admin/stats", {"X-Admin-Token": "nope"})
        self.assertEqual(code, 401)

    def test_query_token_is_rejected_even_if_correct(self):
        """맞는 토큰이라도 쿼리로 오면 받지 않는다 — 받는 한 로그에 남는 길이 열려 있다."""
        code, _h, data, _log = _call("GET", f"/api/admin/stats?token={_TOKEN}")
        self.assertEqual(code, 401)
        self.assertIn("X-Admin-Token", data["error"])

    def test_query_token_counts_as_a_failed_attempt(self):
        """쿼리 대입도 추측에 쓰일 수 있으니 실패로 센다 — 안 세면 잠금을 돌아가는 길이 된다."""
        for _ in range(server._ADMIN_MAX_FAILS):
            _call("GET", "/api/admin/stats?token=guess")
        code, _h, _d, _log = _call("GET", "/api/admin/stats", {"X-Admin-Token": _TOKEN})
        self.assertEqual(code, 429)

    def test_token_never_reaches_the_log(self):
        """옛 북마크·옛 페이지 캐시가 쿼리로 보내도 로그에는 값이 안 남는다."""
        _c, _h, _d, log = _call("GET", f"/api/admin/stats?token={_TOKEN}")
        self.assertIn("/api/admin/stats", log)      # 요청 자체는 남는다
        self.assertNotIn(_TOKEN, log)
        self.assertIn("token=***", log)

    def test_redact_masks_sensitive_params_only(self):
        line = '"GET /api/x?market=KR&token=abc&query=005930&api_key=zzz HTTP/1.1" 401 -'
        got = server._redact_secrets(line)
        self.assertNotIn("abc", got)
        self.assertNotIn("zzz", got)
        self.assertIn("token=***", got)
        self.assertIn("market=KR", got)
        self.assertIn("query=005930", got)


class PeerEditLimitTests(unittest.TestCase):
    def setUp(self):
        server._CACHE.clear()

    def _fake_analyze(self, calls):
        def fake(market, query, **kw):
            calls.append(kw)
            return {"meta": {"name": "가짜"}}
        return fake

    def test_too_many_adds_is_400_with_reason(self):
        calls = []
        many = ",".join(f"{i:06d}" for i in range(server._PEER_ADD_MAX + 1))
        with mock.patch("src.web.serialize.analyze", self._fake_analyze(calls)):
            code, _h, data, _log = _call("GET", f"/api/analyze?market=KR&query=005930&add={many}")
        self.assertEqual(code, 400)
        self.assertIn(f"{server._PEER_ADD_MAX}개", data["error"])
        self.assertEqual(calls, [])                 # 원천을 한 번도 부르지 않는다

    def test_too_many_excludes_is_400(self):
        calls = []
        many = ",".join(f"A{i}" for i in range(server._PEER_EXCLUDE_MAX + 1))
        with mock.patch("src.web.serialize.analyze", self._fake_analyze(calls)):
            code, _h, data, _log = _call("GET", f"/api/analyze?market=US&query=AAPL&exclude={many}")
        self.assertEqual(code, 400)
        self.assertIn(f"{server._PEER_EXCLUDE_MAX}개", data["error"])
        self.assertEqual(calls, [])

    def test_too_long_item_is_400(self):
        calls = []
        long_item = "X" * (server._PEER_ITEM_MAX_LEN + 1)
        with mock.patch("src.web.serialize.analyze", self._fake_analyze(calls)):
            code, _h, data, _log = _call("GET", f"/api/analyze?market=US&query=AAPL&add={long_item}")
        self.assertEqual(code, 400)
        self.assertIn(f"{server._PEER_ITEM_MAX_LEN}자", data["error"])

    def test_normal_edit_passes(self):
        calls = []
        adds = ",".join(f"{i:06d}" for i in range(server._PEER_ADD_MAX))
        with mock.patch("src.web.serialize.analyze", self._fake_analyze(calls)):
            code, _h, _d, _log = _call(
                "GET", f"/api/analyze?market=KR&query=005930&add={adds}&exclude=삼성전자,SK하이닉스")
        self.assertEqual(code, 200)
        self.assertEqual(len(calls), 1)

    def test_duplicates_and_blanks_do_not_count(self):
        """서버는 어차피 중복·빈칸을 걸러 쓴다(`_edit_tuple`) — 세는 기준도 같아야 한다."""
        calls = []
        adds = ",".join(["000660"] * (server._PEER_ADD_MAX + 5)) + ",,,"
        with mock.patch("src.web.serialize.analyze", self._fake_analyze(calls)):
            code, _h, _d, _log = _call("GET", f"/api/analyze?market=KR&query=005930&add={adds}")
        self.assertEqual(code, 200)

    def test_portfolio_asset_count_is_capped(self):
        assets = [{"key": f"K{i}", "yahoo": f"K{i}"} for i in range(server._PORTFOLIO_MAX_ASSETS + 1)]
        body = json.dumps({"assets": assets}).encode("utf-8")
        with mock.patch("src.web.serialize.portfolio_analyze",
                        side_effect=AssertionError("원천을 부르면 안 된다")):
            code, _h, data, _log = _call("POST", "/api/portfolio", body=body)
        self.assertEqual(code, 400)
        self.assertIn(f"{server._PORTFOLIO_MAX_ASSETS}개", data["error"])


class SourceUnavailableTests(unittest.TestCase):
    def setUp(self):
        server._CACHE.clear()
        server._AI_CACHE.clear()

    tearDown = setUp

    def test_analyze_source_down_is_503_with_message_and_retry_after(self):
        from src.data.models import SourceUnavailable
        calls = []

        def down(market, query, **kw):
            calls.append(1)
            raise SourceUnavailable("야후가 지금 답하지 않습니다. 잠시 후 다시 시도해 주세요.")

        with mock.patch("src.web.serialize.analyze", down):
            code, hdrs, data, _log = _call("GET", "/api/analyze?market=US&query=AAPL")
            self.assertEqual(code, 503)
            self.assertEqual(data["error"], "야후가 지금 답하지 않습니다. 잠시 후 다시 시도해 주세요.")
            self.assertEqual(hdrs.get("retry-after"), str(server._RETRY_AFTER_SEC))
            self.assertEqual(len(server._CACHE), 0)
            _call("GET", "/api/analyze?market=US&query=AAPL")
        self.assertEqual(len(calls), 2)             # 캐시가 아니라 다시 원천에 간다

    def test_etf_source_down_is_503(self):
        from src.data.models import SourceUnavailable
        with mock.patch("src.web.serialize.analyze_etf",
                        side_effect=SourceUnavailable("원천 장애")):
            code, hdrs, data, _log = _call("GET", "/api/analyze_etf?market=US&query=SPY")
        self.assertEqual(code, 503)
        self.assertEqual(data["error"], "원천 장애")
        self.assertIn("retry-after", hdrs)
        self.assertEqual(len(server._CACHE), 0)

    def test_ai_source_down_is_503(self):
        from src.data.models import SourceUnavailable
        with mock.patch("src.data.gemini.is_available", return_value=True), \
             mock.patch("src.web.serialize.ai_opinion", side_effect=SourceUnavailable("원천 장애")):
            code, hdrs, data, _log = _call("GET", "/api/opinion?market=US&query=AAPL")
        self.assertEqual(code, 503)
        self.assertIn("retry-after", hdrs)
        self.assertEqual(len(server._AI_CACHE), 0)

    def test_other_errors_stay_500(self):
        with mock.patch("src.web.serialize.analyze", side_effect=KeyError("boom")), \
             contextlib.redirect_stderr(io.StringIO()):
            code, hdrs, data, _log = _call("GET", "/api/analyze?market=US&query=AAPL")
        self.assertEqual(code, 500)
        self.assertEqual(data["error"], server._ERR_MSG)
        self.assertNotIn("retry-after", hdrs)

    def test_etf_error_payload_is_not_cached(self):
        """`analyze_etf`는 오류를 사전으로 돌려준다 — 그게 30분 캐시에 눌러앉으면 안 된다."""
        with mock.patch("src.web.serialize.analyze_etf", return_value={"error": "못 찾음"}):
            code, _h, _d, _log = _call("GET", "/api/analyze_etf?market=US&query=SPYX")
        self.assertEqual(code, 400)
        self.assertEqual(len(server._CACHE), 0)

    def test_generic_error_payload_is_not_cached(self):
        """포트폴리오의 '시세를 못 가져옴'처럼 일시적인 실패가 30분 동안 남으면 안 된다."""
        server.cached_generic("pf:x", lambda: {"error": "자산 시세를 가져오지 못해"})
        self.assertEqual(len(server._CACHE), 0)
        server.cached_generic("pf:y", lambda: {"ok": 1})
        self.assertEqual(len(server._CACHE), 1)


if __name__ == "__main__":
    unittest.main()
