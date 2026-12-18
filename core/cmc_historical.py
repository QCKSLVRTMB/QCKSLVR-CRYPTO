# core/cmc_historical.py
"""
CoinMarketCap:
  - текущие цены → data-api /v3/cryptocurrency/listing
  - исторический снимок → data-api /v3/cryptocurrency/listings/historical (с 's')
    + fallback на HTML-парсинг (устойчивый к crossorigin)
  - OHLC для W-формаций → data-api /v3/cryptocurrency/ohlcv/historical
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

import pandas as pd
import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

log = logging.getLogger(__name__)

CMC_LIST_URL = "https://api.coinmarketcap.com/data-api/v3/cryptocurrency/listing"
CMC_HIST_URL = "https://api.coinmarketcap.com/data-api/v3/cryptocurrency/listings/historical"
CMC_OHLC_URL = "https://api.coinmarketcap.com/data-api/v3/cryptocurrency/ohlcv/historical"
CMC_HIST_HTML = "https://coinmarketcap.com/ru/historical/{date_compact}/"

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


# ============================================================
# ТЕКУЩИЙ ЛИСТИНГ
# ============================================================
def _parse_listing(payload: dict, convert: str) -> list[dict]:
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


def fetch_cmc_current_snapshot(convert: str = "USD", max_coins: int = 5000) -> pd.DataFrame:
    all_rows: list[dict] = []
    start, limit = 1, 5000
    while start <= max_coins:
        try:
            r = _session.get(
                CMC_LIST_URL,
                params={"convert": convert.upper(), "cryptoType": "all",
                        "tagType": "all", "audited": "false",
                        "start": start, "limit": limit},
                timeout=20,
            )
            if r.status_code != 200:
                log.warning("CMC current → HTTP %s", r.status_code)
                break
            rows = _parse_listing(r.json(), convert)
        except Exception as e:
            log.warning("CMC current failed: %s", e)
            break
        if not rows:
            break
        all_rows.extend(rows)
        if len(rows) < limit:
            break
        start += limit

    cols = ["SECID", "SHORTNAME", "PRICE", "VALTODAY", "CHANGE_24H", "CMC_ID", "RANK"]
    if not all_rows:
        return pd.DataFrame(columns=cols)
    df = pd.DataFrame(all_rows)
    df = df[df["SECID"].astype(bool)]
    return df.drop_duplicates(subset=["SECID"], keep="first").reset_index(drop=True)


# ============================================================
# ИСТОРИЧЕСКИЙ СНИМОК (API + HTML FALLBACK)
# ============================================================
def _fetch_historical_api(date_iso: str, convert: str, max_coins: int = 5000) -> list[dict]:
    """Пробует официальный data-api путь /listings/historical (с 's')."""
    convert_id = 2781 if convert.upper() == "USD" else 2781
    all_rows: list[dict] = []
    start, limit = 1, 5000

    while start <= max_coins:
        params = {"date": date_iso, "start": start, "limit": limit, "convertId": convert_id}
        try:
            r = _session.get(CMC_HIST_URL, params=params, timeout=20)
            if r.status_code != 200:
                log.warning("CMC hist API (%s) → HTTP %s", date_iso, r.status_code)
                break
            payload = r.json()
        except Exception as e:
            log.warning("CMC hist API failed: %s", e)
            break

        # ответ может быть списком или dict с data
        data = payload.get("data") if isinstance(payload, dict) else payload
        if not isinstance(data, list):
            break

        rows = []
        for c in data:
            symbol = str(c.get("symbol", "")).upper().strip()
            if not symbol:
                continue
            price = None
            quotes = c.get("quotes") or []
            if isinstance(quotes, list):
                for q in quotes:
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
                    "SECID": symbol,
                    "PRICE": float(price),
                    "SHORTNAME": c.get("name") or symbol,
                    "CMC_ID": c.get("id"),
                    "RANK": rank_int,
                })
            except (TypeError, ValueError):
                continue

        if not rows:
            break
        all_rows.extend(rows)
        if len(rows) < limit:
            break
        start += limit

    return all_rows


def _extract_coin_list_recursive(obj: Any) -> list[dict] | None:
    if isinstance(obj, list):
        if obj and isinstance(obj[0], dict) and "symbol" in obj[0]:
            if "quote" in obj[0] or "quotes" in obj[0]:
                return obj
        for item in obj:
            found = _extract_coin_list_recursive(item)
            if found:
                return found
    elif isinstance(obj, dict):
        for v in obj.values():
            found = _extract_coin_list_recursive(v)
            if found:
                return found
    return None


def _rows_from_coins(coins: list[dict], convert: str = "USD") -> list[dict]:
    rows = []
    for c in coins:
        symbol = str(c.get("symbol", "")).upper().strip()
        if not symbol:
            continue
        price = None
        quote = c.get("quote")
        if isinstance(quote, dict):
            q = quote.get(convert.upper()) or quote.get("USD") or {}
            price = q.get("price")
        elif isinstance(c.get("quotes"), list):
            for q in c["quotes"]:
                if str(q.get("name", "")).upper() == convert.upper() or q.get("convertId") == 2781:
                    price = q.get("price")
                    break
        if price is None:
            continue
        rank_raw = c.get("cmcRank") or c.get("rank") or c.get("rank_cmc")
        try:
            rank_int = int(rank_raw) if rank_raw is not None else None
        except (TypeError, ValueError):
            rank_int = None
        try:
            rows.append({
                "SECID": symbol,
                "PRICE": float(price),
                "SHORTNAME": c.get("name") or symbol,
                "CMC_ID": c.get("id"),
                "RANK": rank_int,
            })
        except (TypeError, ValueError):
            continue
    return rows


def _parse_next_data(html: str, convert: str = "USD") -> list[dict]:
    """Устойчивый поиск __NEXT_DATA__ (игнорирует crossorigin и др. атрибуты)."""
    # Вариант 1: BeautifulSoup
    soup = BeautifulSoup(html, "lxml")
    script = soup.find("script", id="__NEXT_DATA__")
    if script and script.string:
        try:
            payload = json.loads(script.string)
            coins = _extract_coin_list_recursive(payload)
            if coins:
                return _rows_from_coins(coins, convert)
        except Exception as e:
            log.warning("CMC __NEXT_DATA__ parse error: %s", e)

    # Вариант 2: регулярное выражение (учитывает crossorigin="anonymous")
    m = re.search(
        r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>',
        html, re.DOTALL
    )
    if m:
        try:
            payload = json.loads(m.group(1))
            coins = _extract_coin_list_recursive(payload)
            if coins:
                return _rows_from_coins(coins, convert)
        except Exception as e:
            log.warning("CMC __NEXT_DATA__ regex parse error: %s", e)

    return []


def _parse_next_flight(html: str, convert: str = "USD") -> list[dict]:
    """Fallback для Next.js App Router."""
    chunks = re.findall(r'self\.__next_f\.push\(\[\s*\d+\s*,\s*"(.*?)"\s*\]\)', html, re.DOTALL)
    if not chunks:
        return []
    decoded_parts = []
    for ch in chunks:
        try:
            decoded_parts.append(json.loads(f'"{ch}"'))
        except Exception:
            decoded_parts.append(ch.replace('\\"', '"').replace("\\\\", "\\"))
    text = "".join(decoded_parts)
    rows = []
    parts = text.split('{"id":')
    for part in parts[1:]:
        chunk = '{"id":' + part
        m_sym = re.search(r'"symbol"\s*:\s*"([^"]+)"', chunk)
        m_name = re.search(r'"name"\s*:\s*"([^"]+)"', chunk)
        m_rank = re.search(r'"(?:cmcRank|rank)"\s*:\s*(\d+)', chunk)
        m_price = re.search(r'"price"\s*:\s*([0-9.eE+-]+)', chunk)
        if not (m_sym and m_price):
            continue
        try:
            rows.append({
                "SECID": m_sym.group(1).upper().strip(),
                "PRICE": float(m_price.group(1)),
                "SHORTNAME": m_name.group(1) if m_name else m_sym.group(1).upper(),
                "CMC_ID": None,
                "RANK": int(m_rank.group(1)) if m_rank else None,
            })
        except (TypeError, ValueError):
            continue
    return rows


def fetch_cmc_historical_snapshot(
    date_iso: str, convert: str = "USD", max_coins: int = 5000
) -> pd.DataFrame:
    """
    Цены CMC на дату date_iso ('YYYY-MM-DD').
    1) data-api /listings/historical (с 's')
    2) HTML __NEXT_DATA__
    3) HTML __next_f
    """
    cols = ["SECID", "PRICE", "SHORTNAME", "CMC_ID", "RANK"]

    # 1) API
    rows = _fetch_historical_api(date_iso, convert, max_coins=max_coins)
    if rows:
        df = pd.DataFrame(rows).drop_duplicates(subset=["SECID"], keep="first")
        return df.reset_index(drop=True)

    # 2) HTML
    date_compact = date_iso.replace("-", "")
    url = CMC_HIST_HTML.format(date_compact=date_compact)
    try:
        r = _session.get(url, timeout=30)
        if r.status_code != 200:
            log.warning("CMC historical HTML (%s) → HTTP %s", date_iso, r.status_code)
            return pd.DataFrame(columns=cols)
        html = r.text
    except Exception as e:
        log.warning("CMC historical HTML request failed: %s", e)
        return pd.DataFrame(columns=cols)

    rows = _parse_next_data(html, convert=convert)
    if not rows:
        log.info("CMC historical: пробуем __next_f fallback")
        rows = _parse_next_flight(html, convert=convert)

    if not rows:
        log.warning("CMC historical (%s): пустой ответ из HTML", date_iso)
        return pd.DataFrame(columns=cols)

    df = pd.DataFrame(rows)
    df = df[df["SECID"].astype(bool)]
    df = df[df["PRICE"] > 0]
    return df.drop_duplicates(subset=["SECID"], keep="first").reset_index(drop=True)


def fetch_cmc_historical_map(date_iso: str, convert: str = "USD") -> dict[str, float]:
    df = fetch_cmc_historical_snapshot(date_iso, convert=convert)
    if df.empty:
        return {}
    return dict(zip(df["SECID"].astype(str), df["PRICE"].astype(float)))


# ============================================================
# OHLC ДЛЯ W-ФОРМАЦИЙ
# ============================================================
def fetch_cmc_ohlc(coin_id: int, days: int = 180, convert_id: int = 2781) -> pd.DataFrame:
    if not coin_id or pd.isna(coin_id):
        return pd.DataFrame()
    now = int(time.time())
    try:
        r = _session.get(
            CMC_OHLC_URL,
            params={"id": int(coin_id), "convertId": int(convert_id),
                    "timeStart": now - int(days) * 86400, "timeEnd": now,
                    "interval": "1d"},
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
        ohlc = next(iter(quote.values()), None) if isinstance(quote, dict) else None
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
