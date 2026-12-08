# 사용자 직접 수행 체크리스트

순서대로 진행하세요. 비밀값은 채팅창·구글시트·코드에 붙여넣지 말고 GitHub Secrets 또는 로컬 `.env` 에만 넣습니다.

## A. 바로 할 수 있는 것 (주문과 무관)
- [ ] 1. 새 체결 결과가 나오면 `data/historical_executions.csv` 에 추가하고 `data/dataset_meta.yaml` 의 날짜 갱신 (12/8 체결, 11/25 체결가 확인되면 입력)
- [ ] 2. 원본계좌 잔고(잔금·보유량·평단)를 확인할 때마다 `data/historical_balances.csv` 에 CONFIRMED 로 추가
- [ ] 3. 텔레그램 BotFather 에서 봇 생성 → 봇 토큰, 내 chat_id 확인

## B. GitHub (무료 운영)
- [ ] 4. GitHub 에 **Private** 저장소 생성 후 이 폴더 업로드 (원하시면 제가 만들어 드릴 수 있습니다)
- [ ] 5. Settings → Billing 에서 결제수단을 등록하지 않거나, 등록했다면 Actions 예산 0달러 확인
- [ ] 6. Settings → Secrets and variables → Actions 에 Secrets 등록: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, (선택) `GOOGLE_SHEET_ID`, `GOOGLE_SERVICE_ACCOUNT_JSON`
- [ ] 7. Variables 에 `ACCOUNT_TYPE=PAPER` 등록 (LIVE 는 마지막 단계에서)
- [ ] 8. Actions 탭에서 `tests` 와 `daily_prediction` 을 수동 실행 → 시세 수집·가설 리포트 확인 (`out/optimize_*.txt`)
- [ ] 9. `python -m src.main backtest` 결과(`out/backtest_result.json`) 검토

## C. Google Sheets (선택)
- [ ] 10. Google Cloud 콘솔에서 무료 프로젝트 생성 → Sheets API 사용 설정 → 서비스 계정 생성 → JSON 키 발급 (결제 등록 불필요)
- [ ] 11. 빈 스프레드시트를 만들고 서비스 계정 이메일에 편집 권한 공유 → 시트 ID 를 Secret 으로 등록

## D. 메리츠 Open API (실주문 전 필수, 이 순서 지키기)
- [ ] 12. openapi.imeritz.com 에서 Open API 신청, App Key/Secret 발급 (해외주식 권한 포함 여부 확인)
- [ ] 13. 명세 JSON 다운로드 → `docs/meritz_api_spec.json` 저장 → `python scripts/verify_meritz_spec.py` 실행 결과 공유 (제가 엔드포인트 설정을 채워 드릴 수 있습니다)
- [ ] 14. 메리츠 고객센터/Q&A 로 확인: ① 해외주식 LIMIT VWAP 일반·예약주문 지원 여부와 코드값 ② 1~4주 소량 가능 여부 ③ 예약주문 접수 시간 ④ `mac_address` 를 등록 PC와 대조하는지 ⑤-1 **LIMIT VWAP 체결가의 VWAP 산출 구간**(주문 시점 이후인지, 정규장 전체인지, 프리·애프터 포함 여부. 기록 체결가가 정규장 전체 VWAP 과 최대 5% 다름) ⑤ 해외 IP(GitHub Actions)·클라우드에서 호출 허용 여부 ⑥ 부분체결·미체결 처리
- [ ] 15. 조회 전용으로 먼저 테스트: 로컬 PC에서 `.env` 설정 후 `python -m src.main balance --account LIVE`
- [ ] 16. GitHub Actions 에서도 조회가 되는지 확인 (안 되면 Windows 작업 스케줄러 방식으로 전환)
- [ ] 17. 실계좌 수동 대사 1주일 이상 (예측 vs 실제 체결, 잔고 일치)

## E. 실주문 잠금 해제 (모든 검증 후, 사용자 판단)
- [ ] 18. `config/strategy.yaml` → `account_type: LIVE`, 실제 투자원금·한도·상단/중단 초기 수량을 실계좌 기준으로 설정 (원본계좌 11주 등 복사 금지)
- [ ] 19. `config/risk.yaml` → `dry_run: false`, `live_enabled: true`, `order_window_kst` 확인 후 `order_window_verified: true`, 처음에는 `max_daily_buy_usd` 를 작게
- [ ] 20. `config/meritz_endpoints.yaml` → 검증한 값 입력, `verified: true`
- [ ] 21. `state/LIVE_APPROVED` 파일 생성 (승인일자 기록)
- [ ] 22. GitHub Variables `LIVE_ENABLED=true`, Actions 에서 `daily_order` 를 mode=live 로 **수동** 실행 (예약 실행 자동 실주문은 별도 승인 후)
- [ ] 비상시: `python -m src.main stop` 또는 저장소에 `state/KILL_SWITCH` 파일 커밋
