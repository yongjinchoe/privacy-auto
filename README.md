# PRIVACY AUTO (전략 버전 V16-H2)

라오어 무한매수법 PRIVACY 원본계좌의 **관측 주문·체결 데이터로 역산한 가설 로직**을 Python 결정론 엔진으로 구현한 SOXL 자동매매 시스템입니다.
비공개 원본 로직을 복제한 것이 아니며, 모든 공식은 `config/strategy.yaml` 에서 바꿀 수 있는 가설입니다.

> 기본 상태는 **DRY_RUN** 입니다. 실계좌 주문은 5중 잠금(설정 2개 + 승인 파일 + API 명세 검증 + 실행 인자)을 모두 풀어야만 가능하며, 현재 메리츠 해외주식 API 명세가 검증되지 않아 **실주문 경로는 코드 수준에서 차단**되어 있습니다.

## 1. 설치

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m pytest -q          # 62개 테스트
```

## 2. 계좌 분리

| 구분 | 용도 | 상태 저장 |
|---|---|---|
| REFERENCE | PRIVACY 원본계좌 관측 데이터 (`data/*.csv`) | 읽기 전용 |
| PAPER | 자체 알고리즘 가상계좌 | `state/account_PAPER.json` 등 |
| LIVE | 사용자 메리츠 실계좌 | 메리츠 API 조회값 + `state/` |

원본계좌의 주문 수량은 다른 계좌에 복사하지 않습니다. 각 계좌의 예수금·보유량으로 별도 산출합니다. 주문 객체에 계좌 구분이 붙어 있고, 다른 계좌 주문이 섞이면 리스크 검사에서 중단됩니다.

## 3. CLI 명령

```bash
python -m src.main predict  --account REFERENCE --date 2026-12-08   # 예상 주문 산출 (append-only 저장)
python -m src.main validate                                        # 가설 후보 비교 + 저장 예측 vs 실제
python -m src.main optimize                                        # 후보 비교 / walk-forward 리포트
python -m src.main backtest --start 2015-01-01                     # 시세 수집 후 전략 5종 비교 (인터넷 필요)
python -m src.main balance  --account PAPER
python -m src.main reconcile --account REFERENCE                   # 체결 재생 → 확인 잔고와 대사
python -m src.main dry-run  --account PAPER                        # 산출 + 리스크 검사 + 모의 제출(증권사 미호출)
python -m src.main paper --init-cash 14000 --init-qty 0            # 가상계좌 초기화
python -m src.main paper                                           # 가상계좌 주문 기록
python -m src.main paper-settle --date 2026-12-09 --scenario CONSERVATIVE   # 일봉으로 가상 체결 반영
python -m src.main live --confirm I-APPROVE-LIVE-ORDERS            # (잠금 해제 전에는 거부됨)
python -m src.main stop --reason "수동 중지"                        # Kill Switch
python -m src.main resume                                          # Kill Switch 해제
```

종료코드: 0 정상, 2 데이터·설정 누락으로 중단, 3 주문 접수 불명확, 4 대사 불일치, 1 기타 오류.

### 분석 스크립트
```bash
python scripts/qty_formula_search.py                              # 수량 공식 탐색 + leave-one-out 과적합 점검
python scripts/paper_replay.py 2026-11-11 2026-12-07 OPTIMISTIC   # PAPER 통합 실행(실제 CLI 경로, 임시 폴더)
python scripts/verify_meritz_spec.py docs/meritz_api_spec.json    # 메리츠 공식 명세 검사
```
GitHub Actions 의 `analysis` 워크플로(수동 실행)가 시세 수집·가설 검증·백테스트를 돌리고 결과를 `out/` 에 커밋합니다.

## 4. 데이터 규칙

- `data/historical_orders.csv`: 한국시간 낮 게시 주문 → 같은 날짜의 미국 거래일과 연결.
- `data/historical_executions.csv`: `price_status` = OBSERVED / APPROX(원문 "약") / UNKNOWN(미확인, 가격 비움).
- `data/historical_balances.csv`: `status` = CONFIRMED / ESTIMATED. 12/8 잔금 158.96 은 ESTIMATED.
- `data/dataset_meta.yaml`: 체결 기록이 어디까지 반영됐는지 표시합니다. 이 날짜 이후를 예측하려 하면 "전일 체결 미확인"으로 중단됩니다. **새 체결을 추가하면 이 날짜를 갱신**하세요.
- 예측 기록(`state/predictions.jsonl`)은 해시 체인으로 저장되어, 같은 날짜·계좌·버전의 예측을 다시 쓰거나 파일을 고치면 오류가 납니다.

## 5. 안전장치 (src/execution/risk_manager.py, order_manager.py)

DRY_RUN 기본, Kill Switch, 주문가능금액·보유수량·일일 매수한도·단일주문 한도, SOXL 외 차단, 휴장일 차단, 오래된 시세 차단, 호가단위 검사, 이상가격 차단, 계좌 혼입 차단, 중복 주문 차단(멱등성 키 + 제출 전 기록), 응답 유실 시 주문조회 후 판단(재주문 금지), LIMIT VWAP 외 주문유형 대체 금지(설정에서도 거부), 잔고 불일치·인증 실패·설정 오류·데이터 누락 시 중단.

## 6. 자동 실행 (GitHub Actions, Private repo)

| 워크플로 | 한국시간 | 내용 |
|---|---|---|
| daily_pipeline `fills` | 08:30 (화~토) · UTC 23:30 | 방금 끝난 미국장 체결내역 조회, PAPER 체결 반영, LIVE 잔고 스냅샷 |
| daily_pipeline `predict` | 12:30 (월~금) · UTC 03:30 | 주문 산출 (PAPER, LIVE 키 있으면 LIVE 예측) |
| daily_pipeline `submit` | 13:00 (월~금) · UTC 04:00 | 예약주문 제출. 잠금 해제 전에는 DRY_RUN |
| daily_pipeline `confirm` | 13:30 (월~금) · UTC 04:30 | 제출 기록 vs 증권사 예약주문 대조, 텔레그램 보고 |
| daily_pipeline `recheck` | 15:30 (월~금) · UTC 06:30 | 오류 재점검. 누락 시 중복방지 검사 후 재제출(실주문 잠금 해제 시에만) |
| daily_pipeline `submit_late` | 18:30 (월~금) · UTC 09:30 | 예비 제출. 13:00 제출이 증권사 거절/오류로 미접수일 때만 재제출 |
| tests | push 시 | 단위 테스트 |

예약 실행은 `config/automation.yaml` 의 `enabled: true` 일 때만 동작합니다(기본 꺼짐). 모두 `concurrency: privacy-auto-state` 로 직렬 실행되고, `state/` 는 실행 후 저장소에 커밋되어 러너가 초기화돼도 복원됩니다.
cron 은 UTC 로 설정하며 한국은 서머타임이 없어 한국시간이 고정됩니다. 미국 휴장일·서머타임(개장 KST 22:30/23:30)·조기폐장(13:00 ET)은 `src/scheduler.py` 가 NYSE 규칙으로 판정해 단계를 실행/생략합니다. GitHub 예약 실행이 크게 지연되면(주문 단계 90분 초과, 또는 미국 개장 60분 전 이후) 안전을 위해 생략하고 텔레그램으로 알립니다.

투자금: LIVE 는 계좌 전체 금액(주문가능 USD + 보유수량×전일종가, 매일 재계산). 하루 최대 매수는 PRIVACY 룰(원금×17.25%)을 상한으로 하고, 회복모드 매수금액은 PRIVACY 관측값(원금 10,000 당 180 USD)을 계좌 규모에 비례 적용합니다. 어떤 경우에도 주문가능금액을 넘지 않습니다.

## 7. Google Sheets / Telegram

- 시트: `GOOGLE_SHEET_ID`, `GOOGLE_SERVICE_ACCOUNT_JSON` 이 있으면 DASHBOARD/ORDERS/EXECUTIONS/VALIDATION/LOT_LEDGER/MARKET_DATA/CONFIG/ERROR_LOG 탭에 기록. 없으면 `out/sheets/*.csv` 로 동일 구조 기록(시트 없이도 주문 산출 가능).
- 텔레그램: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` 없으면 콘솔 출력. 모의/실제 주문 상태를 메시지에 구분 표기.

## 8. 메리츠 API 명세 검증 절차 (실주문 전 필수)

1. https://openapi.imeritz.com/api-spec/download/json 에서 명세를 받아 `docs/meritz_api_spec.json` 으로 저장
2. `python scripts/verify_meritz_spec.py docs/meritz_api_spec.json` → 해외주식 경로·필드·VWAP 코드 출력
3. `config/meritz_endpoints.yaml` 의 경로·TR·코드값을 채우고 `verified: true`, 각 코드 `verified: true`
4. 조회 API부터 실제 호출로 확인(`balance --account LIVE`)

자세한 검증 결과와 미해결 사항은 `docs/REPORT.md` 를 보세요.
