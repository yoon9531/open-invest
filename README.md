# open-invest

토스증권 오픈API로 미국 주식을 매매하는 AI 자동매매 에이전트.

- 전략: 자산군 분산 추세. 주식·국채·금 ETF 5개(QQQ·SPY 각 30%, IEF·TLT·GLD 각 10%)에 비중을 배정하고 각 자산이 자기 이동평균 위에 있을 때만 보유(일봉 판단, 월 1회 안팎 점검)
- 원칙: 손실 폭 통제가 먼저, 전략 변경은 검증 기준을 모두 통과해야만 반영(위험 한도, 통과 기준, 실계좌 전환은 사람이 승인)
- 현재 단계: 1단계(백테스트) 통과(표본 외 1997~2025년 연 4.1%, 최대 낙폭 14.1%). 2단계(가상 계좌와 구동 프로그램) 구현 완료, 가상 운용 대기. 실제 돈은 아직 쓰지 않는다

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

## 가상 계좌 구동

실제 주문은 나가지 않는다. 장 마감 뒤 확정된 일봉으로 하루씩 처리하고, 주문은 다음 거래일 시가에 가상으로 체결한다. 백테스트와 같은 계좌 코드(`open_invest/broker/paper.py`)를 쓴다.

```bash
# 시세를 새로 받고 밀린 날을 모두 처리(처음 실행하면 가장 최근 거래일부터 계좌 시작)
.venv/bin/python -m open_invest.runner run --update
# 계속 켜 두기(30분마다 확인)
.venv/bin/python -m open_invest.runner run --update --loop --interval-min 30
# 자산, 보유 종목, 최근 거래와 사건
.venv/bin/python -m open_invest.runner status
# 낙폭 25% 정지 뒤 다시 시작(사유 필수, 사람만 실행)
.venv/bin/python -m open_invest.runner resume --reason "사유"
```

- 주요 옵션: `--strategy`(기본 `strategies/trend_basket.yaml`), `--initial-cash`(기본 10000달러), `--start 날짜`(과거부터 재생), `--state`(기본 `state/paper.db`)
- 상태는 `state/paper.db`(SQLite)에 하루 단위로 저장된다. 중간에 꺼져도 다시 켜면 마지막으로 처리한 날 다음부터 이어 간다. 같은 계좌로 두 개가 동시에 돌지 못하게 잠근다.
- `state/` 폴더도 저장소에 올라가지 않는다.
- 대시보드: `.venv/bin/python -m open_invest.runner dashboard --file dashboard.html`. HTML 한 장으로 만든다. 맨 위 요약은 큰 숫자 하나(현재 금액과 누적 수익률)와 네 칸(SPY 대비, 정지선까지 남은 낙폭, 주식 비중, 한도 상태)이고, 그 아래는 개요(수익률 비교선, 월별 수익률, 보유), 손실·위험(낙폭, 손실 원인), 매매(매매 로그, 주문 기록), 기록(사건), 전략(적용 중인 규칙 설명, 종목별 지금 조건, 과거 검증 결과, 담는 이유), 주간 리포트 여섯 탭이다. 전략 탭의 숫자는 전략 파일에서 읽어 만든다(`open_invest/runner/explain.py`). 과거 검증 결과는 `docs/research/validation/<전략>-v<버전>.yaml`에서 읽으며 비율만 적는다. 버전이 맞는 파일이 없으면 그 항목은 나오지 않는다. 아래 막대는 월별과 하루 단위를 바꿔 볼 수 있고 하루 단위는 수익률과 손익 금액 중에서 고른다. 고른 통화·기간·막대 단위·금액 표기는 브라우저에 기억된다. 주간 리포트의 결론이 주의나 조치 필요면 맨 위에 알림이 뜬다. 종목은 코드와 짧은 한글 이름 한 줄로 적고 줄을 누르면 상세가 펼쳐지며, 긴 기록은 최근 10건만 보이고 '더 보기'로 연다. 빨강(오름)·파랑(내림)은 손익 숫자에만 쓰고, 계좌 선은 보라, SPY는 회색, QQQ는 금색이다(비교선은 SPY와 QQQ 둘을 함께 보여 준다. 통과 기준의 비교 대상은 SPY 그대로다). 예약 실행이 매일 `paper-state` 브랜치의 `dashboard.html`을 갱신한다(내려받아 브라우저로 열기). 오른쪽 위 버튼으로 달러와 원화 표시를 바꿀 수 있다. 원화 금액은 만원 단위로 줄여 적는다. 원화로 볼 때 수익률과 비교선은 그날 환율로, 매매 손익과 보유 평가 손익은 사고판 날의 환율로 계산한다. 돈은 시작할 때 모두 달러로 바꿔 둔 것으로 보고, 원화 손익을 가격 변동과 환율 변동(주식 보유분, 달러 현금분)으로 나눠 보여 준다(환전 수수료 제외). 이를 위해 계좌 기간의 날짜별 원/달러 환율이 대시보드 파일에 들어간다. 종목의 이름, 짧은 한글 이름, 설명, 담는 이유는 `universe/names.csv`에서 읽는다.
- 주간 리포트: `.venv/bin/python -m open_invest.runner report --file reports/out`. 마지막 처리일이 든 주(월~금)의 성과, 거래, 한도 상태를 `weekly-<그 주 월요일>.md`로 만든다. 수익률은 비율로만 적고 금액은 넣지 않는다. 예약 실행이 매일 `paper-state` 브랜치의 `reports/`에 같은 주 파일을 덮어쓰므로, 금요일 장 마감분이 그 주의 최종본이다.
- 예약 실행용: `PY=.venv/bin/python scripts/paper_daily.sh`. 계좌 상태를 `paper-state` 브랜치의 `paper.sql`(글자 파일)에서 되살리고, 하루를 처리한 뒤 상태와 요약(`status.txt`)을 같은 브랜치에 올린다. 매번 새 환경에서 돌아도 이어진다. 가상 계좌 전용이며 실계좌 정보는 이 방식으로 올리지 않는다.
- 배당은 시세 자료의 과거 가격이 재조정됐을 때만 세후(15% 원천징수)로 현금에 반영한다. 실제 계좌와는 지급일과 금액이 조금 다를 수 있다.

## 주의

이 저장소의 내용은 투자 권유가 아니다. 수익은 보장되지 않으며 원금 손실이 날 수 있다.
