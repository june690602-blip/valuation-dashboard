# ADR — 설계 결정 기록 (Architecture Decision Records)

"왜 이렇게 만들었나"를 남기는 짧은 기록입니다. 코드에는 결과만 남고 이유는 사라지기 때문에,
중요한 설계 선택마다 **맥락 → 결정 → 근거 → 검토한 대안 → 한계**를 한 장으로 정리합니다.

규칙:

- 결정 하나당 파일 하나, 번호 순서대로. 한 번 채택된 ADR은 수정하지 않고,
  뒤집을 때는 새 ADR을 만들어 이전 것을 "대체됨"으로 표시합니다.
- 논의는 GitHub 이슈에서 하고, 결론이 나면 여기로 옮긴 뒤 이슈를 닫습니다.

| 번호 | 제목 | 상태 |
|---|---|---|
| [0001](0001-fair-value-simple-average.md) | 적정가 종합은 동일가중 산술평균으로 한다 | 대체됨 (→ 0003) |
| [0002](0002-backtest-statistics.md) | 백테스트 통계는 비중복 표본과 순위상관으로 계산한다 | 채택됨 |
| [0003](0003-fair-value-weighted-average.md) | 적정가 종합은 가격 설명력 순위 기반 가중평균으로 한다 | 대체됨 (→ 0006) |
| [0004](0004-backtest-reconstructable-composite.md) | 백테스트 신호는 복원 가능한 ②+③ 가중 종합으로 한다 | 채택됨 |
| [0005](0005-peer-ranking-weights.md) | 업종 내 종합 순위는 가치 60 · 수익성 40 백분위 가중으로 한다 | 채택됨 |
| [0006](0006-fundamental-verdict-consensus-alongside.md) | 판정은 펀더멘털 3방법으로 내고, 컨센서스 반영값은 나란히 병기한다 | 채택됨 |
| [0007](0007-book-quality-gate-for-rim.md) | RIM 적용 여부는 PBR이 아니라 '장부가가 작아진 흔적'으로 가른다 | 채택됨 |
| [0008](0008-backtest-observation-not-statistics.md) | 백테스트 탭은 통계를 주장하지 않고 과거 신호를 관찰만 한다 | 대체됨 (→ 0009) |
| [0009](0009-backtest-tab-indefinitely-deferred.md) | 백테스트 탭을 무기한 보류한다 (코드는 남긴다) | 채택됨 |
| [0010](0010-book-rejected-gate-for-rim.md) | 시장이 장부가를 오래 거부했으면 RIM을 쓰지 않는다 (0007의 대칭) | 채택됨 |
| [0012](0012-historical-band-measures-multiple-not-price.md) | ②는 '배수를 재는 밴드'일 때만 판정에 쓴다 | 채택됨 |
| [0011](0011-peer-size-window-and-no-fallback.md) | ①은 규모 비교가능 피어(1/5~5배)만 쓰고 부족하면 제외한다 | 채택됨 |
| [0013](0013-peer-selection-by-size-proximity.md) | 피어 후보를 '업종 시총 상위 N'이 아니라 '업종 내 시총 인접 N'으로 뽑는다 | 채택됨 |
| [0014](0014-relative-value-by-regression.md) | ①을 피어 중앙값이 아니라 업종·규모·수익성 회귀로 낸다 | 채택됨 |
| [0015](0015-normalized-earnings-axis.md) | 정규화 이익(장기 평균)을 판정의 네 번째 축으로 더한다 | 채택됨 (창 5년 한계는 [0025]가 대체) |
| [0016](0016-no-dcf-epv-instead.md) | DCF를 짓지 않는다 — EPV가 더 넓고, 축을 늘리기 전에 할 것이 있다 | 채택됨 |
| [0017](0017-estimation-error-and-margin-of-safety.md) | 추정 오차와 안전마진을 화면에 낸다 (판정 문턱은 그대로) | 일부 대체됨 (문턱 → 0042) |
| [0018](0018-declare-what-the-verdict-rests-on.md) | 이 판정이 무엇에 기대는지 화면에 밝힌다 | 채택됨 |
| [0019](0019-client-math-parity-by-executing-the-browser-code.md) | 이식된 수식은 한 파일에 모으고, 브라우저가 받는 그 파일을 실행해 대조한다 | 채택됨 |
| [0020](0020-one-ruler-for-multiples-on-screen.md) | 화면의 배수는 공시값 한 벌로 재고, 자가 다르면 비교하지 않는다 | 채택됨 |
| [0021](0021-size-term-spline.md) | 적정 배수의 규모 항을 직선 하나가 아니라 마디 있는 스플라인으로 낸다 | 채택됨 |
| [0022](0022-confidence-counts-effective-axes.md) | 신뢰도는 방법의 개수가 아니라 실질 축 수로 상한을 씌운다 | 채택됨 |
| [0023](0023-no-epv-earnings-axes-overlap.md) | EPV를 짓지 않는다 — 두 시장 모두 이익 기반 축과 겹쳤다 | 채택됨 (결정 1은 [0024]가 대체) |
| [0024](0024-independence-is-not-a-correlation-ceiling.md) | 축의 독립성은 상관 상한으로 재지 않는다 — 재려던 해악을 ADR-0022가 이미 값 매긴다 | 채택됨 |
| [0025](0025-normalize-window-eight-years.md) | 정규화 이익의 창을 8년으로 — 5년으로 둔 이유가 사실이 아니었다 | 채택됨 |
| [0026](0026-band-window-is-a-decision-not-a-default.md) | ② 역사적 밴드의 창을 명시적으로 7년으로 — 창은 결정이지 기본 인자가 아니다 | 채택됨 |
| [0027](0027-ca-bundle-for-non-ascii-paths.md) | 인증서를 ASCII 경로로 비춰 둔다 — 한글 폴더에서 시세가 통째로 죽는 것을 막는다 | 채택됨 |
| [0028](0028-backtest-the-verdict-has-predictive-power.md) | 판정은 예측력이 있다 — 다만 ②는 아무것도 하지 않았다 | 채택됨 (보완 → 0029 · 0030 · 0033 · **0056: 그 예측력은 1/PBR로 설명된다**) |
| [0029](0029-one-year-was-the-wrong-ruler.md) | 1년은 이 도구의 주장에 맞는 자가 아니었다 — 축들은 3~5년에서 살아난다 | 채택됨 (5년 표 정정 → 0056) |
| [0030](0030-us-does-not-replicate.md) | 미국에서는 재현되지 않는다 — 두 시장에서 살아남은 것은 부정 결과 둘뿐 | 채택됨 |
| [0031](0031-us-fails-in-both-regimes-and-the-band-rule-fires.md) | 미국은 두 국면 모두에서 안 된다 — 그리고 ②를 빼라는 규칙이 처음으로 발동했다 | 채택됨 |
| [0032](0032-complementarity-gate-was-inverted.md) | 상보성 관문(≥50%)을 폐기한다 — 지표가 뒤집혀 있었고 두 시장 모두 답을 반대로 냈다 | 채택됨 |
| [0033](0033-unadjusted-splits-broke-mean-statistics.md) | 조정 누락 주가가 평균 통계만 무너뜨렸다 — 순위 통계는 멀쩡했다 | 채택됨 |
| [0034](0034-fscore-predicts-but-failed-its-own-gate.md) | F-Score는 예측력이 있는데 자기 관문을 통과하지 못했다 — 무기한 보류 | 채택됨 |
| [0035](0035-drop-historical-band-from-the-verdict.md) | ② 역사적 밴드를 판정에서 뺀다 — 그리고 신뢰도 배지가 함께 무너지는 것을 발견했다 | 채택됨 |
| [0036](0036-confidence-cap-measured-as-independence-fraction.md) | 신뢰도 상한을 절대 축 수가 아니라 독립분으로 잰다 — 문턱이 단위를 잃었다 | 채택됨 |
| [0037](0037-the-panel-is-reproducible-the-inputs-were-not.md) | 패널은 재현된다 — 재현되지 않은 것은 입력이었다 (ADR-0035 정정) | 채택됨 |
| [0039](0039-rim-persistence-from-literature.md) | ③ 지속계수를 문헌에서 못 박는다 (0.21/0.62/1.00) — 그리고 판정의 자를 결과 뒤에 바꿨다 | 채택됨 |
| [0040](0040-close-the-open-top-roe-bucket.md) | ROE 최상위 칸이 열려 있던 것을 25%에서 닫는다 — 이익이 세 배가 돼도 배수가 안 움직였다 | 채택됨 |
| [0038](0038-street-targets-are-not-an-answer-key.md) | 증권가 목표주가는 답안지가 아니다 — ④의 타깃 배수는 지금 판단할 수 없다 (3단계를 접는다) | 채택됨 |
| [0041](0041-weight-width-is-measured-per-stock.md) | 가중치 폭은 종목마다 잰다 — 인계문의 두 탐침은 자기가 말하는 순위를 어겼다 | 채택됨 |
| [0042](0042-verdict-thresholds-what-passed-was-selectivity.md) | 판정을 3등급으로 넓힌다 — 다만 이긴 것은 '오차 문턱'이 아니라 '극단을 좁게 잡은 것'이었다 | 채택됨 |
| [0043](0043-the-confidence-badge-did-not-do-what-it-claimed.md) | 신뢰도 배지를 뗀다 — 등급이 주장하는 것을 하지 못했다 (한국 '높음' 0건 · 미국 100% '낮음') | 채택됨 |
| [0044](0044-the-regression-sector-label-must-be-the-exchange-one.md) | 회귀에 넣는 업종 라벨은 거래소 분류여야 한다 — AI가 지은 이름이 전부 '기타'로 떨어지고 있었다 | 채택됨 |
| [0045](0045-parallelize-the-load-path.md) | 로드 경로를 병렬로 묶는다 — 계산은 0.04초였고 나머지는 줄을 서 있었다 | 채택됨 |
| [0048](0048-warm-the-showcase-on-boot-not-a-disk.md) | 첫 12초는 서버가 낸다 — 디스크를 붙이는 대신 기동 직후 예열한다 | 채택됨 |
| [0049](0049-the-build-must-not-destroy-what-it-could-not-rebuild.md) | 빌드는 다시 만들지 못한 것을 파괴하면 안 된다 — 초록불이 KR 계수를 지웠다 | 채택됨 |
| [0050](0050-a-thin-build-must-not-replace-a-thick-one.md) | 얇은 빌드가 두꺼운 빌드를 덮어쓰면 안 된다 — 그리고 기둥은 per·pbr이었다 | 채택됨 |
| [0051](0051-ci-had-no-memory.md) | 요동친 게 아니라 CI에 기억이 없었다 — 계수 빌드에 캐시를 붙인다 | 채택됨 |
| [0052](0052-bound-the-wait-and-leave-a-trace.md) | 방문자의 대기를 묶고 흔적을 남긴다 — 50초를 재현하지 못했기 때문이다 | 채택됨 |
| [0053](0053-most-verdicts-are-neutral-by-design.md) | 대부분이 '적정 수준'인 것은 설계다 — 다만 미국은 한국의 자를 쓰고 있다 | 채택됨 |
| [0047](0047-the-pipeline-cache-did-not-hold-a-lock.md) | 파이프라인 캐시가 호출 중에 락을 잡지 않았다 — 그리고 AI 버튼은 한 번도 적중한 적이 없었다 | 채택됨 |
| [0046](0046-the-peer-loop-was-the-last-queue.md) | 피어 보정 루프가 마지막 줄이었다 — 웜에서 0.01초, 콜드에서 3.60초 | 채택됨 |
| [0054](0054-the-threshold-is-not-the-thing-to-move.md) | 문턱은 옮길 자리가 아니었다 — 좁히면 두 시장 모두 나빠지고, 미국은 가운데가 문제다 | 채택됨 |
| [0055](0055-the-budget-goes-to-whoever-has-no-backup.md) | 야후 예산은 받쳐 줄 것이 없는 쪽에 먼저 준다 — 진단 셋이 전부 틀렸었다 | 채택됨 |
| [0057](0057-numerator-and-denominator-look-at-the-same-side.md) | 분자와 분모는 같은 쪽을 본다 — 한국 순이익은 지배주주 몫, 주당 분모는 전 클래스 주식수 | 채택됨 |
| [0056](0056-the-predictive-power-was-price-to-book.md) | 판정의 예측력은 1/PBR의 것이었다 — 그리고 '5년에서 무너진다'는 자의 인공물이었다 (ADR-0028·0029 보완·정정) | 채택됨 |
| [0058](0058-the-free-plan-and-what-it-needed.md) | 서버를 무료 요금제로 옮긴다 — 막던 것은 CPU가 아니라 인증서 목록이었다 | 채택됨 |
| [0059](0059-notice-when-a-source-moves.md) | 바깥 자료가 끊기면 스스로 옮겨 가고, 못 옮기면 고쳐 놓는다 | 채택됨 |
| [0060](0060-a-second-company-for-us-metrics.md) | 미국 종목 지표에 두 번째 회사를 붙인다 — 야후가 운영 서버만 막는다 | 채택됨 |
