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
    SHELL = '<script src="https://ssl.pstatic.net/app/main.js"></script>'

    def hunting(self, find):
        return route(hunt=routes.Hunt(("https://stock.naver.com/page",), find))

    def test_finds_the_new_address_in_the_page_scripts(self):
        self.serve({"stock.naver.com/page": page(self.SHELL), "main.js": page('"/v9/new"'),
                    "c.naver.com/v9/new": page("값")})
        find = lambda text: ["https://c.naver.com/v9/new?c={code}"] if "/v9/new" in text else []
        self.assertEqual(routes.fetch(self.hunting(find), code="7"), "값")
        self.assertEqual(routes.found(), {"시험": "https://c.naver.com/v9/new?c={code}"})
        self.asked.clear()
        routes.fetch(self.hunting(find), code="8")
        self.assertEqual(self.asked, ["https://c.naver.com/v9/new?c=8"])

    def test_never_calls_a_stranger(self):
        """화면 글에서 주운 주소다 — 그 회사 것이 아니면 부르지 않는다."""
        bad = ["https://evil.example/{code}", "http://c.naver.com/{code}",
               "https://naver.com.evil.example/{code}", "https://169.254.169.254/{code}"]
        self.serve({"stock.naver.com/page": page(self.SHELL)})
        with self.assertRaises(requests.HTTPError):
            routes.fetch(self.hunting(lambda _t: bad), code="1")
        self.assertFalse([u for u in self.asked if "evil" in u or "169.254" in u or u.startswith("http:")])

    def test_does_not_hunt_again_right_away(self):
        self.serve({"stock.naver.com/page": page(self.SHELL)})
        hunts = []
        r = self.hunting(lambda t: hunts.append(1) or [])
        for _ in range(3):
            with self.assertRaises(requests.HTTPError):
                routes.fetch(r, code="1")
        self.assertEqual(len(hunts), 1)

    def test_a_stock_without_the_value_does_not_start_a_hunt(self):
        """방금 다른 종목이 됐으면 주소가 죽은 게 아니라 그 종목에 값이 없는 것이다."""
        self.serve({"naver.com/good": page("값"), "naver.com/none": page("")})
        hunts = []
        r = self.hunting(lambda t: hunts.append(1) or [])
        routes.fetch(r, code="good")
        self.assertIsNone(routes.fetch(r, code="none"))
        self.assertEqual(hunts, [])


class OverviewHuntTests(unittest.TestCase):
    def test_reads_the_pieces_naver_ships(self):
        """실제 네이버 프로그램에 적힌 꼴 그대로(2027-01-02)."""
        js = ('return"local"===a||"dev"===a?"testnaver.wisereport.co.kr":"navercomp.wisereport.co.kr"}'
              '`https://${(0,ai.M)()}/v4/company/${(()=>{switch(a){case"company":return"c1010001"')
        self.assertEqual(naver.find_overview(js), [
            "https://navercomp.wisereport.co.kr/v4/company/c1010001.aspx?cmp_cd={code}"])


if __name__ == "__main__":
    unittest.main()
