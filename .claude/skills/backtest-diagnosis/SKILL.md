---
name: backtest-diagnosis
description: 전략이 통과 기준에 미달했거나 기대보다 성과가 낮을 때, 원인을 찾기 위해 사용한다. 개선 방향을 정하기 전에, 그리고 PR의 "관찰된 문제"를 쓰기 전에 읽는다.
---

# 백테스트 진단

미달한 전략을 보면 바로 파라미터를 바꾸고 싶어진다. 그 전에 무엇이 문제인지 수치로 확인한다. 진단은 원인을 찾는 일이고, 진단에 쓴 구간에서 고친 결과를 다시 재는 것은 과최적화로 이어진다는 점을 기억한다.

## 진단용 실행

전체 기간을 한 번에 돌려 거래 기록과 사건 기록을 얻는다(워크포워드 리포트는 요약만 준다).

```python
from collections import Counter
from open_invest.data.bars import load_csv_dir
from open_invest.strategy.registry import load_spec
from open_invest.backtest.engine import run_backtest
from open_invest.backtest.metrics import summarize

panel = load_csv_dir("data/daily")
panel = panel.truncate(panel.dates[-253])          # 최종 확인 기간 제외
spec = load_spec("strategies/trend_momentum.yaml")
r = run_backtest(panel, spec.build(), costs=spec.costs, limits=spec.limits, start="2009-01-05")
print(summarize(r.equity, r.trades, r.traded_notional, r.exposure))
print(Counter(t.reason for t in r.trades), Counter(e for _, e in r.events))
```

이 수치는 진단용이다. 성과로 인용하지 않는다.

## 점검 순서

**1. 자금이 일하고 있는가**
- 평균 노출도와 분포(`r.exposure.quantile([.1, .5, .9])`).
- 노출도가 낮으면 수익률이 낮은 것은 전략의 신호 문제가 아니라 크기 문제다. 낮은 원인을 가른다: 건당 위험이 작아서인가, 보유 종목 수 상한인가, 국면 필터가 오래 꺼져 있어서인가, 한도가 막아서인가.
- 투자되어 있어야 할 전략인데 평균 노출도가 50% 미만이면 구조를 다시 본다.

**2. 어떻게 빠져나오는가**
- 청산 사유별 건수와 사유별 평균 손익(`stop`, `trend_exit`, `rank_exit`, `risk_warn_halve`, `risk_halt`).
- 손절 비중이 크고 손절 직후 가격이 회복되는 일이 잦으면 손절이 너무 가깝다.
- 보유 기간 분포. 수익 거래와 손실 거래의 평균 보유 기간을 비교한다. 손실 거래를 더 오래 들고 있으면 청산 규칙이 늦다.

**3. 거래 1건의 질**
- 승률, 손익비, 기대값. 기대값을 왕복 비용과 비교한다. 비용의 2배가 안 되면 빈도를 유지할 가치가 없다.
- R 배수 분포: 손익 ÷ (진입가 − 처음 손절가) × 수량. 1R을 넘는 손실이 많으면 갭에 당하고 있다.
- 수익이 소수 거래에 몰려 있는가. 상위 5%의 거래를 빼면 어떻게 되는가.

**4. 언제 벌고 언제 잃는가**
- 연도별 수익률을 SPY와 나란히. 강세장에서 뒤지는가, 하락장에서 지키는가.
- 국면별: 국면 필터가 켜진 날과 꺼진 날, 변동성이 높은 시기와 낮은 시기.
- 한두 해가 전체 수익을 만들었다면 그 전략은 그 해의 우연에 기대고 있다.

**5. 한도가 무엇을 하고 있는가**
- 낙폭 경고, 정지, 일일 손실 한도의 발동 횟수와 시점.
- 정지가 성과를 떠받치고 있다면(정지 덕에 큰 하락을 피한 것이 수익의 대부분이라면) 전략 자체는 약하다.

**6. 종목과 집중**
- 종목별 누적 손익. 소수 종목이 수익 대부분을 냈는가.
- 동시에 들고 있던 종목들이 같은 섹터였는가.

**7. 비용**
- 회전율과 총 비용(거래 금액 × 편도 비용률). 비용 전 수익과 비용 후 수익의 차이.

## 결과를 쓰는 법

원인을 한 문장씩, 수치와 함께 쓴다. 예: "자금의 평균 35%만 투자되어 있었다. 건당 위험 0.75%에 손절 거리가 ATR 3배라 종목당 비중이 약 7%이고 보유 상한이 5종목이기 때문이다."

원인이 여럿이면 영향이 큰 순서로 적고, 어느 것이 구조 문제이고 어느 것이 파라미터 문제인지 구분한다. 구조 문제는 파라미터 조정으로 풀지 않는다.

## 주의

- 진단에서 본 구간은 이미 본 구간이다. 그 관찰로 만든 변경은 `docs/research/trial-ledger.md`에 가설로 적고 한 번만 검증한다.
- 거래가 20건 미만인 구분(특정 종목, 특정 사유)에서는 결론을 내리지 않는다.
