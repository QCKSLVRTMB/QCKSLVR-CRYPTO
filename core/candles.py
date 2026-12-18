# core/candles.py
"""
Загрузка свечей, тикеров 24h и цены закрытия на дату экстремума.
Источник: Bybit /v5/market/* (публичные эндпоинты, без ключей).
Binance и CMC не используются.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

BYBIT_BASE_URL = "https://api.bybit.com"

# ─── HTTP-сессия с retry ──────────────────────────────────────────────────
_session = requests.Session()
_retries = Retry(
    total=3,
    backoff_factor=0.5,
    status_forcelist=[429, 500, 502, 503, 504],
    allowed_methods=["GET"],
)
_session.mount("https://", HTTPAdapter(max_retries=_retries))
_session.headers.update({
    "User-Agent": "Mozilla/5.0 (compatible; QCKSLVR/1.0)",
    "Accept": "application/json",
})


# ─── Внутренние хелперы ───────────────────────────────────────────────────
_INTERVAL_MAP = {
    "1m": "1", "5m": "5", "15m": "15", "30m": "30",
    "1h": "60", "4h": "240",
    "1d": "D", "1w": "W", "1M": "M",
}


def _to_bybit_interval(interval: str) -> str:
    """'1d' → 'D', '1w' → 'W', '1h' → '60'."""
    key = interval.lower() if interval.lower() in _INTERVAL_MAP else interval
    return _INTERVAL_MAP.get(key, interval)


def _get(path: str, params: dict, timeout: int = 15) -> dict:
    """GET-запрос к Bybit с проверкой retCode."""
    r = _session.get(f"{BYBIT_BASE_URL}{path}", params=params, timeout=timeout)
    r.raise_for_status()
    data = r.json()
    if data.get("retCode") != 0:
        raise RuntimeError(f"Bybit API error: {data.get('retMsg')}")
    return data


# ─── Свечи ────────────────────────────────────────────────────────────────
def fetch_candles(symbol: str, interval: str, days_back: int) -> pd.DataFrame:
    """
    Загружает OHLCV-свечи с Bybit, пагинируя по startTime.
    Возвращает DataFrame с колонками:
      timestamp (ms), open, high, low, close, volume, turnover
    Отсортировано по времени (по возрастанию).
    """
    bybit_interval = _to_bybit_interval(interval)
    end_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    start_ms = end_ms - days_back * 24 * 60 * 60 * 1000
    step_ms = _interval_ms(interval)

    all_klines: list[list] = []
    cursor = start_ms

    while cursor < end_ms:
        chunk_end = min(cursor + step_ms * 1000, end_ms)  # 1000 свечей на запрос
        data = _get(
            "/v5/market/kline",
            {
                "category": "spot",
                "symbol": symbol.upper(),
                "interval": bybit_interval,
                "start": cursor,
                "end": chunk_end,
                "limit": 1000,
            },
        )
        klines = data.get("result", {}).get("list", [])
        if not klines:
            cursor = chunk_end
            continue
        all_klines.extend(klines)
        # Bybit отдаёт в обратном порядке (новые первые) → берём самый старый из батча
        try:
            oldest_ts = min(int(k[0]) for k in klines)
        except (ValueError, IndexError):
            cursor = chunk_end
            continue
        if oldest_ts <= cursor:
            cursor = chunk_end
        else:
            cursor = oldest_ts - 1

    if not all_klines:
        return pd.DataFrame()

    df = pd.DataFrame(
        all_klines,
        columns=["timestamp", "open", "high", "low", "close", "volume", "turnover"],
    )
    for col in ["timestamp", "open", "high", "low", "close", "volume", "turnover"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["timestamp", "close"]).drop_duplicates(subset=["timestamp"])
    df = df.sort_values("timestamp").reset_index(drop=True)
    return df


def _interval_ms(interval: str) -> int:
    """Длительность свечи в миллисекундах (для пагинации)."""
    key = interval.lower()
    if key in ("1m",):  return 60_000
    if key in ("5m",):  return 5 * 60_000
    if key in ("15m",): return 15 * 60_000
    if key in ("30m",): return 30 * 60_000
    if key in ("1h",):  return 3_600_000
    if key in ("4h",):  return 4 * 3_600_000
    if key in ("1d",):  return 86_400_000
    if key in ("1w",):  return 7 * 86_400_000
    if key in ("1M",):  return 30 * 86_400_000
    return 86_400_000


# ─── Тикеры 24h ───────────────────────────────────────────────────────────
def get_current_market_snapshot(quote: str = "USDT") -> pd.DataFrame:
    """
    Текущие тикеры 24h с Bybit (публичный эндпоинт, без ключей).
    Заменяет Binance (там на Streamlit Cloud был 451 — гео-блок).

    Возвращает DataFrame с колонками:
      SECID, SHORTNAME, PRICE, VALTODAY, CHANGE_24H

    SECID      — тикер без суффикса: 'BTC', 'ETH', ...
    VALTODAY   — оборот за 24ч в quote-валюте (USDT)
    CHANGE_24H — процент изменения за 24ч (5.12 = +5.12%)
    """
    data = _get("/v5/market/tickers", {"category": "spot"})
    suffix = quote.upper()
    rows = []

    for item in data.get("result", {}).get("list", []):
        symbol = item.get("symbol", "")
        if not symbol.endswith(suffix):
            continue
        ticker = symbol[: -len(suffix)]
        if not ticker:
            continue

        try:
            rows.append({
                "SECID": ticker,
                "SHORTNAME": ticker,
                "PRICE": float(item.get("lastPrice") or 0),
                "VALTODAY": float(item.get("turnover24h") or 0),
                "CHANGE_24H": float(item.get("price24hPcnt") or 0) * 100.0,
            })
        except (TypeError, ValueError):
            continue

    return pd.DataFrame(rows)


# ─── Закрытие на дату экстремума ──────────────────────────────────────────
def fetch_extreme_close(symbol: str, date_str: str) -> Optional[float]:
    """
    Закрытие W-свечи, содержащей дату date_str (ISO: YYYY-MM-DD).
    Источник: Bybit /v5/market/kline.
    """
    try:
        dt = datetime.strptime(date_str[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None

    ts_ms = int(dt.timestamp() * 1000)
    # Окно ±7 дней, чтобы попасть в нужную W-свечу
    start_ms = ts_ms - 7 * 24 * 60 * 60 * 1000
    end_ms = ts_ms + 1 * 24 * 60 * 60 * 1000

    try:
        data = _get(
            "/v5/market/kline",
            {
                "category": "spot",
                "symbol": symbol.upper(),
                "interval": "W",
                "start": start_ms,
                "end": end_ms,
                "limit": 10,
            },
        )
    except Exception:
        return None

    klines = data.get("result", {}).get("list", [])
    if not klines:
        return None

    # Kline: [startTime, open, high, low, close, volume, turnover]
    best = None
    best_delta = None
    for k in klines:
        try:
            k_start = int(k[0])
            delta = abs(k_start - ts_ms)
            if best_delta is None or delta < best_delta:
                best_delta = delta
                best = float(k[4])
        except (ValueError, IndexError):
            continue
    return best
