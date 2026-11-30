"""판정 헤더의 숫자·문장을 브라우저가 받는 JS로 직접 돌려 손계산과 대조한다.

`scripts/stock_verdict_probe.js`가 `web/assets/stock-format.js`와 `stock.js`를 Node VM에
올려 함수를 부르고 헤더 HTML을 뽑는다. **기대값은 구현에서 베끼지 않고 손으로 계산했다**:

- 괴리율 gap은 현재가 기준(적정가/현재가 − 1)이고, 헤드라인 문장은 적정가 기준
  (현재가/적정가 − 1 = 1/(1+gap) − 1)으로 말한다.
  gap +1.6 → 1/2.6 − 1 = −61.5% · gap −0.65 → 1/0.35 − 1 = +185.7%
- 눈금 위치 = 50 − ln(1+gap)/(2·thr)·50, 2~98에서 자름. thr 0.897에서
  gap +2.0 → 50 − 1.0986/1.794·50 ≈ 19.38 · gap −0.7 → 50 + 1.2040/1.794·50 ≈ 83.56
  (옛 ±40% 클램프가 살아 있으면 gap +2.0이 40.62 — '적정' 칸 — 에 선다)
- 판정 문턱 thr 0.897 → 위 e^0.897 − 1 = +145.2% · 아래 e^−0.897 − 1 = −59.2%

`node`가 없으면 건너뛴다(CI 러너에는 있다 — quality.yml이 JS 문법 검사에 쓴다).
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / "scripts" / "stock_verdict_probe.js"
NODE = shutil.which("node")
THR = 0.897


def run(cases: list[dict]) -> list:
    proc = subprocess.run([NODE, str(PROBE)], input=json.dumps(cases), capture_output=True,
                          text=True, encoding="utf-8", timeout=60)
    if proc.returncode != 0:
        raise AssertionError(f"탐침 실패: {proc.stderr}")
    out = json.loads(proc.stdout)
    for c, o in zip(cases, out):
        if "error" in o:
            raise AssertionError(f"{c.get('fn') or c.get('kind')}: {o['error']}")
    return [o["value"] for o in out]


def fmt(fn: str, *args, cur: str = "KRW"):
    return run([{"kind": "fmt", "fn": fn, "args": list(args), "cur": cur}])[0]


def stock_payload(verdict, gap, price=100000.0, fair_mid=None, **extra) -> dict:
    v = {"verdict": verdict, "gap": gap, "fair_mid": fair_mid, "fair_low": None,
         "fair_high": None, "verdict_threshold_log": THR, "weights": {}, "estimates": [],
         "fundamental_only": True}
    v.update(extra)
    return {"computed_at": "2026-11-30 09:00",
            "meta": {"ticker": "005930", "name": "삼성전자", "market": "KR", "benchmark": "KOSPI",
                     "price": price, "currency": "KRW", "asof": "2026-11-28",
                     "ai_available": False},
            "verdict": v, "price": {"lo52": 90000.0}, "commentary": []}


MARKER = re.compile(r"left:([\d.]+)%;top:26px")


def marker_pos(html: str) -> float | None:
    m = MARKER.search(html)
    return float(m.group(1)) if m else None


def strip_tags(html: str) -> str:
    return re.sub(r"<[^>]+>", "", html)


@unittest.skipUnless(NODE, "node가 없다")
class PriceVsFairTests(unittest.TestCase):
    """1번 — 헤드라인 숫자는 적정가 기준이다."""

    def test_hand_computed_values(self):
        self.assertAlmostEqual(fmt("priceVsFair", 1.6), -0.615385, places=5)
        self.assertAlmostEqual(fmt("priceVsFair", -0.65), 1.857143, places=5)

    def test_undefined_when_fair_is_not_positive(self):
        self.assertIsNone(fmt("priceVsFair", -1.0))
        self.assertIsNone(fmt("priceVsFair", -1.5))
        self.assertIsNone(fmt("priceVsFair", None))

    def test_headline_never_says_more_than_100_percent_lower(self):
        html = run([{"kind": "header", "payload": stock_payload("저평가", 1.6, fair_mid=260000.0)}])[0]
        text = strip_tags(html)
        self.assertIn("적정가보다 61.5% 낮습니다", text)
        self.assertIn("괴리율 +160.0%", text)
        self.assertNotIn("160.0% 낮습니다", text)

    def test_overvalued_headline(self):
        html = run([{"kind": "header", "payload": stock_payload("고평가", -0.65, fair_mid=35000.0)}])[0]
        self.assertIn("적정가보다 185.7% 높습니다", strip_tags(html))


@unittest.skipUnless(NODE, "node가 없다")
class MarkerTests(unittest.TestCase):
    """2번 — 마커는 자르지 않은 괴리율로 선다."""

    def test_hand_computed_positions(self):
        self.assertAlmostEqual(fmt("gapToPos", 2.0, THR), 19.38, delta=0.01)
        self.assertAlmostEqual(fmt("gapToPos", -0.7, THR), 83.56, delta=0.01)

    def test_threshold_lands_on_zone_edges(self):
        self.assertAlmostEqual(fmt("gapToPos", 1.452277, THR), 25.0, delta=0.01)
        self.assertAlmostEqual(fmt("gapToPos", -0.592225, THR), 75.0, delta=0.01)

    def test_bar_clamp(self):
        self.assertEqual(fmt("gapToPos", 50.0, THR), 2)
        self.assertEqual(fmt("gapToPos", -0.999, THR), 98)
        self.assertIsNone(fmt("gapToPos", -1.0, THR))

    def test_header_marker_sits_in_the_undervalued_zone(self):
        """Red: 옛 `gp = clamp(gap, ±0.4)`이면 40.62('적정' 칸)."""
        html = run([{"kind": "header", "payload": stock_payload("저평가", 2.0, fair_mid=300000.0)}])[0]
        pos = marker_pos(html)
        self.assertIsNotNone(pos)
        self.assertAlmostEqual(pos, 19.38, delta=0.01)
        self.assertLess(pos, 25)

    def test_header_marker_overvalued(self):
        html = run([{"kind": "header", "payload": stock_payload("고평가", -0.7, fair_mid=30000.0)}])[0]
        self.assertAlmostEqual(marker_pos(html), 83.56, delta=0.01)


@unittest.skipUnless(NODE, "node가 없다")
class ThresholdSentenceTests(unittest.TestCase):
    """3번 — 문턱은 서버 값에서 만들고, 오차와 실제로 견준다."""

    def test_bounds(self):
        b = fmt("thresholdBounds", THR)
        self.assertAlmostEqual(b["up"], 1.4523, places=3)
        self.assertAlmostEqual(b["down"], -0.5922, places=3)

    def test_sentence_numbers_and_comparison(self):
        wide = strip_tags(fmt("thresholdLine", THR, [0.57, 0.67]))
        self.assertIn("145%", wide)
        self.assertIn("59%", wide)
        self.assertIn("넓게", wide)
        narrow = strip_tags(fmt("thresholdLine", 0.5, [0.57, 0.67]))
        self.assertIn("좁습니다", narrow)
        self.assertIn("65%", narrow)        # e^0.5 − 1 = 64.9%
        self.assertIn("39%", narrow)        # 1 − e^−0.5 = 39.3%
        self.assertNotIn("넓게", strip_tags(fmt("thresholdLine", THR, [])))

    def test_header_no_longer_says_ten_percent(self):
        legs = {"measured": [{"label": "PER", "mae": 0.57, "up": 0.768, "down": -0.434},
                             {"label": "PBR", "mae": 0.67, "up": 0.954, "down": -0.488}],
                "unmeasured": [], "worst_leg": "PBR", "up": 0.954, "margin": -0.488}
        html = run([{"kind": "header",
                     "payload": stock_payload("적정 수준", 1.2, fair_mid=220000.0, leg_error=legs)}])[0]
        text = strip_tags(html)
        self.assertNotIn("±10%", text)
        self.assertIn("145%", text)
        self.assertIn("넓게 잡았습니다", text)

    def test_threshold_shown_even_without_leg_error(self):
        html = run([{"kind": "header", "payload": stock_payload("적정 수준", 1.2, fair_mid=220000.0)}])[0]
        self.assertIn("145%", strip_tags(html))


@unittest.skipUnless(NODE, "node가 없다")
class FairLevelSentenceTests(unittest.TestCase):
    """4번 — '적정 수준'은 현재가를 범위와 실제로 견준다."""

    def line(self, price, low, high):
        v = {"verdict": "적정 수준", "gap": 0.5, "fair_low": low, "fair_high": high}
        return fmt("verdictLine", v, price)

    def test_inside_below_above(self):
        self.assertIn("범위 안에", self.line(150, 120, 180))
        self.assertIn("범위보다 아래", self.line(100, 120, 180))
        self.assertIn("범위보다 위", self.line(200, 120, 180))

    def test_without_range(self):
        self.assertIn("판정 문턱 안쪽", self.line(100, None, None))


@unittest.skipUnless(NODE, "node가 없다")
class NoInventedVerdictTests(unittest.TestCase):
    """5번 — 판정이 없으면 '적정'을 지어내지 않는다."""

    def test_vidx_unknown_is_null(self):
        self.assertIsNone(fmt("vIdx", None))
        self.assertIsNone(fmt("vIdx", "없는등급"))
        self.assertEqual(fmt("vIdx", "적정 수준"), 1)
        self.assertIsNone(fmt("vTone", None))
        self.assertIsNone(fmt("vPos", None))

    def test_ai_tab_says_pending(self):
        html = run([{"kind": "ai", "payload": stock_payload(None, None)}])[0]
        self.assertIn("판정 보류 — 데이터 부족", html)
        self.assertNotIn("적정 범위 관찰", html)

    def test_header_without_verdict_draws_no_marker(self):
        html = run([{"kind": "header", "payload": stock_payload(None, None)}])[0]
        self.assertIsNone(marker_pos(html))
        self.assertNotIn("left:null", html)


@unittest.skipUnless(NODE, "node가 없다")
class CurrencyAwareTests(unittest.TestCase):
    """6번 — 달러 가격·주당 값은 소수 둘째 자리, 원화는 won()과 한 글자도 다르지 않다."""

    def test_usd(self):
        self.assertEqual(fmt("perShare", 6.42, cur="USD"), "$6.42")
        self.assertEqual(fmt("perShare", 0.4, cur="USD"), "$0.40")
        self.assertEqual(fmt("perShare", 1234.5, cur="USD"), "$1,234.50")
        self.assertEqual(fmt("compactWon", 0.4, cur="USD"), "$0.40")
        self.assertEqual(fmt("compactWon", 197.43, cur="USD"), "$197")

    def test_krw_identical_to_won(self):
        for v in (None, 0, 1234.5678, 231000, -5, 0.4):
            self.assertEqual(fmt("perShare", v), fmt("won", v))
        self.assertEqual(fmt("compactWon", 231000), "231천")


@unittest.skipUnless(NODE, "node가 없다")
class SafeUrlTests(unittest.TestCase):
    """7번 — 링크 스킴은 http/https만."""

    def test_schemes(self):
        self.assertEqual(fmt("safeUrl", "https://a.example/x?y=1"), "https://a.example/x?y=1")
        self.assertEqual(fmt("safeUrl", "HTTP://a.example"), "HTTP://a.example")
        for bad in ("javascript:alert(1)", " javascript:alert(1)", "data:text/html,x",
                    "//evil.example", "", None):
            self.assertEqual(fmt("safeUrl", bad), "#", bad)

    def test_bond_copy_matches(self):
        src = (ROOT / "web" / "assets" / "bond.js").read_text(encoding="utf-8")
        self.assertIn("function safeUrl(u) { return /^https?:\\/\\//i.test(", src)
        self.assertNotIn("esc(it.link || '#')", src)


if __name__ == "__main__":
    unittest.main()
