/* 값을 글자로, 판정을 어휘로 — stock.js에서 떼어냈다.

   **줄 수를 줄이려고 뗀 것이 아니다.** 이 저장소는 파일 크기 상한 관문을 이미 없앴고
   (`check_structure.py` 머리말 — *"줄 수는 읽기 어려움의 대리 지표일 뿐"*), 분할은
   읽는 사람이 실제로 헤맬 때 그 이유를 근거로 한다.

   **뗀 이유는 `CUR`에 주인이 없었다는 것 하나다.**

   ## `CUR`의 주인을 여기로 옮긴다

   예전에는 stock.js의 맨몸 전역 `var CUR = 'KRW'`였고 `renderAll()`·`renderEtf()`
   **두 곳이 각자 대입**했다. 포맷터를 떼어내려면 그 값을 넘겨야 하는데, 60여 개
   호출부에 통화 인자를 추가하는 것은 이 작업이 피하려는 종류의 변경이다.
   그래서 **소유자를 이 모듈로 옮기고** 대입은 `setCurrency()` 하나로 모았다.
   stock.js는 읽을 때 `currency()`를 부른다.

   ⚠ 이 파일은 ES 모듈이 아니다 — common.js·finmath.js·stock-price-chart.js와 같은
   IIFE + `window.X` 방식이다. `<script type="module">`로 바꾸면 로딩이 defer로 바뀌어
   실행 시점이 달라진다. 합격선이 **동작이 한 글자도 안 바뀌는 것**이라 그 변경은
   여기 섞지 않았다.

   밖의 것은 `esc` 하나만 쓴다(common.js). 사본을 만들면 같은 이름이 파일마다 다른
   뜻이 된다(R5 2번 바구니) — 복사하지 않고 window.DV에서 가져온다. */
