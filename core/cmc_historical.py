# core/cmc_historical.py
"""
CoinMarketCap:
  - текущие цены/логотипы/слаги/категории/date_added:
      1) Pro API /v1/cryptocurrency/listings/latest (если CMC_API_KEY в secrets)
      2) fallback: data-api /v3/cryptocurrency/listing (без date_added)
  - исторический снимок:
      1) web-api.coinmarketcap.com/v1/cryptocurrency/listings/historical
      2) data-api /v3/cryptocurrency/listings/historical (USD)
      3) HTML-таблица https://coinmarketcap.com/ru/historical/YYYYMMDD/
  - OHLC для W-формаций → data-api /v3/cryptocurrency/ohlcv/historical
"""

from __future__ import annotations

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
CMC_PRO_LATEST_URL = "https://pro-api.coinmarketcap.com/v1/cryptocurrency/listings/latest"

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


def _cmc_convert(currency: str) -> str:
    """USD и USDT для CMC — одна и та же валюта."""
    c = (currency or "USD").strip().upper()
    if c in ("USDT", "USD"):
        return "USD"
    return c


def _get_cmc_api_key() -> str:
    """Читает CMC_API_KEY из st.secrets (или пустую строку)."""
    try:
        import streamlit as st
        return str(st.secrets.get("CMC_API_KEY", "") or "").strip()
    except Exception:
        return ""


def _parse_price_text(txt: str) -> float | None:
    """Устойчивый парсер цены из HTML: $16,444.63 / 16 444,63 / $0.00000927."""
    if not txt:
        return None
    s = str(txt).strip()
    s = s.replace("\u00a0", " ").replace("\u202f", " ")

    s = re.sub(r"[^0-9.,\-]", "", s)
    if not s or s in ("-", ".", ","):
        return None

    if "." in s and "," in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        parts = s.split(",")
        if len(parts) > 2:
            s = s.replace(",", "")
        elif len(parts) == 2:
            left, right = parts
            if len(right) == 3 and left not in ("0",) and len(left) <= 3 and len(s) > 4:
                s = s.replace(",", "")
            else:
                s = s.replace(",", ".")

    s = s.strip(".,-")
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


# ============================================================
# ТЕКУЩИЙ ЛИСТИНГ (Pro API + fallback)
# ============================================================
def _extract_categories(c: dict) -> str:
    raw = c.get("tagNames") or c.get("tags") or c.get("category")
    if not raw:
        return ""
    if isinstance(raw, str):
        return raw.strip()
    names: list[str] = []
    if isinstance(raw, list):
        for t in raw[:6]:
            if isinstance(t, dict):
                nm = t.get("name") or t.get("slug") or ""
            else:
                nm = str(t)
            nm = str(nm).strip()
            if nm:
                names.append(nm)
    return ", ".join(names)


def _parse_pro_listing(payload: dict, convert: str = "USD") -> list[dict]:
    """Парсер ответа CMC Pro API /v1/cryptocurrency/listings/latest."""
    coins = payload.get("data") or []
    convert_u = convert.upper()
    rows = []

    for c in coins:
        quote = (c.get("quote") or {}).get(convert_u) or {}
        cid = c.get("id")
        symbol = str(c.get("symbol", "")).upper().strip()
        if not symbol:
            continue
        logo = (
            c.get("logo")
            or (f"https://s2.coinmarketcap.com/static/img/coins/64x64/{cid}.png" if cid else "")
        )
        tags_raw = c.get("tags") or []
        cats = ", ".join(str(t) for t in tags_raw[:6]) if isinstance(tags_raw, list) else ""

        try:
            rows.append({
                "SECID": symbol,
                "SHORTNAME": c.get("name") or symbol,
                "PRICE": float(quote.get("price") or 0),
                "VALTODAY": float(quote.get("volume_24h") or 0),
                "CHANGE_24H": float(quote.get("percent_change_24h") or 0),
                "CMC_ID": cid,
                "RANK": c.get("cmc_rank"),
                "LOGO": logo or "",
                "SLUG": c.get("slug") or symbol.lower(),
                "CATEGORIES": cats,
                "MARKET_CAP": float(quote.get("market_cap") or 0),
                "DATE_ADDED": c.get("date_added") or "",
            })
        except (TypeError, ValueError):
            continue
    return rows


