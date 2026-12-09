---
name: toss-openapi
description: 토스증권 오픈API로 시세 조회, 계좌 조회, 주문, 조건주문, 웹소켓 코드를 작성하거나 수정할 때 사용한다. 인증, 호출 한도, 주문 규칙, 데이터 특성, 흔한 오류를 요약한다.
---

# 토스증권 오픈API 요약

공식 문서 v1.2.32를 2026-12-08에 읽고 정리했다. 한도와 명세는 예고 없이 바뀔 수 있으므로, 코드를 쓰기 전에 원문을 다시 확인한다.

- 목차: https://developers.tossinvest.com/llms.txt
- 개요, 호출 한도, 오류, 웹소켓: https://openapi.tossinvest.com/openapi-docs/overview.md
- REST 명세: https://openapi.tossinvest.com/openapi-docs/latest/openapi.json
- 웹소켓 명세: https://openapi.tossinvest.com/openapi-docs/latest/asyncapi.json
- FAQ: https://openapi.tossinvest.com/openapi-docs/faq.md

## 기본

- REST 서버: `https://openapi.tossinvest.com`. 웹소켓: `wss://openapi-ws.tossinvest.com/ws/v1`.
- **모의투자 서버가 없다.** 모든 주문은 실주문이다.
- 키 발급: 토스증권 WTS 설정 > Open API에서 `client_id`, `client_secret` 발급.
- **허용 IP 등록 필수.** 미등록 IP는 403 `ip-not-allowed`. 고정 IP가 필요하다.

## 인증

- `POST /oauth2/token`, `application/x-www-form-urlencoded`, `grant_type=client_credentials`.
- 이후 모든 호출에 `Authorization: Bearer {access_token}`.
- 계좌, 자산, 주문, 조건주문은 `X-Tossinvest-Account: {accountSeq}` 헤더 추가. `accountSeq`는 `GET /api/v1/accounts`에서 얻는다.
- **토큰은 클라이언트당 1개만 유효하다.** 새로 발급하면 이전 토큰은 즉시 401 `token-revoked`. 프로세스가 여럿이어도 토큰 하나를 공유한다. 리프레시 토큰은 없으므로 만료 전에 재발급한다.

## 호출 한도(초당, 클라이언트 × 그룹)

| 그룹 | 한도 | 그룹 | 한도 |
|---|---|---|---|
| AUTH | 5 | MARKET_DATA | 15 |
| ACCOUNT | 1 | MARKET_DATA_CHART | 20 |
| ASSET | 5 | MARKET_INFO | 3 |
| STOCK | 5 | ORDER | 10 |
| STOCK_ALL | 1 | ORDER_HISTORY | 5 |
| TRANSACTION | 5 | ORDER_INFO | 6 (09:00~09:10 KST는 3) |
| CONDITIONAL_ORDER | 5 | CONDITIONAL_ORDER_HISTORY | 10 |

- 응답 헤더 `X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-RateLimit-Reset`으로 현재 한도를 확인한다.
- 429를 받으면 `Retry-After`만큼 기다린 뒤 지수 백오프와 지터를 적용한다.
- 짧은 시간에 소액 주문을 수백 건 반복하면 어뷰징으로 판단되어 매매가 제한된다.

## 시세

- `GET /api/v1/prices`: 현재가, 한 번에 여러 종목.
- `GET /api/v1/orderbook`, `GET /api/v1/trades`(최근 50건까지, 과거 페이지 없음).
- `GET /api/v1/candles`: `1m`, `1d`만. 최대 200개, 최신순 정렬, `before`로 과거 페이지.
  - 일봉은 기간 제한 없음. 1분봉은 미국 2021-12-01 이후.
  - 미국 일봉의 시가·고가·저가·종가는 정규장 기준. 거래량은 시간외 포함 종합 거래량.
  - 미국 일봉 `timestamp`는 거래일의 뉴욕 자정을 한국 시간으로 표기한 값이다.
  - **수정주가 주의**: 미국 종목은 기준가가 직전 종가와 5% 넘게 차이 날 때만 조정한다. 5% 이하 배당락은 반영되지 않는다. 수익률은 배당 제외 기준이 된다.
  - **상장폐지 종목은 조회할 수 없다**(404). 백테스트에 생존 편향이 남는다.
  - 미국 1분봉은 체결 없는 분의 봉이 없고, 이상 체결가를 걸러내지 않는다.
