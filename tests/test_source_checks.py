"""바깥 자료가 끊기면 **알아챈다** (ADR-0059).

네이버가 기업개요 화면을 새 주소로 옮겼을 때 아무도 몰랐다. 응답은 200이었고 화면에는 빈
칸만 남았다. 그래서 여기서 지키는 것은 '응답이 왔는가'가 아니라 **'알맹이가 있는가'**다.
"""
from __future__ import annotations

import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import requests

from scripts import check_sources as cs
from src.data import bonds, naver, routes, universe

V3 = """<div class="cmp_comment">
<ul class="dot_cmp"> <li class="dot_cmp" data-cd="005930">동사는 1969년 설립된 전자 기업임.</li>
<li class="dot_cmp" data-cd="005930">R&amp;D 역량을 <b>강화</b>하고 있음.</li> </ul></div>"""


def _page(text="", status=200):
    def raise_for_status():
        if status >= 400:
            raise requests.HTTPError(str(status))
    return SimpleNamespace(text=text, status_code=status, url="https://stock.naver.com/x",
                           raise_for_status=raise_for_status)


class FreshRoutes(unittest.TestCase):
    def setUp(self):
        routes.reset()
        self.addCleanup(routes.reset)


class CompanyOverviewTests(FreshRoutes):
    fetch = staticmethod(naver.fetch_company_overview.__wrapped__)

    def test_reads_the_new_page(self):
        with patch.object(routes.http_client, "get", return_value=_page(V3)):
            got = self.fetch("005930")
        self.assertEqual(got["summary"],
                         "동사는 1969년 설립된 전자 기업임. R&D 역량을 강화 하고 있음.")

    def test_falls_back_when_the_first_address_dies(self):
        seen = []

        def get(url, **_):
            seen.append(url)
            return _page(status=404) if len(seen) == 1 else _page(V3)

        with patch.object(routes.http_client, "get", side_effect=get):
            self.assertTrue(self.fetch("005930")["summary"])
        self.assertEqual(len(set(seen)), 2)

    def test_all_addresses_dead_is_an_error_not_a_blank(self):
        with patch.object(routes.http_client, "get", return_value=_page(status=404)):
            with self.assertRaises(requests.HTTPError):
                self.fetch("005930")


class BlankIsNotCachedTests(FreshRoutes):
    """원천이 잠깐 비었을 뿐인데 그 빈 값을 며칠씩 붙들면 끊긴 시간이 그만큼 늘어난다."""

    def test_overview(self):
        now = {"page": _page("<html></html>")}
        with patch.object(routes.http_client, "get", side_effect=lambda *_a, **_k: now["page"]), \
                _temp_cache():
            self.assertIsNone(naver.fetch_company_overview("000001")["summary"])
            now["page"] = _page(V3)
            self.assertTrue(naver.fetch_company_overview("000001")["summary"])

    def test_policy_rates(self):
        ok = SimpleNamespace(raise_for_status=lambda: None, json=lambda: {
            "result": {"standardInterest": [{"name": "한국은행", "closePrice": "3.25"}]}})
        with patch.object(routes.http_client, "get", side_effect=[OSError("끊김"), ok]), _temp_cache():
            self.assertEqual(bonds.fetch_policy_rates(), {})
            self.assertEqual(bonds.fetch_policy_rates()["한국은행"], 3.25)

    def test_etf_search_list(self):
        import sys
        import pandas as pd
        calls = []

        def listing(_):
            calls.append(1)
            if len(calls) == 1:
                raise OSError("끊김")
            return pd.DataFrame({"Symbol": ["069500"], "Name": ["KODEX 200"], "MarCap": [1]})

        with patch.dict(sys.modules, {"FinanceDataReader": SimpleNamespace(StockListing=listing)}), \
                _temp_cache():
            self.assertEqual(len(universe.get_kr_etf()), 0)
            self.assertEqual(len(universe.get_kr_etf()), 1)


def _temp_cache():
    import contextlib
    import tempfile
    from pathlib import Path
    from src.data import cache

    @contextlib.contextmanager
    def ctx():
        with tempfile.TemporaryDirectory() as tmp, patch.object(cache, "CACHE_DIR", Path(tmp)):
            yield
    return ctx()


class PolicyRateTests(FreshRoutes):
    def test_another_federal_bank_is_not_the_fed(self):
        """예비 주소는 열일곱 나라를 준다 — '연방'만 보면 인도 금리가 미국 자리에 앉는다."""
        rows = [{"name": "미국연방준비은행", "closePrice": "4.25"},
                {"name": "한국은행", "closePrice": "3.25"},
                {"name": "인도연방준비은행", "closePrice": "6.00"}]
        with patch.object(routes.http_client, "get", return_value=SimpleNamespace(
                raise_for_status=lambda: None, json=lambda: rows)):
            self.assertEqual(bonds.fetch_policy_rates.__wrapped__(),
                             {"미국 연준": 4.25, "한국은행": 3.25})


class BondHistoryTests(FreshRoutes):
    def test_keeps_three_years_when_the_first_address_goes_blank(self):
        """첫 주소가 '200인데 빈 값'이면 첫 쪽만 예비로 가고 나머지 쪽은 빈 채로 끝났다."""
        import pandas as pd

        def get(url, **_):
            if "front-api" in url:
                time.sleep(0.05 if "page=1&" in url else 0)      # 첫 쪽이 늦게 끝나는 날
                return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"result": []})
            number = int(url.split("page=")[1].split("&")[0])
            days = pd.date_range("2020-01-01", periods=1000)[(number - 1) * 60:number * 60]
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: [
                {"localTradedAt": str(d), "closePrice": "3.1"} for d in days])
        with patch.object(routes.http_client, "get", side_effect=get):
            self.assertEqual(len(bonds._naver_history_df("KR10YT=RR", 780)), 780)


