from __future__ import annotations
import time
import requests
import pandas as pd
import streamlit as st
from datetime import datetime, timedelta, timezone
from requests.adapters import HTTPAdapter, Retry

# Маппинг CMC-символов в Binance-пары (расширяется по необходимости)
_BINANCE_MAP = {
    "BTC": "BTCUSDT", "ETH": "ETHUSDT", "SOL": "SOLUSDT",
    "BNB": "BNBUSDT", "XRP": "XRPUSDT", "ADA": "ADAUSDT",
    "DOGE": "DOGEUSDT", "TRX": "TRXUSDT", "LINK": "LINKUSDT",
    "DOT": "DOTUSDT", "AVAX": "AVAXUSDT", "MATIC": "MATICUSDT",
    "UNI": "UNIUSDT", "ATOM": "ATOMUSDT", "LTC": "LTCUSDT",
}
_BYBIT_MAP = dict(_BINANCE_MAP)


@st.cache_resource(show_spinner=False)
def _binance_session() -> requests.Session:
    s = requests.Session()
    s.headers["User-Agent"] = "Mozilla/5.0"
    retries = Retry(total=3, backoff_factor=0.5,
                    status_forcelist=[429, 500, 502, 503, 504])
    s.mount("https://", HTTPAdapter(max_retries=retries))
    return s


def _to_binance_symbol(symbol: str) -> str:
    return _BINANCE_MAP.get(symbol.upper(), f"{symbol.upper()}USDT")


@st.cache_data(ttl=300, show_spinner=False)
def fetch_candles(symbol: str, interval: str = "1d", days_back: int = 730) -> pd.DataFrame:
    """OHLCV с Binance Spot. Пагинация по startTime, лимит 1000."""
    sym = _to_binance_symbol(symbol)
    end_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    start_ms = end_ms - days_back * 86400 * 1000

    chunks = []
    cursor = start_ms
    sess = _binance_session()
    for _ in range(30):
        try:
            r = sess.get("https://api.binance.com/api/v3/klines",
                         params={"symbol": sym, "interval": interval,
                                 "startTime": cursor, "endTime": end_ms, "limit": 1000},
                         timeout=15)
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
    """Цена закрытия W-свечи, содержащей указанную дату. Возвращает (close, tradedate)."""
    try:
        d = datetime.strptime(date_str, "%d.%m.%Y")
    except Exception:
        return 0.0, "-"
    df = fetch_candles(symbol, interval="1w", days_back=3650)
    if df.empty:
        return 0.0, "-"
    mask = df.index <= pd.Timestamp(d, tz="UTC")
    if not mask.any():
        return 0.0, "-"
    last = df[mask].iloc[-1]
    return float(last["Close"]), last.name.strftime("%Y-%m-%d")


def fetch_many_extreme_closes(symbols: list[str], date_str: str) -> dict[str, float]:
    out = {}
    for s in symbols:
        close, _ = fetch_extreme_close(s, date_str)
        out[s] = close
    return out