def _fetch_pro_listings_latest(api_key: str, convert: str = "USD", max_coins: int = 5000) -> list[dict]:
    """Запрос к CMC Pro API /v1/cryptocurrency/listings/latest (есть date_added)."""
    if not api_key:
        return []

    headers = {
        "X-CMC_PRO_API_KEY": api_key,
        "Accept": "application/json",
    }
    all_rows: list[dict] = []
    start = 1
    limit = min(5000, max_coins)

    while start <= max_coins:
        try:
            r = _session.get(
                CMC_PRO_LATEST_URL,
                headers=headers,
                params={"start": start, "limit": limit, "convert": convert.upper()},
                timeout=25,
            )
            if r.status_code != 200:
                log.warning("CMC Pro listings/latest → HTTP %s: %s", r.status_code, r.text[:200])
                break
            payload = r.json()
            status = payload.get("status") or {}
            if status.get("error_code") not in (0, None):
                log.warning("CMC Pro error: %s", status)
                break
            rows = _parse_pro_listing(payload, convert)
        except Exception as e:
            log.warning("CMC Pro listings/latest failed: %s", e)
            break

        if not rows:
            break
        all_rows.extend(rows)
        if len(rows) < limit:
            break
        start += limit

    return all_rows


def _parse_listing(payload: dict, convert: str) -> list[dict]:
    """Парсер data-api /v3/cryptocurrency/listing (без date_added)."""
    data = payload.get("data", {}) or {}
    coins = data.get("cryptoCurrencyList") or data.get("cryptoCurrency") or []
    convert_u = convert.upper()
    rows = []

    for c in coins:
        quotes = c.get("quotes") or c.get("quote") or {}
        price = volume = pct = market_cap = None

        if isinstance(quotes, list):
            for q in quotes:
                qname = str(q.get("name", "")).upper()
                if qname == convert_u or (convert_u == "USD" and qname in ("USD", "USDT")):
                    price = q.get("price")
                    volume = q.get("volume24h") or q.get("volume_24h")
                    pct = q.get("percentChange24h") or q.get("percent_change_24h")
                    market_cap = q.get("marketCap") or q.get("selfReportedMarketCap")
                    break
        elif isinstance(quotes, dict):
            q = quotes.get(convert_u) or quotes.get("USD") or {}
            price = q.get("price")
            volume = q.get("volume24h") or q.get("volume_24h")
            pct = q.get("percentChange24h") or q.get("percent_change_24h")
            market_cap = q.get("marketCap") or q.get("selfReportedMarketCap")

        if price is None:
            continue

        rank_raw = c.get("cmcRank") or c.get("rank") or c.get("rank_cmc")
        try:
            rank_int = int(rank_raw) if rank_raw is not None else None
        except (TypeError, ValueError):
            rank_int = None

        symbol = str(c.get("symbol", "")).upper().strip()
        cid = c.get("id")
        logo = c.get("logo") or c.get("logoUrl")
        if not logo and cid:
            logo = f"https://s2.coinmarketcap.com/static/img/coins/64x64/{cid}.png"
        slug = c.get("slug") or (symbol.lower() if symbol else "")

        try:
            rows.append({
                "SECID": symbol,
                "SHORTNAME": c.get("name") or symbol,
                "PRICE": float(price),
                "VALTODAY": float(volume) if volume is not None else 0.0,
                "CHANGE_24H": float(pct) if pct is not None else 0.0,
                "CMC_ID": cid,
                "RANK": rank_int,
                "LOGO": logo or "",
                "SLUG": slug,
                "CATEGORIES": _extract_categories(c),
                "MARKET_CAP": float(market_cap) if market_cap is not None else 0.0,
                "DATE_ADDED": c.get("dateAdded") or c.get("date_added") or "",
            })
        except (TypeError, ValueError):
            continue
    return rows