class HealthTests(FreshRoutes):
    """밖에서는 멀쩡한데 **운영 서버만 막힌 것**은 그 서버가 직접 불러 봐야 안다."""

    def ask(self, **kw):
        from src.web import health
        if not kw.get("keep"):
            health.reset()
        self.addCleanup(health.reset)
        with patch.object(health.universe, "get_kr_listing", return_value=None), \
                patch.object(health.universe, "_kr_listing_usable", return_value=True), \
                patch.object(health.cache, "age_hours", return_value=kw.get("age", 1.0)), \
                patch.object(health.routes, "fetch", side_effect=kw.get("fetch", lambda r, **_: "값")):
            return health.snapshot()

    def test_names_the_blocked_source(self):
        def fetch(route, **_):
            if route is naver.OVERVIEW:
                raise requests.HTTPError("403")
            return "값"
        self.assertEqual(self.ask(fetch=fetch)["blocked"], ["네이버 기업개요"])
        self.assertEqual(self.ask()["blocked"], [])

    def test_a_blip_is_not_remembered_for_ten_minutes(self):
        """검사는 10초·40초 뒤에 다시 묻는다 — 실패를 오래 기억하면 세 번 다 같은 답이 간다."""
        from src.web import health
        clock = [1000.0]
        with patch.object(health.time, "time", side_effect=lambda: clock[0]):
            def down(route, **_):
                raise requests.Timeout("잠깐")
            self.assertTrue(self.ask(fetch=down)["blocked"])
            clock[0] += 9.0
            self.assertEqual(self.ask(fetch=lambda r, **_: "값", keep=True)["blocked"], [])
            clock[0] += 300.0
            self.assertEqual(self.ask(fetch=down, keep=True)["blocked"], [])      # 좋은 답은 10분

    def test_an_old_listing_is_not_called_healthy(self):
        """막히면 묵은 목록을 대신 준다 — 그걸 보고 '정상'이라 하면 안 된다."""
        self.assertFalse(self.ask(age=60.0)["kr_listing"])
        self.assertTrue(self.ask(age=20.0)["kr_listing"])


class AddressTests(FreshRoutes):
    ROUTE = routes.Route("시험", ("https://a.naver.com/", "https://b.naver.com/"),
                         lambda r: r.text or None)

    def test_a_dead_backup_is_reported_while_the_screen_still_works(self):
        """예비가 먼저 죽은 걸 모르면, 앞 주소가 죽는 날 물러날 곳이 없다."""
        def get(url, **_):
            return _page("값") if "a.naver" in url else _page(status=404)
        with patch.object(routes.http_client, "get", side_effect=get):
            with self.assertRaisesRegex(ValueError, "b.naver.com"):
                cs.every_address(self.ROUTE)

    def test_all_alive(self):
        with patch.object(routes.http_client, "get", return_value=_page("값")):
            self.assertIn("2곳", cs.every_address(self.ROUTE))


class RunnerTests(unittest.TestCase):
    def test_a_blip_is_retried(self):
        tries = []

        def flaky():
            tries.append(1)
            if len(tries) < 3:
                raise OSError("잠깐 끊김")
            return "10건"

        got = cs.run_one(cs.Source("시험", "화면", flaky), sleep=lambda _: None)
        self.assertTrue(got.ok)

    def test_an_empty_answer_is_broken_even_with_http_200(self):
        got = cs.run_one(cs.Source("시험", "화면", lambda: cs.need(None, "개요가 비었음")),
                         sleep=lambda _: None)
        self.assertFalse(got.ok)
        self.assertIn("개요가 비었음", got.detail)

    def test_secrets_never_reach_the_public_report(self):
        """이슈는 공개 저장소에 올라간다 — 주소에 실린 키가 예외 글에 섞여 나가면 안 된다."""
        def leak():
            raise OSError("https://x/api?crtfc_key=abcd1234&key=zzz9 실패")
        got = cs.run_one(cs.Source("시험", "화면", leak), sleep=lambda _: None)
        self.assertNotIn("abcd1234", got.detail)
        self.assertNotIn("zzz9", got.detail)

    def test_report_names_the_broken_source_and_the_screen(self):
        text = cs.report([cs.Result("네이버 기업개요", "종목 화면 · 기업 소개", False, "비었음"),
                          cs.Result("DART", "재무", True, "살아 있음")], moved={"a → b"})
        self.assertIn("네이버 기업개요", text)
        self.assertIn("종목 화면 · 기업 소개", text)
        self.assertIn("a → b", text)

    def test_a_server_only_problem_says_it_is_not_repairable(self):
        """코드로 고칠 수 없는 일에 자동 수리를 돌리면 구독만 쓴다 — 워크플로가 이 글을 본다."""
        site = cs.Result(cs.OUR_SITE.name, "사이트 전체", False, "정지됨")
        other = cs.Result("네이버 기업개요", "기업 소개", False, "비었음")
        self.assertIn(cs.SERVER_ONLY, cs.report([site], set()))
        self.assertNotIn(cs.SERVER_ONLY, cs.report([site, other], set()))

    def test_every_source_says_what_it_feeds(self):
        names = [s.name for s in cs.SOURCES]
        self.assertEqual(len(names), len(set(names)))
        self.assertTrue(all(s.screen for s in cs.SOURCES))


class CoverageTests(unittest.TestCase):
    def test_every_external_host_in_the_data_layer_is_checked(self):
        """새 원천을 붙이고 검사를 안 붙이면 여기서 걸린다 — 그게 이 장치가 낡지 않는 방법이다."""
        self.assertEqual(cs.unchecked_hosts(), set())


if __name__ == "__main__":
    unittest.main()
