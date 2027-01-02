"""주소가 죽으면 스스로 옮겨 간다 (ADR-0059).

순서는 셋이다 — 적어 둔 예비 주소 → 원천의 화면 프로그램에서 찾아낸 새 주소 → 그래도
없으면 오류. 찾아낸 주소는 **값이 실제로 나올 때만** 쓴다.
"""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import requests

from src.data import naver, routes


def page(text="", status=200, url="https://stock.naver.com/x"):
    def raise_for_status():
        if status >= 400:
            raise requests.HTTPError(str(status))
    return SimpleNamespace(text=text, status_code=status, url=url, raise_for_status=raise_for_status)


def route(**kw):
    base = dict(name="시험", templates=("https://a.naver.com/{code}", "https://b.naver.com/{code}"),
                read=lambda r: r.text or None)
    return routes.Route(**{**base, **kw})


class RoutesCase(unittest.TestCase):
    def setUp(self):
        routes.reset()
        self.addCleanup(routes.reset)
        self.asked: list[str] = []

    def serve(self, answers):
        def get(url, **_):
            self.asked.append(url)
            for key, value in answers.items():
                if key in url:
                    return value
            return page(status=404)
        patcher = patch.object(routes.http_client, "get", side_effect=get)
        patcher.start()
        self.addCleanup(patcher.stop)


class FallbackTests(RoutesCase):
    def test_moves_on_when_the_first_is_dead_or_blank(self):
        for broken in (page(status=404), page("")):
            routes.reset()
            self.asked.clear()
            with self.subTest(broken=broken.status_code):
                self.serve({"a.naver": broken, "b.naver": page("값")})
                self.assertEqual(routes.fetch(route(), code="1"), "값")

    def test_remembers_what_worked(self):
        """죽은 주소를 매번 먼저 두드리면 방문자가 그 시간을 낸다."""
        self.serve({"b.naver": page("값")})
        routes.fetch(route(), code="1")
        self.asked.clear()
        routes.fetch(route(), code="2")
        self.assertEqual(self.asked, ["https://b.naver.com/2"])

    def test_a_changed_shape_counts_as_dead(self):
        def read(r):
            return {"new": 1}["old"]
        self.serve({"naver": page("값")})
        with self.assertRaises(KeyError):
            routes.fetch(route(read=read), code="1")

    def test_all_dead_is_an_error(self):
        self.serve({})
        with self.assertRaises(requests.HTTPError):
            routes.fetch(route(), code="1")

    def test_blank_everywhere_is_none(self):
        self.serve({"naver": page("")})
        self.assertIsNone(routes.fetch(route(), code="1"))


