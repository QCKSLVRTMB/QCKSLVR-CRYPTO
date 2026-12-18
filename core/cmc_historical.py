# core/cmc_historical.py
"""
CoinMarketCap data-api (внутренние эндпоинты, без ключа):
  - fetch_cmc_current_snapshot()  — текущие цены
  - fetch_cmc_historical_snapshot(date)  — цены на дату
  - fetch_cmc_ohlc(coin_id, days)  — OHLC для W-формаций
"""

from __future__ import annotations

import logging
import time

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

log = logging.getLogger(__name__)

CMC_LIST_URL = "https://api.coinmarketcap.com/data-api/v3/cryptocurrency/listing"
CMC_HIST_URL = "https://api.coinmarketcap.com/data-api/v3/cryptocurrency/listing/historical"
CMC_OHLC_URL = "https://api.coinmarketcap.com/data-api/v3/cryptocurrency/ohlcv/historical"

_session = requests.Session()
_session.mount(
    "https://",
    HTTPAdapter(
        max_retries=Retry(
            total=3,
            backoff_factor=0.5,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=["GET"],
        )
    ),
)
_session.headers.update({
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
    "Referer": "https://coinmarketcap.com/",
    "Origin": "https://coinmarketcap.com",
})


def _parse_listing(payload: dict, convert: str) -> list[dict]:
    """Парсит cryptoCurrencyList → список строк."""
    data = payload.get("data", {}) or {}
    coins = data.get("cryptoCurrencyList") or data.get("cryptoCurrency") or []
    rows = []
    for c in coins:
        quotes = c.get("quotes") or c.get("quote") or {}
        price = None
        volume = None
        pct = None

        if isinstance(quotes, list):
            for q in quotes:
                if str(q.get("name", "")).upper() == convert.upper():
                    price = q.get("price")
                    volume = q.get("volume24h") or q.get("volume_24h")
                    pct = q.get("percentChange24h") or q.get("percent_change_24h")
                    break
        elif isinstance(quotes, dict):
            q = quotes.get(convert.upper()) or quotes.get("USD") or {}
            price = q.get("price")
            volume = q.get("volume24h") or q.get("volume_24h")
            pct = q.get("percentChange24h") or q.get("percent_change_24h")

        if price is None:
            continue

        try:
            rows.append({
                "SECID": str(c.get("symbol", "")).upper().strip(),
                "SHORTNAME": c.get("name") or str(c.get("symbol", "")).upper(),
                "PRICE": float(price),
                "VALTODAY": float(volume) if volume is not None else 0.0,
                "CHANGE_24H": float(pct) if pct is not None else 0.0,
                "CMC_ID": c.get("id"),
            })
        except (TypeError, ValueError):
            continue
    return rows


def _fetch_listing_pages(url: str, params_base: dict, max_coins: int = 5000) -> list[dict]:
    """Пагинирует listing-эндпоинт CMC."""
    all_rows: list[dict] = []
    start = 1
    limit = 5000
    while start <= max_coins:
        params = dict(params_base, start=start, limit=limit)
        try:
            r = _session.get(url, params=params, timeout=20)
            r.raise_for_status()
            payload = r.json()
        except Exception as e:
            log.warning("CMC request failed: %s", e)
            break

        rows = _parse_listing(payload, params_base.get("convert", "USD"))
        if not rows:
            break
        all_rows.extend(rows)
        if len(rows) < limit:
            break
        start += limit

    return all_rows


def fetch_cmc_current_snapshot(convert: str = "USD", max_coins: int = 5000) -> pd.DataFrame:
    """
    Текущие цены с CMC.
    Возвращает DataFrame [SECID, SHORTNAME, PRICE, VALTODAY, CHANGE_24H, CMC_ID].
    """
    rows = _fetch_listing_pages(
        CMC_LIST_URL,
        {"convert": convert.upper(), "cryptoType": "all", "tagType": "all", "audited": "false"},
        max_coins=max_coins,
    )
    if not rows:
        return pd.DataFrame(columns=["SECID", "SHORTNAME", "PRICE", "VALTODAY", "CHANGE_24H", "CMC_ID"])

    df = pd.DataFrame(rows)
    df = df[df["SECID"].astype(bool)]
    df = df.drop_duplicates(subset=["SECID"], keep="first").reset_index(drop=True)
    return df


def fetch_cmc_historical_snapshot(
    date_iso: str,
    convert: str = "USD",
    max_coins: int = 5000,
) -> pd.DataFrame:
    """Цены CMC на дату date_iso ('YYYY-MM-DD')."""
    rows = _fetch_listing_pages(
        CMC_HIST_URL,
        {"date": date_iso, "convert": convert.upper()},
        max_coins=max_coins,
    )
    if not rows:
        return pd.DataFrame(columns=["SECID", "PRICE", "SHORTNAME", "CMC_ID"])

    df = pd.DataFrame(rows)
    df = df[df["SECID"].astype(bool)]
    df = df.drop_duplicates(subset=["SECID"], keep="first").reset_index(drop=True)
    return df


def fetch_cmc_historical_map(date_iso: str, convert: str = "USD") -> dict[str, float]:
    """{SECID: PRICE} на дату. Используется для EXT_PRICE."""
    df = fetch_cmc_historical_snapshot(date_iso, convert=convert)
    if df.empty:
        return {}
    return dict(zip(df["SECID"].astype(str), df["PRICE"].astype(float)))


def fetch_cmc_ohlc(coin_id: int, days: int = 180, convert_id: int = 2781) -> pd.DataFrame:
    """
    Дневные OHLC для монеты по CMC ID.
    convert_id: 2781 = USD.
    Возвращает DataFrame [timestamp, open, high, low, close].
    """
    if not coin_id or pd.isna(coin_id):
        return pd.DataFrame()

    now = int(time.time())
    time_start = now - int(days) * 86400
    time_end = now

    try:
        r = _session.get(
            CMC_OHLC_URL,
            params={
                "id": int(coin_id),
                "convertId": int(convert_id),
                "timeStart": time_start,
                "timeEnd": time_end,
                "interval": "1d",
            },
            timeout=20,
        )
        r.raise_for_status()
        data = r.json()
    except Exception as e:
        log.debug("CMC OHLC failed for id=%s: %s", coin_id, e)
        return pd.DataFrame()

    quotes = (data.get("data") or {}).get("quotes") or []
    rows = []
    for q in quotes:
        quote = q.get("quote") or {}
        # quote = {"USD": {"open":.., "high":.., "low":.., "close":..}}
        ohlc = None
        if isinstance(quote, dict):
            for v in quote.values():
                ohlc = v
                break
        if not ohlc:
            continue
        try:
            rows.append({
                "timestamp": q.get("timeOpen") or q.get("timeClose"),
                "open": float(ohlc.get("open", 0) or 0),
                "high": float(ohlc.get("high", 0) or 0),
                "low": float(ohlc.get("low", 0) or 0),
                "close": float(ohlc.get("close", 0) or 0),
            })
        except (TypeError, ValueError):
            continue

    if not rows:
        return pd.DataFrame()

    df = pd.DataFrame(rows)
    df["timestamp"] = pd.to_datetime(df["timestamp"], errors="coerce")
    df = df.dropna(subset=["timestamp"]).sort_values("timestamp").reset_index(drop=True)
    return df
