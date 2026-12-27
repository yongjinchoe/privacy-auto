"""시세 수집 및 지표 계산.

수집원: yfinance(무료, 키 불필요) → data/market/SOXL_daily.csv 캐시. 메리츠 API 검증 후 메리츠 일봉/분봉으로 교체 가능.
주의: Yahoo 'Close' 는 분할 반영(split-adjusted) 가격. 백테스트는 분할조정 가격끼리만 비교하고,
     실제 주문가격(관측 데이터)과 분할 이전 조정가격을 혼용하지 않는다. (SOXL 2021-03-02 15:1 분할)
"""
from __future__ import annotations

from datetime import date, datetime, timezone
import os
from pathlib import Path

import numpy as np
import pandas as pd

from src.core.config import ROOT

CACHE = ROOT / "data" / "market"


class MarketDataError(Exception):
    pass


def fetch_daily(symbol="SOXL", start="2015-01-01", cache_dir: Path = CACHE, refresh=True) -> pd.DataFrame:
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / f"{symbol}_daily.csv"
    if refresh:
        try:
            import yfinance as yf
            df = yf.download(symbol, start=start, auto_adjust=False, progress=False, actions=True)
            if df is None or df.empty:
                raise MarketDataError("빈 응답")
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = [c[0] for c in df.columns]
            df = df.rename(columns=str.lower).rename(columns={"adj close": "adj_close", "stock splits": "splits"})
            df.index = pd.to_datetime(df.index).date
            df.index.name = "date"
            df = _fill_missing_close(yf, symbol, df)
            df.to_csv(path)
        except Exception as exc:
            if not path.exists():
                raise MarketDataError(f"시세 수집 실패 및 캐시 없음: {exc}") from exc
    if not path.exists():
        raise MarketDataError(f"캐시 없음: {path}")
    df = pd.read_csv(path, parse_dates=["date"]).set_index("date")
    df.index = df.index.date
    return df


def fetch_intraday_vwap(symbol="SOXL", period="7d") -> pd.Series:
    """정규장 1분봉 VWAP (yfinance 1분봉은 최근 약 7~30일만 제공)."""
    import yfinance as yf
    df = yf.download(symbol, period=period, interval="1m", auto_adjust=False, progress=False, prepost=False)
    if df is None or df.empty:
        raise MarketDataError("분봉 없음")
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [c[0] for c in df.columns]
    df = df.tz_convert("America/New_York")
    tp = (df["High"] + df["Low"] + df["Close"]) / 3
    g = pd.DataFrame({"pv": tp * df["Volume"], "v": df["Volume"]}).groupby(df.index.date).sum()
    return (g["pv"] / g["v"]).rename("vwap_1m")


def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    c, h, l = out["close"], out["high"], out["low"]
    prev = c.shift(1)
    tr = pd.concat([h - l, (h - prev).abs(), (l - prev).abs()], axis=1).max(axis=1)
    out["atr14"] = tr.rolling(14).mean()
    ret = c.pct_change()
    out["ret1"] = ret
    for n in (5, 10, 20):
        out[f"vol{n}"] = ret.rolling(n).std() * np.sqrt(252)
    out["ma5"], out["ma20"], out["ma60"] = c.rolling(5).mean(), c.rolling(20).mean(), c.rolling(60).mean()
    delta = c.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    out["rsi14"] = 100 - 100 / (1 + gain / loss)
    out["vwap_proxy"] = (h + l + c) / 3          # 분봉 없을 때의 대용치 (확정 체결가로 사용 금지)
    out["weekday"] = [d.weekday() for d in out.index]
    return out


def _fill_missing_close(yf, symbol, df: pd.DataFrame) -> pd.DataFrame:
    """yf.download 가 최근 거래일 종가를 비워 주는 경우(2026-12-15 관측) Ticker.history 로 보충."""
    if "close" not in df.columns or not df["close"].isna().any():
        return df
    try:
        h = yf.Ticker(symbol).history(period="1mo", auto_adjust=False)
        h.index = pd.to_datetime(h.index).date
        for d in df.index[df["close"].isna()]:
            if d in h.index and h.loc[d, "Close"] == h.loc[d, "Close"]:
                df.loc[d, "close"] = float(h.loc[d, "Close"])
                if "adj_close" in df.columns and "Adj Close" in h.columns:
                    df.loc[d, "adj_close"] = float(h.loc[d, "Adj Close"])
    except Exception as exc:  # 보충 실패 시 아래 snapshot_asof 가 주문을 막는다
        print(f"[warn] 종가 보충 실패: {exc}")
    missing = list(df.index[df["close"].isna()])
    if missing and os.environ.get("MERITZ_APP_KEY"):
        try:  # 2차: 메리츠 해외주식 일봉 종가 (읽기 전용)
            from src.broker.meritz_api import MeritzAPI
            api = MeritzAPI()
            for d in missing[-3:]:
                c = api.get_daily_close(d, symbol)
                if c is not None:
                    df.loc[d, "close"] = float(c)
                    if "adj_close" in df.columns:
                        df.loc[d, "adj_close"] = float(c)
                    print(f"[info] {d} 종가 메리츠 일봉으로 보충: {c}")
        except Exception as exc:
            print(f"[warn] 메리츠 종가 보충 실패: {exc}")
    return df


def snapshot_asof(df: pd.DataFrame, trade_date: date):
    """trade_date 이전(엄격히 미만) 데이터만 사용 → 미래 정보 누출 차단.

    직전 거래일 종가가 비어 있으면 그보다 이전 종가로 대체하지 않고 오류(주문 중단)."""
    hist = df[[d < trade_date for d in df.index]]
    if hist.empty:
        raise MarketDataError(f"{trade_date} 이전 시세 없음")
    row = hist.iloc[-1]
    if row["close"] != row["close"]:
        raise MarketDataError(f"{hist.index[-1]} 종가 없음 (시세 제공처 미반영)")
    check_bar(hist)
    return row, hist.index[-1]


def check_bar(hist: pd.DataFrame) -> None:
    """마지막 일봉이 정상 수집된 값인지 확인. 제공처가 전일 봉을 새 날짜로 복사하는 장애도 잡는다."""
    cols = [c for c in ("open", "high", "low", "close", "volume") if c in hist.columns]
    row, day = hist.iloc[-1], hist.index[-1]
    if not np.isfinite(float(row["close"])) or float(row["close"]) <= 0:
        raise MarketDataError(f"{day} 종가 이상 {row['close']}")
    if {"high", "low"} <= set(cols) and row["high"] == row["high"] and row["low"] == row["low"]:
        if not float(row["low"]) * 0.999 <= float(row["close"]) <= float(row["high"]) * 1.001:
            raise MarketDataError(f"{day} 종가가 고가·저가 범위를 벗어남")
    if len(hist) > 1 and len(cols) == 5 and all(row[c] == hist.iloc[-2][c] for c in cols):
        raise MarketDataError(f"{day} 일봉이 {hist.index[-2]} 과 완전히 같음 (수집 장애 의심)")


def splits_since(df: pd.DataFrame, after: date, through: date) -> dict:
    """(after, through] 에 효력이 생긴 분할·병합. 값은 비율(4:1 분할=4.0, 1:10 병합=0.1)."""
    if "splits" not in df.columns:
        return {}
    s = df["splits"].fillna(0)
    return {d: float(v) for d, v in s.items() if after < d <= through and v not in (0, 1)}


def quote_time_for(asof_day: date) -> datetime:
    """전일 종가 시각(UTC). 오래된 시세 검증에 사용."""
    from src.core.market_calendar import session_times
    return session_times(asof_day)[1].astimezone(timezone.utc)
