"""설정 로드 및 검증. 설정 이상 시 ConfigError → 주문 중단."""
from __future__ import annotations

from pathlib import Path

import yaml

from src.core.money import D

ROOT = Path(__file__).resolve().parents[2]
VALID_ACCOUNTS = {"REFERENCE", "PAPER", "LIVE"}
VALID_MODES = {"NORMAL", "LOW_CASH", "DEPLETED", "RECOVERY"}


class ConfigError(Exception):
    pass


def _load(path: Path) -> dict:
    if not path.exists():
        raise ConfigError(f"설정 파일 없음: {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"YAML 파싱 실패: {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"설정 형식 오류: {path}")
    return data


def load_strategy(path: Path | None = None) -> dict:
    cfg = _load(path or ROOT / "config" / "strategy.yaml")
    validate_strategy(cfg)
    return cfg


def load_risk(path: Path | None = None) -> dict:
    cfg = _load(path or ROOT / "config" / "risk.yaml")
    validate_risk(cfg)
    return cfg


def load_endpoints(path: Path | None = None) -> dict:
    return _load(path or ROOT / "config" / "meritz_endpoints.yaml")


def validate_strategy(cfg: dict) -> None:
    for key in ("strategy_version", "symbol", "account_type", "mode", "capital", "normal", "recovery"):
        if key not in cfg:
            raise ConfigError(f"strategy.yaml 필수 항목 누락: {key}")
    if cfg["symbol"] != "SOXL":
        raise ConfigError("SOXL 외 종목은 지원하지 않음")
    if cfg["account_type"] not in VALID_ACCOUNTS:
        raise ConfigError(f"account_type 오류: {cfg['account_type']}")
    mode = cfg["mode"]
    if mode.get("selection") not in {"MANUAL", "SUGGEST", "AUTO"}:
        raise ConfigError("mode.selection 오류")
    if mode.get("manual_mode") not in VALID_MODES:
        raise ConfigError("mode.manual_mode 오류")
    try:
        if D(cfg["capital"]["principal_usd"]) <= 0:
            raise ConfigError("principal_usd 는 양수")
        for k in ("buy_spread_pct", "sell_spread_pct", "buy_budget_usd", "upper_decay_factor"):
            v = D(cfg["recovery"][k])
            if v <= 0:
                raise ConfigError(f"recovery.{k} 는 양수")
        if not (D("0.9") < D(cfg["recovery"]["upper_decay_factor"]) <= 1):
            raise ConfigError("upper_decay_factor 범위 오류(0.9~1)")
    except (KeyError, ValueError) as exc:
        raise ConfigError(f"설정 값 오류: {exc}") from exc


def validate_risk(cfg: dict) -> None:
    required = ("dry_run", "live_enabled", "allowed_symbols", "max_daily_buy_usd", "max_order_qty",
                "order_type", "allow_order_type_fallback", "kill_switch_file")
    for key in required:
        if key not in cfg:
            raise ConfigError(f"risk.yaml 필수 항목 누락: {key}")
    if cfg["order_type"] != "LIMIT_VWAP":
        raise ConfigError("주문유형은 LIMIT_VWAP 만 허용")
    if cfg["allow_order_type_fallback"]:
        raise ConfigError("주문유형 대체(fallback)는 허용되지 않음")
    if cfg["allowed_symbols"] != ["SOXL"]:
        raise ConfigError("allowed_symbols 는 [SOXL] 이어야 함")
