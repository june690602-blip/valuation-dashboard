"""백테스트 채점의 **자**가 말한 대로 재는가 (ADR-0056 · 사전등록 2026-11-30).

여기서 지키는 것은 숫자가 아니라 규칙이다. 숫자는 패널이 바뀌면 움직이지만, 아래 다섯은
움직이면 안 된다 — 전부 실제로 한 번씩 어긋나 있던 자리다.

1. **부분 IC** — 기준선이 다 설명하는 신호는 0, 기준선 밖의 정보를 가진 신호는 남는다.
2. **완전관측** — 지평 끝이 데이터 끝을 넘는 시점은 통째로 버린다(폐지 종목만 남은 단면).
3. **판정 점수는 축 열에서 ①③⑤로 조립한다** — 패널의 `fair_mid`를 믿지 않는다(미국
   패널의 `fair_mid`는 ②가 든 4축이었다).
4. **판정은 지금 문턱으로 다시 내린다** — 패널의 `verdict` 열(옛 5등급)을 읽지 않는다.
5. **주 검정은 셋을 전부 요구한다** — 하나라도 빠지면 '보탠다'고 쓰지 않는다.

실제 패널로 재는 것은 `scripts/check_backtest_combos.py` · `check_backtest_horizon.py`가 한다.
"""
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"{name}_under_test",
                                                  ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


BL = _load("backtest_baseline")
REL, RIM, NORM = BL.V.FUNDAMENTAL_METHODS
BAND = "역사적 밴드"


def _ranks(*cols):
    return [pd.Series(c).rank().to_numpy(float) for c in cols]


