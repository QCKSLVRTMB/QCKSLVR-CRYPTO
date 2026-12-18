# core/cmc_historical.py
"""
CoinMarketCap:
  - текущие цены → data-api /v3/cryptocurrency/listing
  - исторический снимок:
      1) web-api.coinmarketcap.com/v1/cryptocurrency/listings/historical (топ-5000)
      2) data-api /v3/cryptocurrency/listings/historical
      3) HTML-таблица https://coinmarketcap.com/ru/historical/YYYYMMDD/ (с пагинацией ?page=N)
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
CMC_HIST_V3_URL = "https://api.coinmarketcap.com/data-api/v3/cryptocurrency/listings/historical"
CMC_HIST_V1_URL = "https://web-api.coinmarketcap.com/v1/cryptocurrency/listings/historical"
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
    "Accept": "application/json, text/html, */*",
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
                params={
                    "convert": convert.upper(),
                    "cryptoType": "all",
                    "tagType": "all",
                    "audited": "false",
                    "start": start,
                    "limit": limit,
                },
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
# ИСТОРИЧЕСКИЙ СНИМОК
# ============================================================
def _parse_v1_historical(payload: dict, convert: str = "USD") -> list[dict]:
    """Парсер ответа web-api v1 /listings/historical."""
    data = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(data, list):
        return []
    rows = []
    for c in data:
        symbol = str(c.get("symbol", "")).upper().strip()
        if not symbol:
            continue
        quote = c.get("quote") or {}
        q = quote.get(convert.upper()) or quote.get("USD") or {}
        price = q.get("price")
        if price is None:
            continue
        rank_raw = c.get("cmc_rank") or c.get("cmcRank") or c.get("rank")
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


def _fetch_historical_v1(date_iso: str, convert: str = "USD", max_coins: int = 5000) -> list[dict]:
    """Классический v1 эндпоинт — отдаёт сразу до 5000 монет."""
    all_rows: list[dict] = []
    start, limit = 1, 5000
    while start <= max_coins:
        try:
            r = _session.get(
                CMC_HIST_V1_URL,
                params={
                    "date": date_iso,
                    "start": start,
                    "limit": limit,
                    "convert": convert.upper(),
                    "cryptoType": "all",
                    "tagType": "all",
                    "audited": "false",
                },
                timeout=25,
            )
            if r.status_code != 200:
                log.warning("CMC v1 hist (%s) → HTTP %s", date_iso, r.status_code)
                break
            rows = _parse_v1_historical(r.json(), convert=convert)
        except Exception as e:
            log.warning("CMC v1 hist failed: %s", e)
            break
        if not rows:
            break
        all_rows.extend(rows)
        if len(rows) < limit:
            break
        start += limit
    return all_rows


def _parse_v3_historical(payload: dict | list, convert_id: int = 2781) -> list[dict]:
    data = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(data, list):
        return []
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
    return rows


def _fetch_historical_v3(date_iso: str, convert: str = "USD", max_coins: int = 5000) -> list[dict]:
    convert_id = 2781 if convert.upper() == "USD" else 2781
    all_rows: list[dict] = []
    start, limit = 1, 5000
    while start <= max_coins:
        try:
            r = _session.get(
                CMC_HIST_V3_URL,
                params={"date": date_iso, "start": start, "limit": limit, "convertId": convert_id},
                timeout=20,
            )
            if r.status_code != 200:
                log.warning("CMC v3 hist (%s) → HTTP %s", date_iso, r.status_code)
                break
            rows = _parse_v3_historical(r.json(), convert_id=convert_id)
        except Exception as e:
            log.warning("CMC v3 hist failed: %s", e)
            break
        if not rows:
            break
        all_rows.extend(rows)
        if len(rows) < limit:
            break
        start += limit
    return all_rows


def _parse_html_table(html: str) -> list[dict]:
    """
    Парсит HTML-таблицу со страницы /ru/historical/YYYYMMDD/.
    Структура из DevTools:
      tr.cmc-table-row
        td...--sort-by__rank
        td...--sort-by__name
        td...--sort-by__symbol
        td...--sort-by__market-cap
        td...--sort-by__price  (внутри <div>$16,444.63</div>)
    """
    soup = BeautifulSoup(html, "lxml")
    rows: list[dict] = []

    trs = soup.select("tbody tr.cmc-table-row") or soup.select("tbody tr")
    for tr in trs:
        tds = tr.find_all("td")
        if len(tds) < 5:
            continue

        def _cell(cls_suffix: str, fallback_idx: int):
            td = tr.find("td", class_=lambda c: c and cls_suffix in c)
            return td if td is not None else (tds[fallback_idx] if fallback_idx < len(tds) else None)

        td_rank = _cell("sort-by__rank", 0)
        td_name = _cell("sort-by__name", 1)
        td_sym = _cell("sort-by__symbol", 2)
        td_price = _cell("sort-by__price", 4)

        if not (td_rank and td_sym and td_price):
            continue

        rank_txt = td_rank.get_text(" ", strip=True)
        sym_txt = td_sym.get_text(" ", strip=True).upper().strip()
        name_txt = td_name.get_text(" ", strip=True) if td_name else sym_txt
        price_txt = td_price.get_text(" ", strip=True)

        m_rank = re.search(r"\d+", rank_txt)
        rank_int = int(m_rank.group(0)) if m_rank else None

        # "$16,444.63" / "$0.00000927" → float
        clean_price = re.sub(r"[^\d.]", "", price_txt.replace(",", ""))
        try:
            price_val = float(clean_price)
        except (TypeError, ValueError):
            continue

        if not sym_txt or price_val <= 0:
            continue

        rows.append({
            "SECID": sym_txt,
            "PRICE": price_val,
            "SHORTNAME": name_txt or sym_txt,
            "CMC_ID": None,
            "RANK": rank_int,
        })
    return rows


def _fetch_historical_html(date_iso: str, max_pages: int = 10) -> list[dict]:
    """
    Парсит HTML-таблицу. CMC показывает по 100 строк на странице,
    поэтому листаем ?page=1..10 (до 1000 монет), пока не начнутся дубли.
    """
    date_compact = date_iso.replace("-", "")
    base_url = CMC_HIST_HTML.format(date_compact=date_compact)

    all_rows: list[dict] = []
    seen_syms: set[str] = set()

    for page in range(1, max_pages + 1):
        url = base_url if page == 1 else f"{base_url}?page={page}"
        try:
            r = _session.get(url, timeout=30)
            if r.status_code != 200:
                log.warning("CMC HTML page %s (%s) → HTTP %s", page, date_iso, r.status_code)
                break
            html = r.text
        except Exception as e:
            log.warning("CMC HTML page %s failed: %s", page, e)
            break

        page_rows = _parse_html_table(html)
        if not page_rows:
            break

        new_rows = [x for x in page_rows if x["SECID"] not in seen_syms]
        if not new_rows:
            # сервер проигнорировал ?page= и вернул ту же страницу
            break

        for x in new_rows:
            seen_syms.add(x["SECID"])
        all_rows.extend(new_rows)

        if len(all_rows) >= 1000:
            break

    return all_rows


def fetch_cmc_historical_snapshot(
    date_iso: str, convert: str = "USD", max_coins: int = 5000
) -> pd.DataFrame:
    """
    Цены CMC на дату date_iso ('YYYY-MM-DD').
    Порядок:
      1) web-api v1 /listings/historical (топ-5000 за 1 запрос)
      2) data-api v3 /listings/historical
      3) HTML-таблица /ru/historical/YYYYMMDD/ с пагинацией
    """
    cols = ["SECID", "PRICE", "SHORTNAME", "CMC_ID", "RANK"]

    # 1) v1
    rows = _fetch_historical_v1(date_iso, convert=convert, max_coins=max_coins)
    if not rows:
        # 2) v3
        rows = _fetch_historical_v3(date_iso, convert=convert, max_coins=max_coins)
    if not rows:
        # 3) HTML
        rows = _fetch_historical_html(date_iso, max_pages=10)

    if not rows:
        log.warning("CMC historical (%s): все источники вернули пусто", date_iso)
        return pd.DataFrame(columns=cols)

    df = pd.DataFrame(rows)
    df = df[df["SECID"].astype(bool)]
    df = df[df["PRICE"] > 0]
    df = df.drop_duplicates(subset=["SECID"], keep="first").reset_index(drop=True)
    log.info("CMC historical (%s): получено %d монет", date_iso, len(df))
    return df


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