class HuntTests(RoutesCase):
    """`1`은 값이 확실히 있는 대표 종목이다 — 새 주소인지는 늘 이 종목으로 가린다."""
    SHELL = '<script src="https://ssl.pstatic.net/app/main.js"></script>'
    NEW = "https://c.naver.com/v9/new?c={code}"

    def hunting(self, find=None):
        self.hunts = []
        find = find or (lambda text: [self.NEW] if "/v9/new" in text else [])
        return route(sample={"code": "1"}, hunt=routes.Hunt(
            ("https://stock.naver.com/page",), lambda text: self.hunts.append(1) or find(text)))

    def moved(self, **extra):
        """옛 주소는 다 죽었고 새 주소가 화면 프로그램에 적혀 있다."""
        self.serve({**extra, "stock.naver.com/page": page(self.SHELL),
                    "main.js": page('"/v9/new"'), "c.naver.com/v9/new": page("값")})

    def test_finds_the_new_address_in_the_page_scripts(self):
        self.moved()
        r = self.hunting()
        self.assertEqual(routes.fetch(r, code="7"), "값")
        self.assertEqual(routes.found(), {"시험": self.NEW})
        self.asked.clear()
        routes.fetch(r, code="8")
        self.assertEqual(self.asked, ["https://c.naver.com/v9/new?c=8"])

    def test_hunts_at_once_even_if_it_worked_a_minute_ago(self):
        """'조금 전에 됐으니 죽었을 리 없다'고 보면 끊긴 뒤 하루를 그냥 보낸다."""
        r = self.hunting()
        with patch.object(routes.http_client, "get", return_value=page("값")):
            routes.fetch(r, code="7")
        self.moved()
        self.assertEqual(routes.fetch(r, code="7"), "값")

    def test_everyone_waiting_gets_the_new_address(self):
        """피어 열 곳이 한꺼번에 온다 — 찾은 한 곳만 되고 나머지가 비면 안 된다."""
        from concurrent.futures import ThreadPoolExecutor
        self.moved()
        r = self.hunting()
        with ThreadPoolExecutor(10) as pool:
            got = list(pool.map(lambda i: routes.fetch(r, code=str(i)), range(10)))
        self.assertEqual(got, ["값"] * 10)
        self.assertEqual(len(self.hunts), 1)

    def test_a_visitor_does_not_wait_for_a_slow_hunt(self):
        import threading
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.moved()
        r = self.hunting(lambda text: gate.wait(5) and [self.NEW])
        with patch.object(routes, "VISITOR_WAIT_SEC", 0.05), self.assertRaises(requests.HTTPError):
            routes.fetch(r, code="7")
        gate.set()
        self.assertEqual(routes.fetch(r, code="7"), "값")       # 다음 손님은 받는다

    def test_a_stock_without_the_value_does_not_start_a_hunt(self):
        """그 종목에만 값이 없는 것이다 — 대표 종목이 되면 주소는 살아 있다."""
        self.serve({"naver.com/1": page("값"), "naver.com/none": page("")})
        r = self.hunting()
        self.assertIsNone(routes.fetch(r, code="none"))
        self.assertEqual(self.hunts, [])

    def test_a_stock_without_the_value_does_not_spoil_the_hunt(self):
        """값 없는 종목이 첫 손님이어도 맞는 새 주소를 버리지 않는다."""
        self.moved(**{"v9/new?c=none": page("")})
        r = self.hunting()
        self.assertIsNone(routes.fetch(r, code="none"))
        self.assertEqual(routes.fetch(r, code="7"), "값")

    def test_never_calls_a_stranger(self):
        """화면 글에서 주운 주소다 — 그 회사 것이 아니면 부르지 않는다."""
        bad = ["https://evil.example/{code}", "http://c.naver.com/{code}",
               "https://naver.com.evil.example/{code}", "https://169.254.169.254/{code}"]
        self.serve({"stock.naver.com/page": page(self.SHELL)})
        with self.assertRaises(requests.HTTPError):
            routes.fetch(self.hunting(lambda _t: bad), code="1")
        self.assertFalse([u for u in self.asked if "evil" in u or "169.254" in u or u.startswith("http:")])

    def test_a_found_address_may_not_send_us_elsewhere(self):
        followed = {}

        def get(url, **kw):
            followed[url.split("/")[2]] = kw.get("allow_redirects", True)
            return {"stock.naver.com": page('"/v9/new"'), "c.naver.com": page("값")}.get(
                url.split("/")[2], page(status=404))
        with patch.object(routes.http_client, "get", side_effect=get):
            routes.fetch(self.hunting(), code="7")
        self.assertFalse(followed["c.naver.com"])
        self.assertTrue(followed["a.naver.com"])

    def test_does_not_hunt_again_right_away(self):
        self.serve({"stock.naver.com/page": page(self.SHELL)})
        r = self.hunting()
        for _ in range(3):
            with self.assertRaises(requests.HTTPError):
                routes.fetch(r, code="1")
        self.assertEqual(len(self.hunts), 1)


class OverviewHuntTests(unittest.TestCase):
    def test_reads_the_pieces_naver_ships(self):
        """실제 네이버 프로그램에 적힌 꼴 그대로(2027-01-02)."""
        js = ('return"local"===a||"dev"===a?"testnaver.wisereport.co.kr":"navercomp.wisereport.co.kr"}'
              '`https://${(0,ai.M)()}/v4/company/${(()=>{switch(a){case"company":return"c1010001"')
        self.assertEqual(naver.find_overview(js), [
            "https://navercomp.wisereport.co.kr/v4/company/c1010001.aspx?cmp_cd={code}"])


if __name__ == "__main__":
    unittest.main()
