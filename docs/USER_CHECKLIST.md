# 사용자가 직접 해야 하는 일 (본인 인증·계정·비밀번호가 필요한 것만)

나머지(설정 파일 작성, 명세 반영, 워크플로 설정, 데이터 입력, 자동 실행 켜기 등)는 Claude 가 합니다.
비밀값(App Key, 토큰)은 채팅에 붙여넣지 말고 GitHub Secrets 화면에만 입력하세요.

## 지금 할 수 있는 것 (약 15분)
1. **텔레그램 봇 만들기**: 텔레그램에서 @BotFather 에게 `/newbot` → 이름 입력 → 받은 토큰 복사. 만든 봇과의 대화창을 열어 `/start` 를 한 번 보냅니다. (chat_id 는 자동으로 찾습니다)
2. **GitHub Secret 등록**: https://github.com/yongjinchoe/privacy-auto/settings/secrets/actions/new 에서 Name `TELEGRAM_BOT_TOKEN`, Secret 에 1번 토큰을 넣고 저장합니다.
3. **메리츠 문의 보내기**: `docs/MERITZ_INQUIRY.md` 내용을 복사해 메리츠 Open API Q&A 에 붙여넣어 보내고, 답변이 오면 채팅에 붙여 주세요.

## 메리츠 API (본인 계좌 인증 필요)
4. **Open API 신청 및 App Key/Secret 발급**: https://openapi.imeritz.com 에서 신청 (해외주식 권한 포함). 그 다음 2번과 같은 화면에서 `MERITZ_APP_KEY`, `MERITZ_APP_SECRET`, `MERITZ_MAC_ADDRESS`(신청 시 등록한 PC 의 MAC, 12자리 대문자) 세 개를 등록합니다.
5. **명세 파일 전달**: 같은 사이트의 API 문서 화면에서 "전체 API 명세서" JSON(또는 Excel)을 내려받아 이 채팅에 첨부해 주세요. 해외주식 경로와 VWAP 코드는 제가 반영합니다.

## 마지막 (모든 검증 후)
6. **실주문 승인**: 제가 조회 테스트와 1주일 이상의 모의 대사 결과를 보여드린 뒤, 실주문을 켤지 이 채팅에서 결정해 주세요. 실계좌 투자원금·한도도 그때 알려 주시면 됩니다.

## 수시로 (선택)
- PRIVACY 구독이 끝나는 12/16 까지, 원본계좌 주문과 체결 화면을 채팅에 올려 주시면 데이터에 넣고 검증을 갱신합니다.
- 구글 시트는 선택 사항입니다. 없어도 `out/sheets/*.csv` 로 같은 내용이 저장됩니다.