class PartialICTest(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(7)
        n = 3000
        self.base = rng.normal(size=n)
        self.extra = rng.normal(size=n)
        self.ret = self.base + self.extra + rng.normal(size=n)
        self.noise = rng.normal(size=n)

    def test_기준선이_다_설명하는_신호는_0이다(self):
        """신호 = 기준선 + 수익률과 무관한 잡음. 단독 IC는 크지만 보태는 것은 없다."""
        signal = self.base + 0.5 * self.noise
        s, r, b = _ranks(signal, self.ret, self.base)
        self.assertGreater(float(np.corrcoef(s, r)[0, 1]), 0.3)
        self.assertLess(abs(BL.partial_ic(s, r, [b])), 0.05)

    def test_기준선_밖의_정보를_가진_신호는_남는다(self):
        signal = self.base + self.extra
        s, r, b = _ranks(signal, self.ret, self.base)
        self.assertGreater(BL.partial_ic(s, r, [b]), 0.3)

    def test_같은_표본만_쓴다(self):
        """기준선이 없는 행은 판정 쪽 IC에서도 빠져야 한다 — 다른 표본을 나란히 놓지 않는다."""
        n = 200
        rng = np.random.default_rng(1)
        panel = pd.DataFrame({"date": pd.Timestamp("2021-06-01"), BL.GAP: rng.normal(size=n),
                              BL.PBR: rng.normal(size=n), BL.SIZE: rng.normal(size=n),
                              "fwd": rng.normal(size=n)})
        panel.loc[:49, BL.PBR] = np.nan
        per = BL.increment_by_date(panel, BL.PBR, "fwd")
        self.assertEqual(int(per["n"].iloc[0]), 150)

    def test_시점당_30행_미만이면_못_잰_것이다(self):
        panel = pd.DataFrame({"date": pd.Timestamp("2021-06-01"), BL.GAP: np.arange(20.0),
                              BL.PBR: np.arange(20.0)[::-1], BL.SIZE: np.arange(20.0),
                              "fwd": np.arange(20.0)})
        per = BL.increment_by_date(panel, BL.PBR, "fwd")
        self.assertTrue(np.isnan(per["g|b"].iloc[0]))


class CompleteDatesTest(unittest.TestCase):
    def test_지평_끝이_데이터_끝을_넘는_시점을_버린다(self):
        dates = [pd.Timestamp(f"{y}-06-01") for y in range(2016, 2026)]
        end = pd.Timestamp("2026-08-06")
        keep = BL.complete_dates(dates, end, 1826)                # 5년
        self.assertEqual(sorted(t.year for t in keep), [2016, 2017, 2018, 2019, 2020, 2021])
        self.assertEqual(len(BL.complete_dates(dates, end, 365)), 10)

    def test_경계는_포함한다(self):
        t = pd.Timestamp("2021-06-01")
        self.assertEqual(BL.complete_dates([t], t + pd.Timedelta(days=365), 365), {t})
        self.assertEqual(BL.complete_dates([t], t + pd.Timedelta(days=364), 365), set())


class VerdictScoreTest(unittest.TestCase):
    def _panel(self):
        return pd.DataFrame({REL: [0.2, 1.0, -1.2, np.nan], RIM: [0.4, np.nan, -1.0, np.nan],
                             NORM: [0.1, 1.1, np.nan, np.nan], BAND: [3.0, 3.0, 3.0, 3.0],
                             "price": 100.0, "fair_mid": [500.0, 500.0, 500.0, 500.0],
                             "verdict": ["크게 저평가", "크게 저평가", "크게 고평가", "저평가"]})

    def test_있는_축만으로_재정규화한다(self):
        w = BL.verdict_weights()
        got = BL.gap_now(self._panel())
        want0 = np.log(sum(w[m] * np.exp(g) for m, g in ((REL, 0.2), (RIM, 0.4), (NORM, 0.1)))
                       / sum(w.values()))
        want1 = np.log((w[REL] * np.exp(1.0) + w[NORM] * np.exp(1.1)) / (w[REL] + w[NORM]))
        self.assertAlmostEqual(got.iloc[0], want0, places=12)
        self.assertAlmostEqual(got.iloc[1], want1, places=12)
        self.assertTrue(np.isnan(got.iloc[3]))

    def test_패널의_fair_mid와_밴드_열에_끌려가지_않는다(self):
        """미국 패널이 그랬다 — `fair_mid`가 ②를 포함한 4축이었다."""
        got = BL.gap_now(self._panel())
        self.assertLess(got.iloc[0], 1.0)                         # fair_mid(×5)라면 1.61
        self.assertNotAlmostEqual(got.iloc[0], float(np.log(5.0)), places=3)

    def test_지금_문턱으로_다시_판정하고_옛_라벨을_읽지_않는다(self):
        v = BL.verdict_now(self._panel())
        under, fair, over = BL.V.VERDICTS
        self.assertEqual(list(v[:3]), [fair, under, over])        # 0.2대 · 1.0대 · −1.1대
        # 못 내린 판정은 **결측**이다 — 그것이 None인지 NaN인지는 판다스 버전이 정한다
        # (3.x는 문자열 열의 결측을 NaN으로 둔다). 쓰는 쪽은 dropna와 == 뿐이다.
        self.assertTrue(pd.isna(v.iloc[3]))
        self.assertNotIn("크게 저평가", set(v.dropna()))

    def test_문턱의_양쪽이_갈린다(self):
        m = BL.V.VERDICT_LOG_THRESHOLD
        p = pd.DataFrame({REL: [m + 1e-6, m - 1e-6, -m - 1e-6, -m + 1e-6]})
        under, fair, over = BL.V.VERDICTS
        self.assertEqual(list(BL.verdict_now(p)), [under, fair, over, fair])


class PrimaryTestRuleTest(unittest.TestCase):
    """성공선은 사전등록이 그었다 — 부분 IC ≥ +0.010 · t > 2 · 5시점 중 4 이상 양(+)."""

    def _s(self, mean, t, pos, k=5):
        return {"g|b": (mean, t, pos, k)}

    def test_셋을_전부_채워야_통과다(self):
        self.assertTrue(BL.primary_passes(self._s(0.03, 2.5, 4)))

    def test_하나라도_빠지면_실패다(self):
        self.assertFalse(BL.primary_passes(self._s(0.009, 2.5, 5)))    # 크기
        self.assertFalse(BL.primary_passes(self._s(0.03, 1.9, 5)))     # t
        self.assertFalse(BL.primary_passes(self._s(0.03, 2.5, 3)))     # 시점 일관성
        self.assertFalse(BL.primary_passes(self._s(0.03, np.nan, 3, k=3)))   # t를 못 내는 창

    def test_한국_12개월에서_본_값은_t에서_떨어진다(self):
        """+0.013 · t 0.52 · 3/5 — 크기 하한은 넘지만 통과가 아니다."""
        self.assertFalse(BL.primary_passes(self._s(0.013, 0.52, 3)))

    def test_판정_단독이_서지_않으면_증분을_잴_바탕이_없다고_쓴다(self):
        s = {"ic_g": (0.05, 0.9, 3, 5), "ic_b": (0.05, 0.7, 3, 5), "diff": (0.0, 0.1, 3, 5),
             "g|b": (0.03, 1.0, 4, 5), "b|g": (0.02, 0.4, 3, 5)}
        text = " ".join(BL.sentence(s, "1/PBR"))
        self.assertIn("잴 바탕이 없다", text)
        self.assertNotIn("넘어 보탰다", text)

    def test_시점이_4개_미만이면_실패가_아니라_잴_수_없다고_쓴다(self):
        """t를 못 내는 창에서 '실패 · 역방향도 t ≤ 2'를 찍으면 재지 않은 것을 잰 것처럼 읽힌다."""
        nan = float("nan")
        s = {"ic_g": (0.17, nan, 3, 3), "ic_b": (0.23, nan, 3, 3), "diff": (-0.06, nan, 0, 3),
             "g|b": (-0.01, nan, 2, 3), "b|g": (0.16, nan, 3, 3)}
        text = " ".join(BL.sentence(s, "1/PBR"))
        self.assertIn("잴 수 없다", text)
        for word in ("실패", "구별되지 않는다", "확인되지 않았다", "넘어 보탰다"):
            self.assertNotIn(word, text)

    def test_역방향이_서면_기준선으로_설명된다고_쓴다(self):
        s = {"ic_g": (0.123, 4.41, 5, 5), "ic_b": (0.146, 3.97, 5, 5),
             "diff": (-0.024, -1.18, 1, 5), "g|b": (0.013, 0.52, 3, 5),
             "b|g": (0.080, 2.23, 4, 5)}
        text = " ".join(BL.sentence(s, "1/PBR"))
        self.assertIn("거의 전부 설명되며", text)
        self.assertIn("확인되지 않았다", text)
        self.assertNotIn("못했다", text)                          # IC 차 t가 −2를 못 넘는다


class F2UnmeasurableTest(unittest.TestCase):
    """F2 — **잴 수 없는 것은 '실패'가 아니다.** 바구니가 얇으면 None이 돌아와야 한다.

    옛 코드는 한 시점도 못 잰 `nan`을 '실패'로 찍었다(다른 바구니에서 돌고 있었다).
    """

    @classmethod
    def setUpClass(cls):
        cls.C = _load("check_backtest_combos")

    def _fv(self, diffs):
        years = (2021, 2022, 2023, 2024, 2025)
        return pd.DataFrame({
            "date": [pd.Timestamp(f"{y}-06-01") for y in years], "year": years,
            "n_bucket": 100, "n_hi": 30, "n_lo": 30, "ret_hi": 0.0, "ret_lo": 0.0,
            "ic_in_bucket": 0.0, "diff": diffs})

    def _quiet(self, fv):
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            return self.C._print_f2(fv, "시험", 0.03)

    def test_한_시점도_못_재면_None이다(self):
        self.assertIsNone(self._quiet(self._fv([np.nan] * 5)))

    def test_한_시점만_재면_t가_없으니_None이다(self):
        self.assertIsNone(self._quiet(self._fv([0.10, np.nan, np.nan, np.nan, np.nan])))

    def test_잴_수_있으면_통과와_실패를_가른다(self):
        self.assertTrue(self._quiet(self._fv([0.05, 0.06, 0.05, 0.07, 0.06])))
        self.assertFalse(self._quiet(self._fv([0.05, -0.20, 0.05, 0.07, -0.60])))


class HorizonBuildTest(unittest.TestCase):
    """`build()` — 불완전 시점에는 폐지 종목만 남고, 관문은 켰을 때만 건다."""

    @classmethod
    def setUpClass(cls):
        cls.H = _load("check_backtest_horizon")
        cls.tmp = tempfile.TemporaryDirectory()
        raw = Path(cls.tmp.name)
        days = pd.bdate_range("2019-01-01", "2026-08-06")
        alive = pd.Series(100.0, index=days)
        gone = alive[alive.index <= "2023-03-01"] * 0.5            # 2023-03에 주가가 끊긴다
        jump = alive.copy()
        jump[jump.index >= "2022-01-03"] = 1000.0                  # 하루에 10배, 그 뒤 유지
        for code, s in (("A", alive), ("B", gone), ("C", jump)):
            s.rename("close").to_frame().to_parquet(raw / f"px_{code}.parquet")
        cls.raw = raw
        cls.panel = pd.DataFrame({"date": [pd.Timestamp("2021-06-01")] * 3
                                  + [pd.Timestamp("2022-06-01")] * 3,
                                  "code": ["A", "B", "C"] * 2,
                                  "price": [100.0, 50.0, 100.0, 100.0, 50.0, 1000.0]})

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_지평이_데이터_끝을_넘는_시점에는_폐지_종목만_남는다(self):
        d = self.H.build(self.panel, self.raw)
        late = d[d["date"] == pd.Timestamp("2022-06-01")]          # 5년 끝 = 2027-06
        self.assertEqual(list(late[late["fwd_5년"].notna()]["code"]), ["B"])
        keep = BL.complete_dates(sorted(d["date"].unique()), d.attrs["data_end"], 1826)
        self.assertEqual(keep, {pd.Timestamp("2021-06-01")})

    def test_관문은_켰을_때만_스케일_점프를_버린다(self):
        off = self.H.build(self.panel, self.raw)
        on = self.H.build(self.panel, self.raw, guard=True)
        row = (on["code"] == "C") & (on["date"] == pd.Timestamp("2021-06-01"))
        self.assertAlmostEqual(float(off.loc[row, "fwd_1년"].iloc[0]), 9.0)     # 100 → 1000
        self.assertTrue(np.isnan(on.loc[row, "fwd_1년"].iloc[0]))
        self.assertAlmostEqual(float(on.loc[row, f"fwd_1년{self.H.RAW_SUFFIX}"].iloc[0]), 9.0)
        # 점프가 창 밖(이전)인 관측은 그대로 둔다
        later = (on["code"] == "C") & (on["date"] == pd.Timestamp("2022-06-01"))
        self.assertAlmostEqual(float(on.loc[later, "fwd_1년"].iloc[0]), 0.0)

    def test_기본값은_관문을_걸지_않는다(self):
        """ADR-0042·0043·0054의 재현 스크립트가 이 함수를 부른다 — 말없이 움직이면 안 된다."""
        d = self.H.build(self.panel, self.raw)
        self.assertFalse(any(c.endswith(self.H.RAW_SUFFIX) for c in d.columns))


if __name__ == "__main__":
    unittest.main()