def fetch_cmc_current_snapshot(convert: str = "USD", max_coins: int = 5000) -> pd.DataFrame:
    """
    Текущие цены/ранги/date_added.
    1) Pro API /v1/cryptocurrency/listings/latest — если есть CMC_API_KEY (даёт date_added).
    2) fallback: data-api /v3/cryptocurrency/listing — без date_added (будет пусто).
    """
    convert_param = _cmc_convert(convert)
    cols = [
        "SECID", "SHORTNAME", "PRICE", "VALTODAY", "CHANGE_24H",
        "CMC_ID", "RANK", "LOGO", "SLUG", "CATEGORIES", "MARKET_CAP", "DATE_ADDED",
    ]

    # 1) Pro API (если ключ есть)
    api_key = _get_cmc_api_key()
    all_rows: list[dict] = []
    if api_key:
        all_rows = _fetch_pro_listings_latest(api_key, convert=convert_param, max_coins=max_coins)
        if all_rows:
            log.info("CMC current: Pro API, получено %d монет", len(all_rows))

    # 2) Fallback: internal data-api
    if not all_rows:
        start, limit = 1, 5000
        while start <= max_coins:
            try:
                r = _session.get(
                    CMC_LIST_URL,
                    params={
                        "convert": convert_param,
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
                rows = _parse_listing(r.json(), convert_param)
            except Exception as e:
                log.warning("CMC current failed: %s", e)
                break
            if not rows:
                break
            all_rows.extend(rows)
            if len(rows) < limit:
                break
            start += limit

    if not all_rows:
        return pd.DataFrame(columns=cols)

    df = pd.DataFrame(all_rows)
    for col in cols:
        if col not in df.columns:
            df[col] = ""
    df = df[df["SECID"].astype(bool)]
    return df.drop_duplicates(subset=["SECID"], keep="first").reset_index(drop=True)


# ============================================================
# ИСТОРИЧЕСКИЙ СНИМОК (без изменений)
# ============================================================
def _parse_v1_historical(payload: dict, convert: str = "USD") -> list[dict]:
    data = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(data, list):
        return []
    convert_u = convert.upper()
    rows = []
    for c in data:
        symbol = str(c.get("symbol", "")).upper().strip()
        if not symbol:
            continue
        quote = c.get("quote") or {}
        q = quote.get(convert_u)
        if q is None and convert_u == "USD":
            q = quote.get("USD")
        if not isinstance(q, dict):
            continue
        price = q.get("price")
        if price is None:
            continue

        rank_raw = c.get("cmc_rank") or c.get("cmcRank") or c.get("rank")
        try:
            rank_int = int(rank_raw) if rank_raw is not None else None
        except (TypeError, ValueError):
            rank_int = None

        cid = c.get("id")
        logo = c.get("logo") or (
            f"https://s2.coinmarketcap.com/static/img/coins/64x64/{cid}.png" if cid else ""
        )
        slug = c.get("slug") or symbol.lower()

        try:
            rows.append({
                "SECID": symbol,
                "PRICE": float(price),
                "SHORTNAME": c.get("name") or symbol,
                "CMC_ID": cid,
                "RANK": rank_int,
                "LOGO": logo or "",
                "SLUG": slug,
            })
        except (TypeError, ValueError):
            continue
    return rows


def _fetch_historical_v1(date_iso: str, convert: str = "USD", max_coins: int = 5000) -> list[dict]:
    convert_param = _cmc_convert(convert)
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
                    "convert": convert_param,
                    "cryptoType": "all",
                    "tagType": "all",
                    "audited": "false",
                },
                timeout=25,
            )
            if r.status_code != 200:
                log.warning("CMC v1 hist (%s, %s) → HTTP %s", date_iso, convert_param, r.status_code)
                break
            rows = _parse_v1_historical(r.json(), convert=convert_param)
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
    if _cmc_convert(convert) != "USD":
        return []
    all_rows: list[dict] = []
    start, limit = 1, 5000
    while start <= max_coins:
        try:
            r = _session.get(
                CMC_HIST_V3_URL,
                params={"date": date_iso, "start": start, "limit": limit, "convertId": 2781},
                timeout=20,
            )
            if r.status_code != 200:
                log.warning("CMC v3 hist (%s) → HTTP %s", date_iso, r.status_code)
                break
            rows = _parse_v3_historical(r.json(), convert_id=2781)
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
        price_val = _parse_price_text(td_price.get_text(" ", strip=True))

        m_rank = re.search(r"\d+", rank_txt)
        rank_int = int(m_rank.group(0)) if m_rank else None

        if not sym_txt or price_val is None or price_val <= 0:
            continue

        logo = ""
        slug = sym_txt.lower()
        if td_name:
            img = td_name.find("img")
            if img and img.get("src"):
                logo = img.get("src")
            a = td_name.find("a", href=True)
            if a:
                m_slug = re.search(r"/currencies/([^/]+)/", a["href"])
                if m_slug:
                    slug = m_slug.group(1)

        rows.append({
            "SECID": sym_txt,
            "PRICE": float(price_val),
            "SHORTNAME": name_txt or sym_txt,
            "CMC_ID": None,
            "RANK": rank_int,
            "LOGO": logo,
            "SLUG": slug,
        })
    return rows