(function () {
  'use strict';

  var esc = window.DV.esc;

  /* ── 통화 ── */
  var CUR = 'KRW';
  function setCurrency(c) { CUR = c || 'KRW'; }
  function currency() { return CUR; }

  /* ── 포맷터 ── */
  function won(v) { return v == null ? '—' : Math.round(v).toLocaleString('en-US'); }
  function fmtPrice(v) { if (v == null) return '—'; return CUR === 'KRW' ? won(v) + '원' : '$' + Number(v).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }
  function fmtMoney(v) {
    if (v == null) return '—'; var a = Math.abs(v);
    if (CUR === 'KRW') { if (a >= 1e12) return (v / 1e12).toFixed(1) + '조원'; if (a >= 1e8) return Math.round(v / 1e8).toLocaleString('en-US') + '억원'; return won(v) + '원'; }
    if (a >= 1e9) return '$' + (v / 1e9).toFixed(1) + 'B'; if (a >= 1e6) return '$' + (v / 1e6).toFixed(0) + 'M'; return '$' + won(v);
  }
  function fmtPct(v, d) { return v == null ? '—' : (v * 100).toFixed(d == null ? 1 : d) + '%'; }
  function fmtX(v) { if (v == null) return '—'; return (v < 10 ? v.toFixed(2) : v < 100 ? v.toFixed(1) : v.toFixed(0)) + '×'; }
  function fmtSigned(v) { return v == null ? '—' : (v >= 0 ? '+' : '') + (v * 100).toFixed(1) + '%'; }
  function fmtMult(key, v) { if (v == null) return '—'; if (key === 'div_yield') return (v * 100).toFixed(1) + '%'; if (key === 'peg') return v.toFixed(2); return fmtX(v); }
  /* 빈 값 '—'에 이유 말풍선을 붙인다(순수 CSS 툴팁, .na) — 왜 없는지 짧게 알린다. */
  function na(reason) { return '<span class="na" tabindex="0" data-tip="' + esc(reason) + '">—</span>'; }
  /* 달러 축 눈금 — $100 미만에서 정수로 반올림하면 $0.40이 "$0"이 된다. 그 아래만 소수 둘째 자리. */
  function compactWon(v) { if (v == null) return '—'; return CUR === 'KRW' ? Math.round(v / 1000).toLocaleString('en-US') + '천' : (Math.abs(v) >= 100 ? '$' + Math.round(v).toLocaleString('en-US') : '$' + Number(v).toFixed(2)); }
  /* 가격·주당 값(차트 숫자·방법별 표·52주 고저·정상 EPS). 한국 종목은 `won()`과
     **한 글자도 다르지 않게**(단위 없이 정수) 찍고, 달러 종목은 `$`와 소수 둘째 자리.
     예전에는 이 자리들이 `won()`을 바로 불러 미국 EPS $6.42가 "6", $0.40이 "0"으로 찍혔다. */
  function perShare(v) { if (v == null) return '—'; return CUR === 'KRW' ? won(v) : '$' + Number(v).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }

  /* ── 링크 ── */
  /* 외부 원천(RSS)에서 온 링크는 http/https만 통과시킨다. `esc()`는 따옴표를 막지만
     `javascript:` URL은 그대로 두므로, 원천이 오염되면 클릭 한 번이 스크립트 실행이 된다. */
  function safeUrl(u) { return /^https?:\/\//i.test(String(u == null ? '' : u)) ? String(u) : '#'; }

  /* ── 판정 어휘 ── */
  /* 판정 3등급 (ADR-0042). 파이썬 `valuation.VERDICTS`와 **순서까지** 같아야 한다 —
     `tests/test_analysis_accuracy.py`의 등급 목록 대조가 이 파일을 읽어 지킨다.
     옛 5등급에서 줄었고, 사라진 것은 '크게'가 붙던 양 끝과 그 안쪽 둘이다
     (백테스트에서 가운데 셋이 구별되지 않았다 · ADR-0028). */
  var VERDICTS = ['저평가', '적정 수준', '고평가'];
  /* 모르는 값(판정 보류·결측)이면 **null**이다. 예전에는 1('적정 수준')을 돌려줘서,
     판정을 못 낸 종목에서도 AI 탭이 "적정 범위 관찰"이라고 쓰고 눈금이 '적정' 칸을
     강조했다 — 내리지 않은 판정을 지어낸 셈이다. 부르는 쪽이 null을 처리한다. */
  function vIdx(v) { var i = VERDICTS.indexOf(v); return i < 0 ? null : i; }
  // 괴리율이 없을 때만 쓰는 자리 — 각 칸의 **중앙**이다(칸 경계가 25·75이므로).
  function vPos(v) { var i = vIdx(v); return i == null ? null : [12.5, 50, 87.5][i]; }
  function vTone(v) { var i = vIdx(v); return i == null ? null : i === 0 ? 'positive' : i === 1 ? 'neutral' : 'negative'; }

  /* ── 판정 산술 (ADR-0042) ──
     괴리율 `gap`은 **현재가 기준**이다: 적정가/현재가 − 1. 같은 차이를 **적정가 기준**
     ("현재가가 적정가보다 몇 % 낮다")으로 말하려면 현재가/적정가 − 1 = 1/(1+gap) − 1이다.
     예전 헤드라인은 gap을 그대로 적정가 기준 문장에 넣어서, '저평가'(gap ≥ +145%)가 뜨면
     언제나 "적정가보다 145% 넘게 낮다" — 불가능한 숫자 — 를 찍었다. */
  function priceVsFair(gap) { return (gap == null || !(gap > -1)) ? null : 1 / (1 + gap) - 1; }
  /* 판정 문턱(로그) → 원 스케일 두 끝. 위 = exp(thr)−1(저평가 경계), 아래 = exp(−thr)−1(고평가 경계). */
  function thresholdBounds(thrLog) { return thrLog > 0 ? { up: Math.exp(thrLog) - 1, down: Math.exp(-thrLog) - 1 } : null; }
  /* 괴리율 → 판정 눈금 위치(%). +괴리(상승여력)=왼쪽(저평가). 로그 공간에서 선형이고
     표시 범위가 문턱의 두 배라 문턱이 정확히 25%·75%에 온다. 2~98에서 자른다(막대 밖 금지).
     **넘기는 값을 미리 자르지 않는다** — 옛 ±40% 클램프가 살아 있어서 gap +200%(저평가)의
     마커가 40.6%('적정' 칸)에 섰다. */
  function gapToPos(g, thrLog) {
    if (g == null || !(g > -1) || !(thrLog > 0)) return null;   // gap ≤ −1은 적정가 0 이하
    var p = 50 - (Math.log(1 + g) / (thrLog * 2)) * 50;
    return Math.max(2, Math.min(98, p));
  }
  function pct1(x) { return (Math.abs(x) * 100).toFixed(1) + '%'; }
  /* 판정 헤드라인 옆 한 줄. `v`는 페이로드의 verdict, `price`는 현재가. 문장만 만들고 HTML은 없다. */
  function verdictLine(v, price) {
    var i = vIdx(v && v.verdict);
    if (i == null) return v && v.gap != null ? '판정을 내리지 못했습니다 — 판정 보류.' : '적정가를 계산하지 못했습니다.';
    if (i === 1) {
      // 범위와 실제로 견준다 — '적정 수준'이어도 현재가가 범위 밖일 수 있다(문턱이 범위보다 넓다).
      if (v.fair_low != null && v.fair_high != null && price != null) {
        if (price < v.fair_low) return '현재가가 펀더멘털 적정가 범위보다 아래에 있지만, 차이가 판정 문턱 안쪽입니다.';
        if (price > v.fair_high) return '현재가가 펀더멘털 적정가 범위보다 위에 있지만, 차이가 판정 문턱 안쪽입니다.';
        return '현재가가 펀더멘털 적정가 범위 안에 있습니다.';
      }
      return '현재가와 펀더멘털 적정가의 차이가 판정 문턱 안쪽입니다.';
    }
    var r = priceVsFair(v.gap);
    if (r == null) return v.gap == null ? '적정가를 계산하지 못했습니다.' : '적정가가 0 이하로 계산되어 현재가와 비율로 견줄 수 없습니다.';
    // 두 기준을 한 문장에 함께 둔다 — 바로 아래 '괴리율'(현재가 기준)과 숫자가 달라 보이는 이유를 말한다.
    return '현재가가 펀더멘털 적정가보다 ' + pct1(r) + ' ' + (r < 0 ? '낮습니다' : '높습니다') +
      ' — 적정가까지의 ' + (r < 0 ? '상승여력' : '하락위험') + '은 괴리율 ' + fmtSigned(v.gap) + '입니다.';
  }
  /* 판정 문턱을 퍼센트로 말하고, 화면에 찍힌 오차(로그 MAE)와 **실제로 견줘** 넓다/좁다를 정한다.
     `maes`는 그 화면이 ±N%로 보여 주는 다리들의 로그 MAE 목록(없으면 견주지 않는다). */
  function thresholdLine(thrLog, maes) {
    var b = thresholdBounds(thrLog);
    if (!b) return '';
    var s = '<b>판정 문턱</b>은 적정가가 현재가보다 <b class="mono">' + Math.round(b.up * 100) +
      '%</b> 이상 높을 때만 저평가, <b class="mono">' + Math.round(-b.down * 100) +
      '%</b> 이상 낮을 때만 고평가로 잡습니다 — 그 사이는 모두 적정 수준입니다.';
    var ms = (maes || []).filter(function (m) { return m != null && isFinite(m); });
    if (ms.length) {
      var worst = Math.max.apply(null, ms);
      s += thrLog > worst ? ' 이 문턱은 위 오차보다 넓게 잡았습니다.'
        : thrLog < worst ? ' 이 문턱은 위 오차보다 좁습니다 — 판정이 오차 안에 들 수 있습니다.'
          : ' 이 문턱은 위 오차와 같은 폭입니다.';
    }
    return s;
  }

  window.DVFmt = {
    setCurrency: setCurrency, currency: currency,
    won: won, fmtPrice: fmtPrice, fmtMoney: fmtMoney, fmtPct: fmtPct, fmtX: fmtX,
    fmtSigned: fmtSigned, fmtMult: fmtMult, na: na, compactWon: compactWon,
    perShare: perShare, safeUrl: safeUrl,
    VERDICTS: VERDICTS, vIdx: vIdx, vPos: vPos, vTone: vTone,
    priceVsFair: priceVsFair, thresholdBounds: thresholdBounds, gapToPos: gapToPos,
    verdictLine: verdictLine, thresholdLine: thresholdLine
  };
})();
