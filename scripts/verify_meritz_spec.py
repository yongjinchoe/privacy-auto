"""공식 API 명세(JSON) 검사 도구.

사용법:
  1) https://openapi.imeritz.com/api-spec/download/json 에서 명세 파일을 내려받아 docs/meritz_api_spec.json 으로 저장
  2) python scripts/verify_meritz_spec.py docs/meritz_api_spec.json
해외주식 API 의 경로/TR/필드와 주문구분 코드 목록(VWAP 포함 여부)을 출력한다.
출력 결과를 사람이 확인한 뒤 config/meritz_endpoints.yaml 을 수정하고 verified: true 로 바꾼다.
"""
import json
import re
import sys


def walk(o, path=""):
    if isinstance(o, dict):
        for k, v in o.items():
            yield from walk(v, f"{path}/{k}")
    elif isinstance(o, list):
        for i, v in enumerate(o):
            yield from walk(v, f"{path}[{i}]")
    else:
        yield path, o


def main(p):
    spec = json.load(open(p, encoding="utf-8"))
    text = json.dumps(spec, ensure_ascii=False)
    print("== 'VWAP' 언급 위치 ==")
    for path, v in walk(spec):
        if isinstance(v, str) and re.search(r"VWAP|vwap|TWAP", v):
            print(path, "→", v[:300])
    print("\n== 해외 관련 경로 후보 ==")
    for m in sorted(set(re.findall(r'"(/[a-z0-9\-/]*(?:overseas|foreign|global|ovrs)[a-z0-9\-/]*)"', text))):
        print(m)
    print("\n== rsev / oder_cls / oder_cond 필드 ==")
    for path, v in walk(spec):
        if isinstance(v, str) and re.search(r"rsev_|oder_cls_code|oder_cond", v):
            print(path, "→", v[:200])


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "docs/meritz_api_spec.json")