def _fetch_historical_html(date_iso: str, convert: str = "USD", max_pages: int = 10) -> list[dict]:
    date_compact = date_iso.replace("-", "")
    base_url = CMC_HIST_HTML.format(date_compact=date_compact)
    convert_param = _cmc_convert(convert)

    all_rows: list[dict] = []
    seen_syms: set[str] = set()

    for page in range(1, max_pages + 1):
        params = []
        if convert_param != "USD":
            params.append(f"convert={convert_param}")
        if page > 1:
            params.append(f"page={page}")
        url = base_url + ("?" + "&".join(params) if params else "")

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
    convert_param = _cmc_convert(convert)
    cols = ["SECID", "PRICE", "SHORTNAME", "CMC_ID", "RANK", "LOGO", "SLUG"]

    rows = _fetch_historical_v1(date_iso, convert=convert_param, max_coins=max_coins)

    if not rows and convert_param == "USD":
        rows = _fetch_historical_v3(date_iso, convert="USD", max_coins=max_coins)

    if not rows:
        rows = _fetch_historical_html(date_iso, convert=convert_param, max_pages=10)

    if not rows and convert_param in ("BTC", "ETH"):
        usd_rows = _fetch_historical_v1(date_iso, convert="USD", max_coins=max_coins)
        if not usd_rows:
            usd_rows = _fetch_historical_v3(date_iso, convert="USD", max_coins=max_coins)
        if not usd_rows:
            usd_rows = _fetch_historical_html(date_iso, convert="USD", max_pages=10)
        if usd_rows:
            base_price = next((r["PRICE"] for r in usd_rows if r["SECID"] == convert_param), None)
            if base_price and base_price > 0:
                rows = [{**r, "PRICE": float(r["PRICE"]) / base_price} for r in usd_rows]

    if not rows:
        log.warning("CMC historical (%s, %s): все источники вернули пусто", date_iso, convert_param)
        return pd.DataFrame(columns=cols)

    df = pd.DataFrame(rows)
    for col in cols:
        if col not in df.columns:
            df[col] = None
    df = df[df["SECID"].astype(bool)]
    df = df[df["PRICE"] > 0]
    df = df.drop_duplicates(subset=["SECID"], keep="first").reset_index(drop=True)
    log.info("CMC historical (%s, %s): получено %d монет", date_iso, convert_param, len(df))
    return df


def fetch_cmc_historical_map(date_iso: str, convert: str = "USD") -> dict[str, float]:
    df = fetch_cmc_historical_snapshot(date_iso, convert=convert)
    if df.empty:
        return {}
    return dict(zip(df["SECID"].astype(str), df["PRICE"].astype(float)))


# ============================================================
# OHLC ДЛЯ W-ФОРМАЦИЙ (без изменений)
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
