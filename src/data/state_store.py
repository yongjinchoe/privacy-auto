"""영속 상태 저장소. GitHub Actions 러너가 초기화돼도 복원 가능하도록 state/ 를 저장소에 커밋하거나
Google Sheets 에 미러링한다. 예측 기록은 append-only + 해시 체인으로 사후 수정 탐지."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path


class TamperError(Exception):
    pass


class StateStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    # 일반 JSON 상태 (원자적 쓰기)
    def read(self, name: str, default=None):
        p = self.root / f"{name}.json"
        if not p.exists():
            return default
        return json.loads(p.read_text(encoding="utf-8"))

    def write(self, name: str, data) -> None:
        p = self.root / f"{name}.json"
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        tmp.replace(p)

    # append-only 예측 로그
    def _log_path(self, name):
        return self.root / f"{name}.jsonl"

    def append_record(self, name: str, record: dict, unique_key: str | None = None) -> dict:
        records = self.read_records(name, verify=True)
        if unique_key is not None and any(r["key"] == unique_key for r in records):
            raise TamperError(f"이미 저장된 예측은 수정할 수 없음: {unique_key}")
        prev_hash = records[-1]["hash"] if records else "GENESIS"
        body = {"key": unique_key, "saved_at": datetime.now(timezone.utc).isoformat(), "data": record,
                "prev_hash": prev_hash}
        body["hash"] = hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()
        with self._log_path(name).open("a", encoding="utf-8") as f:
            f.write(json.dumps(body, ensure_ascii=False, default=str) + "\n")
        return body

    def read_records(self, name: str, verify: bool = True) -> list[dict]:
        p = self._log_path(name)
        if not p.exists():
            return []
        out, prev = [], "GENESIS"
        for line in p.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            if verify:
                h = rec.get("hash")
                check = {k: v for k, v in rec.items() if k != "hash"}
                calc = hashlib.sha256(json.dumps(check, sort_keys=True, default=str).encode()).hexdigest()
                if h != calc or rec.get("prev_hash") != prev:
                    raise TamperError(f"예측 기록 변조 감지: {rec.get('key')}")
                prev = h
            out.append(rec)
        return out
