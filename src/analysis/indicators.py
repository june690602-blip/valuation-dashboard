"""5개 카테고리 지표 계산 — CompanyData만 입력받는 순수 함수.

값이 없거나 무의미하면(적자 PER 등) None으로 두고 절대 예외를 내지 않는다.
금융업은 차입 구조가 본업이라 일부 지표를 마스킹한다.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from ..data.models import CompanyData, currency_mismatch, issued_ratio
from .capital_cost import _tax_pair

# 금융업(은행·보험·증권)에서 의미 없는 지표
FINANCIAL_MASK = ["psr", "ev_ebitda", "p_fcf", "debt_ratio", "current_ratio",
                  "interest_coverage", "net_debt_ebitda", "fcf_yield", "ocf_ni"]

# 재무 통화 ≠ 주가 통화(ADR 등)일 때 성립하지 않는 지표 — 분자가 주가·시총(표시 통화),
# 분모가 재무값(본국 통화)이라 환율배만큼 틀어진다. peg는 per에서 파생돼 함께 막는다.
CURRENCY_MASK = ["per", "pbr", "psr", "ev_ebitda", "p_fcf", "peg",
                 "div_yield", "fcf_yield"]


@dataclass
class Indicators:
    valuation: dict = field(default_factory=dict)
    profitability: dict = field(default_factory=dict)
    growth: dict = field(default_factory=dict)
    stability: dict = field(default_factory=dict)
    cashflow: dict = field(default_factory=dict)
    series: dict = field(default_factory=dict)   # 연도별 시계열 (차트용)
    masked: list = field(default_factory=list)   # 마스킹된 지표명

    def flat(self) -> dict:
        out = {}
        for cat in (self.valuation, self.profitability, self.growth,
                    self.stability, self.cashflow):
            out.update(cat)
        return out


def _safe_div(a, b, allow_neg_num=True):
    if a is None or b is None or b == 0 or np.isnan(b) or np.isnan(a):
        return None
    if not allow_neg_num and a <= 0:
        return None
    return a / b


def _pos(v):
    """양수만 유효한 값 (적자 PER 등 방지)."""
    return v if v is not None and v > 0 else None


def _fiscal_year(label) -> int | None:
    """인덱스 라벨 → 회계연도 정수. 정수·Timestamp·'2023' 같은 문자열을 받는다. 못 읽으면 None."""
    if isinstance(label, (int, np.integer)) and not isinstance(label, bool):
        return int(label)
    if isinstance(label, (pd.Timestamp, np.datetime64)):
        return int(pd.Timestamp(label).year)
    if isinstance(label, str) and label.strip().isdigit():
        return int(label.strip())
    return None


def _growth_rate(s: pd.Series, years: int = 3):
    """`years`년 연평균 성장률(CAGR). 정확히 `years`년 전 값이 없으면 None.

    기간은 '남은 행 개수'가 아니라 **끝 연도 − 시작 연도**다. 결측 연도를 dropna로 지운 뒤
    행 개수로 n을 세면 2019→2023(4년)을 3년으로 나눠 성장률이 부풀려진다(10% → 13.6%).
    화면이 '3년 CAGR'이라고 찍으므로 다른 기간으로 조용히 대체하지 않는다 — 이력이 짧거나
    3년 전 해가 비었으면 N/A가 맞다. 시작·끝 값이 0 이하이면(적자→흑자 전환 등) None.
    """
    s = s.dropna()
    if len(s) < 2:
        return None
    by_year = {}
    for label, v in s.items():
        y = _fiscal_year(label)
        if y is None:
            return None
        by_year[y] = float(v)
    end_year = max(by_year)
    start_year = end_year - years
    if start_year not in by_year:
        return None
    start, end = by_year[start_year], by_year[end_year]
    if start <= 0 or end <= 0:
        return None
    return (end / start) ** (1 / years) - 1


def _yoy(s: pd.Series):
    s = s.dropna()
    if len(s) < 2 or s.iloc[-2] <= 0:
        return None
    return s.iloc[-1] / s.iloc[-2] - 1


def _average_balance(d: CompanyData, col: str) -> float | None:
    """Average the current balance with the immediately preceding balance.

    When TTM is unavailable, ``latest`` already equals the latest annual value.
    In that case the previous annual value must be used instead of duplicating
    the latest value.
    """
    annual = d.annual(col)
    current = _pos(d.latest(col))
    if current is None:
        return None
    has_ttm_balance = (
        d.ttm is not None and col in d.ttm.index and pd.notna(d.ttm[col])
    )
    if has_ttm_balance and len(annual):
        previous = _pos(float(annual.iloc[-1]))
    elif len(annual) >= 2:
        previous = _pos(float(annual.iloc[-2]))
    else:
        previous = None
    return float(np.mean([current, previous])) if previous is not None else current


# 세율을 못 잴 때의 법정세율 근사와 유효세율의 유효범위·클립 — capital_cost.py의
# compute_capital_cost·_effective_tax_rate와 같은 값이다(그쪽이 상수로 내보내지 않아 옮겨 적는다.
# 한쪽을 바꾸면 다른 쪽도 바꿀 것).
_DEFAULT_TAX = {"KR": 0.24}
_DEFAULT_TAX_OTHER = 0.21
_TAX_VALID = (0.03, 0.45)
_TAX_CLIP = (0.05, 0.40)


def _year_tax_rate(tax, pretax, default: float) -> float:
    """한 해의 NOPAT용 세율. 세전이익이 양수인 해만 실효세율, 나머지는 법정세율 근사.

    적자 해는 법인세도 환입(음수)이라 음수÷음수가 그럴듯한 세율을 만든다 —
    capital_cost._tax_pair가 이미 버리는 값이고 같은 함수를 그대로 쓴다.
    """
    rate = _tax_pair(tax, pretax)
    if rate is None or not (_TAX_VALID[0] <= rate <= _TAX_VALID[1]):
        return default
    return float(np.clip(rate, *_TAX_CLIP))


def _roic_series(fin: pd.DataFrame, market: str) -> pd.Series:
    """연도별 ROIC = 영업이익 × (1 − 세율) / (자본 + 차입 − 현금).

    투하자본이 0 이하인 해는 비운다 — capital_cost.roic의 `invested > 0`과 같은 규칙이다
    (순현금 기업에서 자본 100·현금 120이면 −39%가 찍혔다). 차입금·현금을 못 받은 해도
    0으로 메우지 않고 비운다 — 차입 결측을 0으로 보면 투하자본이 줄어 ROIC가 부풀려진다.
    """
    default = _DEFAULT_TAX.get(market, _DEFAULT_TAX_OTHER)
    rates = pd.Series([_year_tax_rate(t, p, default)
                       for t, p in zip(fin["tax_expense"], fin["pretax_income"])],
                      index=fin.index, dtype=float)
    invested = fin["total_equity"] + fin["total_debt"] - fin["cash"]
    roic = fin["operating_income"] * (1 - rates) / invested.where(invested > 0)
    return roic.dropna()


def _latest_whole(d: CompanyData, whole: str, owners: str) -> float | None:
    """회사 전체 값(비지배지분 포함). 없으면 주주 몫으로 물러난다 — ADR-0057.

    **기간을 섞지 않는다.** TTM에 주주 몫은 있는데 회사 전체 값이 없으면, `latest()`가 연간
    값으로 내려가 TTM 매출·자산과 다른 기간의 이익을 짝짓게 된다. 그때는 같은 기간의 주주
    몫을 쓴다 — 비지배지분만큼의 차이가 기간 불일치보다 작고 방향을 안다.
    """
    ttm = d.ttm
    has = lambda col: ttm is not None and col in ttm.index and pd.notna(ttm[col])   # noqa: E731
    if has(owners) and not has(whole):
        return d.latest(owners)
    value = d.latest(whole)
    return value if value is not None else d.latest(owners)


def _whole_series(fin: pd.DataFrame, whole: str, owners: str) -> pd.Series:
    """연도별 회사 전체 값. 그 해 값이 없으면 주주 몫으로 메운다."""
    if whole not in fin.columns:
        return fin[owners]
    return fin[whole].where(fin[whole].notna(), fin[owners])


def compute_indicators(d: CompanyData) -> Indicators:
    ind = Indicators()
    fin, mcap, price = d.financials, d.market_cap, d.price
    eps = _pos(d.latest("eps"))
    equity = _pos(d.latest("total_equity"))
    revenue = _pos(d.latest("revenue"))
    ebitda = _pos(d.latest("ebitda"))
    fcf = d.latest("fcf")
    ocf = d.latest("ocf")
    ni = d.latest("net_income")
    # 주주 몫(`ni`·`equity`)은 주가·주당 값·ROE와 짝짓고, 회사 전체 값은 자산·매출·부채·
    # 현금흐름과 짝짓는다(ADR-0057). 분자와 분모가 같은 쪽을 봐야 한다.
    ni_whole = _latest_whole(d, "net_income_total", "net_income")
    equity_whole = _pos(_latest_whole(d, "equity_total", "total_equity"))
    oi = d.latest("operating_income")
    # 차입금·현금은 '없음(0)'과 '못 받음(None)'을 가른다. `or 0.0`으로 뭉개면 차입금 결측이
    # EV를 줄여 EV/EBITDA가 싸 보이고 순차입금이 음수(=순현금)로 찍힌다 — 한국은 차입금을
    # 야후 보충에 기대 결측이 드물지 않다. 실제 0은 0으로 계산한다.
    debt = d.latest("total_debt")
    cash = d.latest("cash")
    net_debt = debt - cash if debt is not None and cash is not None else None
    # ── ① 밸류에이션 ──────────────────────────────────────────────
    # PER은 피어·네이버 PER과 나란히 놓인다 — 그쪽 EPS는 `지배순이익 ÷ 발행주식수`다
    # (ADR-0057). 유통주식수로 나눈 우리 EPS로 나누면 자기주식이 많은 회사일수록 PER이
    # 남들보다 낮게 찍힌다. 판정의 회귀 PER 자리와 같은 환산을 쓴다.
    per = _safe_div(price, eps * issued_ratio(d) if eps else None)
    pbr = _safe_div(mcap, equity)
    psr = _safe_div(mcap, revenue)
    # EV는 회사 전체에 대한 청구권의 합이다 — 비지배지분도 들어간다(야후 EV와 같은 정의).
    minority = max(equity_whole - equity, 0.0) if equity_whole and equity else 0.0
    ev = mcap + net_debt + minority if net_debt is not None and mcap is not None else None
    ev_ebitda = _safe_div(ev, ebitda) if ebitda else None
    p_fcf = _safe_div(mcap, _pos(fcf))
    div_yield = d.official.get("DIV")
    if div_yield is None:
        div_paid = d.latest("dividends_paid")
        div_yield = _safe_div(div_paid, mcap) if div_paid else None

    eps_growth = _growth_rate(fin["eps"] if "eps" in fin else pd.Series(dtype=float)) \
        or _growth_rate(fin["net_income"])
    peg = _safe_div(per, eps_growth * 100) if per and eps_growth and eps_growth > 0 else None

    ind.valuation = {"per": per, "pbr": pbr, "psr": psr, "ev_ebitda": ev_ebitda,
                     "p_fcf": p_fcf, "div_yield": div_yield, "peg": peg}

    # ── ② 수익성 ──────────────────────────────────────────────────
    avg_equity = _average_balance(d, "total_equity")
    avg_assets = _average_balance(d, "total_assets")
    gp = d.latest("gross_profit")

    ind.profitability = {
        "roe": _safe_div(ni, avg_equity),
        "roa": _safe_div(ni_whole, avg_assets),
        "gross_margin": _safe_div(gp, revenue),
        "op_margin": _safe_div(oi, revenue),
        "net_margin": _safe_div(ni_whole, revenue),
    }

    # ── ③ 성장성 ──────────────────────────────────────────────────
    ind.growth = {
        "rev_yoy": _yoy(fin["revenue"]),
        "rev_cagr3": _growth_rate(fin["revenue"]),
        "op_cagr3": _growth_rate(fin["operating_income"]),
        "eps_cagr3": eps_growth,
    }

    # ── ④ 재무 안정성 ─────────────────────────────────────────────
    liabilities = d.latest("total_liabilities")
    ca, cl = d.latest("current_assets"), d.latest("current_liabilities")
    int_exp = _pos(d.latest("interest_expense"))
    ind.stability = {
        "debt_ratio": _safe_div(liabilities, equity_whole),    # 한국식 부채비율(부채총계/자본총계)
        "current_ratio": _safe_div(ca, cl),
        "interest_coverage": _safe_div(oi, int_exp) if int_exp else None,
        "net_debt_ebitda": _safe_div(net_debt, ebitda) if ebitda else None,
    }

    # ── ⑤ 현금흐름·이익의 질 ──────────────────────────────────────
    ind.cashflow = {
        "ocf": ocf, "fcf": fcf,
        "fcf_yield": _safe_div(fcf, mcap),
        "ocf_ni": _safe_div(ocf, _pos(ni_whole)),
    }

    # ── 연도별 시계열 (차트용) ─────────────────────────────────────
    s = {}
    for col in ("revenue", "operating_income", "net_income", "ocf", "fcf",
                "total_debt", "cash"):
        s[col] = fin[col].dropna()
    s["op_margin"] = (fin["operating_income"] / fin["revenue"]).dropna()
    s["net_margin"] = (_whole_series(fin, "net_income_total", "net_income")
                       / fin["revenue"]).dropna()
    s["debt_ratio"] = (fin["total_liabilities"]
                       / _whole_series(fin, "equity_total", "total_equity")).dropna()
    s["current_ratio"] = (fin["current_assets"] / fin["current_liabilities"]).dropna()
    # 연도별 ROE (평균자본 기준)
    eq = fin["total_equity"]
    avg_eq = (eq + eq.shift(1)) / 2
    avg_eq = avg_eq.fillna(eq)
    # 평균자본이 0 이하면 적자 ÷ 음수 자본이 '양수 ROE'로 찍힌다 → 그 해는 비운다(TTM과 같은 방어).
    s["roe"] = (fin["net_income"] / avg_eq.where(avg_eq > 0)).dropna()
    # 연도별 ROIC = NOPAT / 투하자본 — 같은 화면의 capital_cost.roic과 같은 규칙을 쓴다.
    s["roic"] = _roic_series(fin, d.market)
    ind.series = s

    # ── 금융업 마스킹 ─────────────────────────────────────────────
    if d.is_financial:
        for cat in (ind.valuation, ind.stability, ind.cashflow):
            for k in list(cat):
                if k in FINANCIAL_MASK:
                    cat[k] = None
        ind.masked = [k for k in FINANCIAL_MASK]
        ind.series.pop("roic", None)  # 투하자본 개념 부적합

    # ── 통화 혼재 마스킹 (ADR 등) ─────────────────────────────────
    # 재무 통화 ≠ 주가 통화면 '주가·시총 ÷ 재무값' 지표가 환율배만큼 틀어진다.
    # 재무끼리의 비율(ROE·마진·성장률·부채비율)은 통화가 약분돼 그대로 둔다.
    if currency_mismatch(d):
        for cat in (ind.valuation, ind.cashflow):
            for k in list(cat):
                if k in CURRENCY_MASK:
                    cat[k] = None
        # 배당수익률은 야후가 계산해 준 값(official)이면 통화가 맞으므로 살린다.
        if d.official.get("DIV") is not None:
            ind.valuation["div_yield"] = d.official.get("DIV")
        ind.masked = sorted(set(ind.masked) | set(CURRENCY_MASK))
    return ind
