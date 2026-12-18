# core/cmc_historical.py
"""CoinMarketCap data-api (внутренние эндпоинты, без ключа)."""

from __future__ import annotations

import logging
import time

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

log = logging.getLogger(__name__)

# Текущий листинг (без 's' в listings)
CMC_LIST_URL = "https://api.coinmarketcap.com/data-api/v3/cryptocurrency/listing"
# Исторический снимок (с 's' в listings)
CMC_HIST_URL = "https://api.coinmarketcap.com/data-api/v3/cryptocurrency/listings/historical"
# OHLC (для W-формаций)
CMC_OHLC_URL = "https://api.coinmarketcap.com/data-api/v3/cryptocurrency/ohlcv/historical"

_session = requests.Session()
_session.mount(
    "https://",
    HTTPAdapter(
        max_retries=Retry(
            total=3, backoff_factor=0.5,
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
    """Парсит cryptoCurrencyList (текущий листинг)."""
    data = payload.get("data", {}) or {}
    coins = data.get("cryptoCurrencyList") or data.get("cryptoCurrency") or []
    rows = []
    for c in coins:
        quotes = c.get("quotes") or c.get("quote") or {}
        price = volume = pct = None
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

        rank_raw = c.get("cmcRank") or c.get("rank") or c.get("rank_cmc")
        try:
            rank_int = int(rank_raw) if rank_raw is not None else None
        except (TypeError, ValueError):
            rank_int = None

        try:
            rows.append({
                "SECID": str(c.get("symbol", "")).upper().strip(),
                "SHORTNAME": c.get("name") or str(c.get("symbol", "")).upper(),
                "PRICE": float(price),
                "VALTODAY": float(volume) if volume is not None else 0.0,
                "CHANGE_24H": float(pct) if pct is not None else 0.0,
                "CMC_ID": c.get("id"),
                "RANK": rank_int,
            })
        except (TypeError, ValueError):
            continue
    return rows


def _parse_historical_listing(payload: list | dict, convert_id: int = 2781) -> list[dict]:
    """
    Парсит исторический снимок CMC.
    Ответ — 'плоский' список (или dict с 'data' как списком).
    Внутри каждой монеты quotes — список, где name == 'USD' (или convert_id).
    """
    if isinstance(payload, dict):
        data = payload.get("data")
    else:
        data = payload

    if not isinstance(data, list):
        return []

    rows = []
    for c in data:
        quotes = c.get("quotes") or []
        price = None
        for q in quotes:
            # В историческом ответе convert — это convertId (2781 = USD)
            if q.get("convertId") == convert_id or str(q.get("name", "")).upper() == "USD":
                price = q.get("price")
                break
        if price is None:
            continue

        rank_raw = c.get("cmcRank") or c.get("rank")
        try:
            rank_int = int(rank_raw) if rank_raw is not None else None
        except (TypeError, ValueError):
            rank_int = None

        try:
            rows.append({
                "SECID": str(c.get("symbol", "")).upper().strip(),
                "SHORTNAME": c.get("name") or str(c.get("symbol", "")).upper(),
                "PRICE": float(price),
                "CMC_ID": c.get("id"),
                "RANK": rank_int,
            })
        except (TypeError, ValueError):
            continue
    return rows


def _fetch_listing_pages(url: str, params_base: dict, max_coins: int = 5000) -> list[dict]:
    """Пагинация для текущего листинга."""
    all_rows: list[dict] = []
    start = 1
    limit = 5000
    while start <= max_coins:
        params = dict(params_base, start=start, limit=limit)
        try:
            r = _session.get(url, params=params, timeout=20)
            if r.status_code != 200:
                log.warning("CMC %s → HTTP %s", url, r.status_code)
                break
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
    """Текущие цены с CMC."""
    rows = _fetch_listing_pages(
        CMC_LIST_URL,
        {"convert": convert.upper(), "cryptoType": "all", "tagType": "all", "audited": "false"},
        max_coins=max_coins,
    )
    cols = ["SECID", "SHORTNAME", "PRICE", "VALTODAY", "CHANGE_24H", "CMC_ID", "RANK"]
    if not rows:
        return pd.DataFrame(columns=cols)
    df = pd.DataFrame(rows)
    df = df[df["SECID"].astype(bool)]
    df = df.drop_duplicates(subset=["SECID"], keep="first").reset_index(drop=True)
    return df


def fetch_cmc_historical_snapshot(
    date_iso: str, convert: str = "USD", max_coins: int = 5000
) -> pd.DataFrame:
    """
    Цены CMC на дату date_iso ('YYYY-MM-DD').
    Эндпоинт: /listings/historical (с 's' в listings), ответ — список.
    """
    convert_id = 2781 if convert.upper() == "USD" else 2781  # fallback USD

    all_rows: list[dict] = []
    start = 1
    limit = 5000

    while start <= max_coins:
        params = {
            "date": date_iso,
            "start": start,
            "limit": limit,
            "convertId": convert_id,
        }
        try:
            r = _session.get(CMC_HIST_URL, params=params, timeout=20)
            if r.status_code != 200:
                log.warning("CMC HIST %s → HTTP %s", date_iso, r.status_code)
                break
            payload = r.json()
        except Exception as e:
            log.warning("CMC HIST request failed: %s", e)
            break

        rows = _parse_historical_listing(payload, convert_id=convert_id)
        if not rows:
            break
        all_rows.extend(rows)
        if len(rows) < limit:
            break
        start += limit

    cols = ["SECID", "PRICE", "SHORTNAME", "CMC_ID", "RANK"]
    if not all_rows:
        log.warning("CMC historical (%s): пустой ответ", date_iso)
        return pd.DataFrame(columns=cols)

    df = pd.DataFrame(all_rows)
    df = df[df["SECID"].astype(bool)]
    df = df.drop_duplicates(subset=["SECID"], keep="first").reset_index(drop=True)
    return df


def fetch_cmc_historical_map(date_iso: str, convert: str = "USD") -> dict[str, float]:
    """{SECID: PRICE} на дату."""
    df = fetch_cmc_historical_snapshot(date_iso, convert=convert)
    if df.empty:
        return {}
    return dict(zip(df["SECID"].astype(str), df["PRICE"].astype(float)))


def fetch_cmc_ohlc(coin_id: int, days: int = 180, convert_id: int = 2781) -> pd.DataFrame:
    """Дневные OHLC по CMC ID (2781 = USD)."""
    if not coin_id or pd.isna(coin_id):
        return pd.DataFrame()

    now = int(time.time())
    try:
        r = _session.get(
            CMC_OHLC_URL,
            params={
                "id": int(coin_id),
                "convertId": int(convert_id),
                "timeStart": now - int(days) * 86400,
                "timeEnd": now,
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
    return df.dropna(subset=["timestamp"]).sort_values("timestamp").reset_index(drop=True)