- 미국 시세는 일부 거래소 기준이며 전체 시장 최우선 호가(NBBO)가 아니다.
- `GET /api/v1/market-calendar/US`: 데이마켓, 프리, 정규, 애프터 4세션. 전일·당일·익일 정보. 시간은 한국 시간. 휴장이면 모두 null.
- `GET /api/v1/exchange-rate`: 원·달러 환율.

## 주문

- `POST /api/v1/orders`: 지정가(`LIMIT`), 시장가(`MARKET`). `quantity`와 `orderAmount` 중 하나만.
  - 소수점 수량은 미국 시장가 매도에만 허용. 소수점 매수는 금액 주문(`orderAmount`, 미국 시장가 전용)을 쓴다.
  - 금액 주문과 소수점 수량 주문은 정규장 시작부터 종료 1시간 전까지만 가능.
- **`clientOrderId`를 항상 붙인다.** 응답을 못 받았으면 10분 안에 같은 값, 같은 내용으로 재요청하면 처음 결과가 돌아온다. 내용이 다르면 422 `idempotency-key-conflict`, 처리 중이면 409 `request-in-progress`.
- 같은 종목에 반대 방향 미체결 주문이 있으면 409 `opposite-pending-order-exists`. 조건주문에는 적용되지 않는다.
- **달러 자동환전이 없다.** 달러가 부족하면 422 `insufficient-buying-power`.
- 주문 금액 1억 원 이상은 `confirmHighValueOrder: true`가 필요하다.
- 레버리지·인버스 ETF는 앱에서 사전 등록을 마쳐야 한다(422 `prerequisite-required`).
- 정정 `POST /api/v1/orders/{orderId}/modify`, 취소 `POST /api/v1/orders/{orderId}/cancel`.
- 조회 `GET /api/v1/orders?status=OPEN|CLOSED`. 주문 1건이 1행이며 분할 체결은 평균가로 합산된다. 건별 체결은 웹소켓 `personal:order`로만 받는다.
- 사전 확인: `GET /api/v1/buying-power`, `GET /api/v1/sellable-quantity`, `GET /api/v1/commissions`(`commissionRate`는 소수 비율).

## 조건주문

- `POST /api/v1/conditional-orders`. 타입은 `SINGLE`, `OCO`, `OTO`.
  - `OCO`: 두 조건 모두 매도. `first` 감시가 > 현재가 > `second` 감시가. 지정가만. 익절과 손절을 함께 걸 때 쓴다.
  - `OTO`: `first` 매수 체결 후 `second` 매도 감시 시작. 지정가만.
  - OCO와 OTO는 종목당 1개. SINGLE은 제한 없음.
- 미국 주식은 거래 가능한 모든 시간대에 발동한다.
- 수정은 기존 주문을 취소하고 새로 만드는 방식이라 `conditionalOrderId`가 바뀐다.

## 웹소켓

- 연결 시 `Authorization: Bearer` 헤더. 계정당 동시 연결 2개(초과 시 가장 오래된 연결 종료), 연결당 구독 100건, 선언 5회/초.
- 구독은 JSON 배열 하나가 전체 구독을 대체하는 방식이다.
- 채널: `trade:us`, `orderbook:us`, `personal:order`, `personal:conditional-order`.
- 180초 안에 클라이언트가 보낸 것이 없으면 끊긴다. 60초마다 `PING`을 보낸다.
- 시세 채널은 유실될 수 있다. 주문 채널은 연결 중에만 유실이 없다. **재연결 후에는 REST로 주문 상태를 재동기화한다.**
- 토큰이 만료되거나 재발급되면 `auth-revoked` 후 연결이 닫힌다.

## 이용 정책

API로 받은 정보는 본인 매매 목적에만 쓴다. 제3자 배포는 비상업적이라도 금지다. **시세 데이터를 저장소, PR, 공개 문서에 넣지 않는다.**

## 이 프로젝트의 규칙

- 실주문 코드는 기본이 모의 실행이다. 실주문은 명시적 설정과 주문 금액 상한이 있어야 나간다.
- 키와 토큰은 환경 변수로만 받고 로그에 남기지 않는다.
- 오류 문의에 대비해 응답의 `requestId`(`X-Request-Id`)를 로그에 남긴다.
- 연동을 시작할 때 확인할 것(아직 확인하지 않음): 토스의 환전 수수료와 환율 우대, 원화로 주문할 때 적용되는 환율을 확인하고, 비용 모델(`costs`)에 환전 비용을 넣을지 정한다. 넣는다면 통과 기준에 쓰는 비용이 바뀌므로 성윤님 승인을 받고 기존 전략을 다시 검증한다.
