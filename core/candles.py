from __future__ import annotations

import time
import requests
import pandas as pd
import streamlit as st
from datetime import datetime, timezone
from requests.adapters import HTTPAdapter, Retry

SYMBOL_MAP = {
    "S": "FTMUSDT",
    "POL": "POLUSDT",
    "STETH": "STETHUSDT",
    "WBTC": "WBTCUSDT",
}


@st.cache_resource(show_spinner=False)
def _binance_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "application/json",
    })
    retries = Retry(
        total=4,
        backoff_factor=0.5,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"],
        respect_retry_after_header=True,
    )
    s.mount("https://", HTTPAdapter(max_retries=retries))
    return s


def _get_binance_symbol(symbol: str) -> str:
    sym = symbol.upper().strip()
    if sym in SYMBOL_MAP:
        return SYMBOL_MAP[sym]
    return f"{sym}USDT"


@st.cache_data(ttl=300, show_spinner=False)
def fetch_candles(symbol: str, interval: str = "1d", days_back: int = 730) -> pd.DataFrame:
    sym = _get_binance_symbol(symbol)
    end_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    start_ms = end_ms - (days_back * 86400 * 1000)

    chunks = []
    cursor = start_ms
    sess = _binance_session()

    for _ in range(30):
        try:
            r = sess.get(
                "https://api.binance.com/api/v3/klines",
                params={
                    "symbol": sym,
                    "interval": interval,
                    "startTime": cursor,
                    "endTime": end_ms,
                    "limit": 1000,
                },
                timeout=15,
            )
            r.raise_for_status()
            data = r.json()
        except Exception:
            break

        if not data:
            break

        chunks.extend(data)

        if len(data) < 1000:
            break

        cursor = data[-1][0] + 1
        time.sleep(0.05)

    if not chunks:
        return pd.DataFrame()

    df = pd.DataFrame(chunks, columns=[
        "open_time", "Open", "High", "Low", "Close", "Volume",
        "close_time", "quote_vol", "trades", "taker_buy_base",
        "taker_buy_quote", "ignore",
    ])

    df["Date"] = pd.to_datetime(df["open_time"], unit="ms", utc=True)

    for c in ["Open", "High", "Low", "Close", "Volume"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")

    df = df.set_index("Date").sort_index()
    df = df[["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Open", "High", "Low", "Close"])
    df["Volume"] = df["Volume"].fillna(0.0)

    return df


@st.cache_data(ttl=86400, show_spinner=False)
def fetch_extreme_close(symbol: str, date_str: str) -> tuple[float, str]:
    try:
        target_date = pd.to_datetime(date_str, format="%d.%m.%Y").tz_localize("UTC")
    except Exception:
        return 0.0, "-"

    df = fetch_candles(symbol, interval="1w", days_back=1825)
    if df.empty:
        return 0.0, "-"

    mask = df.index <= target_date
    if not mask.any():
        return 0.0, "-"

    last_bar = df[mask].iloc[-1]
    return float(last_bar["Close"]), last_bar.name.strftime("%Y-%m-%d")


@st.cache_data(ttl=60, show_spinner="Загрузка текущих цен...")
def get_current_market_snapshot() -> pd.DataFrame:
    sess = _binance_session()
    try:
        r = sess.get("https://api.binance.com/api/v3/ticker/24hr", timeout=15)
        r.raise_for_status()
        data = r.json()
    except Exception as e:
        st.error(f"Ошибка загрузки данных Binance: {e}")
        return pd.DataFrame()

    rows = []
    for item in data:
        sym = item["symbol"]
        if not sym.endswith("USDT") or sym.endswith("UPUSDT") or sym.endswith("DOWNUSDT"):
            continue

        ticker = sym[:-4]

        quote_vol = float(item.get("quoteVolume", 0))
        if quote_vol < 100000:
            continue

        rows.append({
            "SECID": ticker,
            "SHORTNAME": ticker,
            "PRICE": float(item["lastPrice"]),
            "VALTODAY": quote_vol,
            "CHANGE_24H": float(item["priceChangePercent"]),
            "MCAP": 0.0,
        })

    df = pd.DataFrame(rows)
    if not df.empty:
        df = df.sort_values("VALTODAY", ascending=False).reset_index(drop=True)
        df["RANK"] = df.index + 1

    return df
