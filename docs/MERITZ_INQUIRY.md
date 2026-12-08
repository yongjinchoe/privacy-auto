# 메리츠증권 Open API 문의문 (복사해서 붙여넣기용)

보낼 곳: https://openapi.imeritz.com/qna (Open API Q&A) 또는 고객센터 1588-3400

---

제목: 해외주식(미국) LIMIT VWAP 예약주문 API 사용 관련 문의

안녕하세요. Open API 로 미국 주식(SOXL) 예약주문을 자동화하려고 합니다. 아래 사항을 확인 부탁드립니다.

1. SOXL(NYSE Arca 상장)을 주문할 때 ovrs_exch_vndr_idno 와 시세 조회 mrkt_cls_code 에 어떤 값을 넣어야 하나요? (0066/AX 인지)
1-1. 예약주문(rsev_aspr_tpcd=8, Limit VWAP)의 oder_sta_date·oder_fin_date 는 미국 현지 날짜인가요, 한국 날짜인가요?
2. LIMIT VWAP 체결가의 VWAP 은 어떤 구간으로 계산되나요? (주문 접수 이후 ~ 장마감 / 정규장 전체 / 프리·애프터마켓 포함 여부)
3. LIMIT VWAP 주문의 최소 수량 제한이 있나요? 1~4주 소량 주문도 가능한가요?
4. 해외주식 예약주문을 API 로 접수할 수 있는 시간대(한국시간)와, 서머타임 적용 시 변동 여부를 알려주세요.
5. LIMIT VWAP 주문의 부분체결·미체결 잔량은 장마감 후 자동 취소되나요? 체결내역 조회 API 에서 부분체결은 어떻게 표시되나요?
6. 요청 헤더의 mac_address 는 사전에 등록한 PC 의 MAC 과 대조하나요? 실행할 때마다 MAC 이 바뀌는 클라우드 서버(예: GitHub Actions, 해외 데이터센터 IP)에서 호출해도 되나요? IP 등록이 필요한가요?
7. 해외주식 주문가능금액 조회 API 의 응답에서 실제 주문 가능한 USD 금액은 어느 필드인가요?
8. 주문 API 호출 후 응답을 받지 못한 경우(타임아웃), 접수 여부를 확인하는 권장 방법(조회 API)을 알려주세요.

감사합니다.
