# open-invest

토스증권 오픈API로 미국 주식을 매매하는 AI 자동매매 에이전트.

- 전략: 자산군 분산 추세. 주식·국채·금 ETF 6개에 같은 비중을 배정하고 각 자산이 자기 이동평균 위에 있을 때만 보유(일봉 판단, 월 1회 안팎 점검)
- 원칙: 손실 폭 통제가 먼저, 전략 변경은 검증 기준을 모두 통과해야만 반영(위험 한도, 통과 기준, 실계좌 전환은 사람이 승인)
- 현재 단계: 1단계(백테스트) 통과. 표본 외 1997~2025년 연 4.1%, 최대 낙폭 14.1%. 다음은 2단계(가상 계좌). 실제 돈은 아직 쓰지 않는다

## 문서

- [설계 문서](docs/design/2026-12-08-auto-trading-agent-design.md)
- 그림: [전체 구조](docs/design/diagrams/system-architecture.html), [개선과 반영 흐름](docs/design/diagrams/improvement-loop.html) (내려받아 브라우저로 열기)
- [개념 정리](docs/concepts/README.md)
- [검증 방식](docs/concepts/03-validation.md#이-프로젝트의-검증-절차)
- [시험 기록부](docs/research/trial-ledger.md): 지금까지 돌린 검증과 결과
- [외부 자료 검토](docs/research/external-skills-review.md): 참고한 외부 스킬 저장소와 반영할 항목
- 작업 절차는 `.claude/skills/`의 프로젝트 스킬에 있다(검증, 전략 제안, 진단, 리서치, 실거래 안전, 대조, 운영, 리포트).

## 실행

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest -q

# 엔진 점검용 합성 데이터(성과 근거 아님)
.venv/bin/python -m open_invest.backtest.run --synthetic

# 실제 일봉 받기(Yahoo Finance, 백테스트용) → data/daily/종목.csv
.venv/bin/python scripts/download_daily.py --universe universe/us_large.txt
.venv/bin/python -m open_invest.backtest.run --data data/daily --baseline-ref main --robustness
```

`data/` 폴더는 저장소에 올라가지 않는다. 국면 판정에 쓰는 `SPY.csv`는 반드시 있어야 한다.

## 주의

이 저장소의 내용은 투자 권유가 아니다. 수익은 보장되지 않으며 원금 손실이 날 수 있다.
