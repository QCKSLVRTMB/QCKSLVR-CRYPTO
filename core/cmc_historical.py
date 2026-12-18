# core/cmc_historical.py
"""
CoinMarketCap:
  - текущие цены/date_added → Pro API (если CMC_API_KEY) → data-api
  - исторический снимок → перебор источников, выбор самого полного:
      1) data-api v3 /listings/historical (пагинация start/limit=100, до 1000 монет)
      2) web-api v1 /listings/historical (fallback, обычно 1 запрос)
      3) Pro API /listings/historical (если Business+)
      4) HTML /ru/historical/YYYYMMDD/ (__NEXT_DATA__ / __next_f / таблица)
  - OHLC для W-формаций → data-api /ohlcv/historical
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
CMC_PRO_LATEST_URL = "https://pro-api.coinmarketcap.com/v1/cryptocurrency/listings/latest"
CMC_PRO_HIST_URL = "https://pro-api.coinmarketcap.com/v1/cryptocurrency/listings/historical"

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
    c = (currency or "USD").strip().upper()
    return "USD" if c in ("USDT", "USD") else c


def _get_cmc_api_key() -> str:
    try:
        import streamlit as st
        return str(st.secrets.get("CMC_API_KEY", "") or "").strip()
    except Exception:
        return ""


def _parse_price_text(txt: str) -> float | None:
    if not txt:
        return None
    s = str(txt).strip()
    s = s.replace("\u00a0", " ").replace("\u202f", " ")

    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*[eE]\s*([+-]?\d+)", s)
    if m:
        try:
            return float(f"{m.group(1)}e{m.group(2)}")
        except (TypeError, ValueError):
            pass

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
# ТЕКУЩИЙ ЛИСТИНГ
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
    if not api_key:
        return []
    headers = {"X-CMC_PRO_API_KEY": api_key, "Accept": "application/json"}
    all_rows: list[dict] = []
    start = 1
    limit = 5000

    while start <= max_coins:
        try:
            r = _session.get(
                CMC_PRO_LATEST_URL,
                headers=headers,
                params={"start": start, "limit": limit, "convert": convert.upper()},
                timeout=25,
            )
            if r.status_code != 200:
                log.warning("CMC Pro latest → HTTP %s", r.status_code)
                break
            payload = r.json()
            status = payload.get("status") or {}
            if status.get("error_code") not in (0, None):
                log.warning("CMC Pro error: %s", status)
                break
            rows = _parse_pro_listing(payload, convert)
        except Exception as e:
            log.warning("CMC Pro latest failed: %s", e)
            break
        if not rows:
            break
        all_rows.extend(rows)
        if len(rows) < limit:
            break
        start += limit
    return all_rows


def _parse_listing(payload: dict, convert: str) -> list[dict]:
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
    convert_param = _cmc_convert(convert)
    cols = [
        "SECID", "SHORTNAME", "PRICE", "VALTODAY", "CHANGE_24H",
        "CMC_ID", "RANK", "LOGO", "SLUG", "CATEGORIES", "MARKET_CAP", "DATE_ADDED",
    ]

    api_key = _get_cmc_api_key()
    all_rows: list[dict] = []
    if api_key:
        all_rows = _fetch_pro_listings_latest(api_key, convert=convert_param, max_coins=max_coins)
        if all_rows:
            log.info("CMC current: Pro API, %d монет", len(all_rows))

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
# ИСТОРИЧЕСКИЙ СНИМОК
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
        if not isinstance(quote, dict):
            continue
        q = quote.get(convert_u) or quote.get("USD") or {}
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

        try:
            rows.append({
                "SECID": symbol,
                "PRICE": float(price),
                "SHORTNAME": c.get("name") or symbol,
                "CMC_ID": cid,
                "RANK": rank_int,
                "LOGO": logo or "",
                "SLUG": c.get("slug") or symbol.lower(),
            })
        except (TypeError, ValueError):
            continue
    return rows


def _fetch_historical_v1(date_iso: str, convert: str = "USD", max_coins: int = 1000) -> list[dict]:
    convert_param = _cmc_convert(convert)
    all_rows: list[dict] = []
    seen: set[str] = set()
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
                log.warning("CMC v1 hist (%s) → HTTP %s", date_iso, r.status_code)
                break
            payload = r.json()
            status = payload.get("status") or {}
            if status.get("error_code") not in (0, None):
                log.warning("CMC v1 status error: %s", status)
                break
            rows = _parse_v1_historical(payload, convert=convert_param)
        except Exception as e:
            log.warning("CMC v1 hist failed: %s", e)
            break
        if not rows:
            break
        new_rows = [x for x in rows if x["SECID"] not in seen]
        if not new_rows:
            break
        for x in new_rows:
            seen.add(x["SECID"])
        all_rows.extend(new_rows)
        if len(rows) < limit:
            break
        start += limit
    return all_rows


def _parse_v3_historical(payload: dict | list, convert_id: int = 2781) -> list[dict]:
    """Поддерживает {data: [...]} и {data: {cryptoCurrencyList: [...]}}."""
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, dict):
            data = data.get("cryptoCurrencyList") or data.get("cryptoCurrency") or []
    elif isinstance(payload, list):
        data = payload
    else:
        data = []

    if not isinstance(data, list):
        return []

    rows = []
    for c in data:
        symbol = str(c.get("symbol", "")).upper().strip()
        if not symbol:
            continue

        price = None
        quotes = c.get("quotes") or c.get("quote")
        if isinstance(quotes, list):
            for q in quotes:
                if q.get("convertId") == convert_id or str(q.get("name", "")).upper() == "USD":
                    price = q.get("price")
                    break
        elif isinstance(quotes, dict):
            q = quotes.get("USD") or {}
            price = q.get("price")

        if price is None:
            continue

        rank_raw = c.get("cmcRank") or c.get("rank") or c.get("cmc_rank")
        try:
            rank_int = int(rank_raw) if rank_raw is not None else None
        except (TypeError, ValueError):
            rank_int = None

        cid = c.get("id")
        logo = c.get("logo") or (
            f"https://s2.coinmarketcap.com/static/img/coins/64x64/{cid}.png" if cid else ""
        )

        try:
            rows.append({
                "SECID": symbol,
                "PRICE": float(price),
                "SHORTNAME": c.get("name") or symbol,
                "CMC_ID": cid,
                "RANK": rank_int,
                "LOGO": logo or "",
                "SLUG": c.get("slug") or symbol.lower(),
            })
        except (TypeError, ValueError):
            continue
    return rows


def _fetch_historical_v3(date_iso: str, convert: str = "USD", max_coins: int = 1000) -> list[dict]:
    """
    Пагинация внутреннего API CMC /listings/historical.
    API отдаёт максимум 100 монет за запрос → крутим start=1, 101, 201, ...
    Останавливаемся, когда:
      - сервер вернул пустой список
      - все SECID в ответе уже встречались (дубликаты)
      - достигли max_coins
    """
    if _cmc_convert(convert) != "USD":
        return []

    all_rows: list[dict] = []
    seen: set[str] = set()
    page_size = 100
    start = 1
    max_iterations = (max_coins // page_size) + 5

    for it in range(max_iterations):
        if start > max_coins:
            break

        try:
            r = _session.get(
                CMC_HIST_V3_URL,
                params={
                    "date": date_iso,
                    "start": start,
                    "limit": page_size,
                    "convertId": 2781,
                },
                timeout=20,
            )
            if r.status_code != 200:
                log.warning("CMC v3 hist (%s) start=%d → HTTP %s", date_iso, start, r.status_code)
                break
            rows = _parse_v3_historical(r.json(), convert_id=2781)
        except Exception as e:
            log.warning("CMC v3 hist start=%d failed: %s", start, e)
            break

        if not rows:
            log.info("CMC v3 hist: start=%d — пусто, стоп (всего %d)", start, len(all_rows))
            break

        new_rows = [x for x in rows if x["SECID"] not in seen]
        if not new_rows:
            log.info("CMC v3 hist: start=%d — только дубли, стоп (всего %d)", start, len(all_rows))
            break

        for x in new_rows:
            seen.add(x["SECID"])
        all_rows.extend(new_rows)

        log.info("CMC v3 hist: start=%d → +%d новых, всего %d",
                 start, len(new_rows), len(all_rows))

        # небольшая пауза между страницами, чтобы не ловить 429
        if it > 0:
            time.sleep(0.1)

        start += page_size

    log.info("CMC v3 hist (%s): итого %d монет", date_iso, len(all_rows))
    return all_rows


def _fetch_historical_pro(date_iso: str, convert: str = "USD", max_coins: int = 1000) -> list[dict]:
    """Pro API /listings/historical — Business+ тариф."""
    api_key = _get_cmc_api_key()
    if not api_key:
        return []
    headers = {"X-CMC_PRO_API_KEY": api_key, "Accept": "application/json"}
    all_rows: list[dict] = []
    start, limit = 1, 5000
    while start <= max_coins:
        try:
            r = _session.get(
                CMC_PRO_HIST_URL,
                headers=headers,
                params={"date": date_iso, "start": start, "limit": limit, "convert": convert.upper()},
                timeout=25,
            )
            if r.status_code != 200:
                log.warning("CMC Pro hist (%s) → HTTP %s", date_iso, r.status_code)
                break
            payload = r.json()
            status = payload.get("status") or {}
            if status.get("error_code") not in (0, None):
                log.warning("CMC Pro hist status error: %s", status)
                break
            rows = _parse_pro_listing(payload, convert=convert)
        except Exception as e:
            log.warning("CMC Pro hist failed: %s", e)
            break
        if not rows:
            break
        all_rows.extend(rows)
        if len(rows) < limit:
            break
        start += limit
    return all_rows


# ---------- HTML fallback ----------
def _parse_html_table(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "lxml")
    rows: list[dict] = []
    trs = soup.select("tbody tr.cmc-table-row") or soup.select("tbody tr")

    for tr in trs:
        tds = tr.find_all("td")
        if len(tds) < 5:
            continue

        def _cell(cls_suffix: str, fallback_idx: int):
            td = tr.find("td", class_=lambda c: c and (
                cls_suffix in " ".join(c) if isinstance(c, list) else cls_suffix in c
            ))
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


def _extract_coin_list_recursive(obj: Any) -> list[dict] | None:
    if isinstance(obj, list):
        if obj and isinstance(obj[0], dict) and "symbol" in obj[0] and (
            "quote" in obj[0] or "quotes" in obj[0]
        ):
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


def _rows_from_generic(coins: list[dict], convert: str = "USD") -> list[dict]:
    convert_u = convert.upper()
    rows = []
    for c in coins:
        symbol = str(c.get("symbol", "")).upper().strip()
        if not symbol:
            continue
        price = None
        q = c.get("quote")
        if isinstance(q, dict):
            for k in (convert_u, "USD", "USDT"):
                if k in q and isinstance(q[k], dict):
                    price = q[k].get("price")
                    if price is not None:
                        break
        if price is None and isinstance(c.get("quotes"), list):
            for qq in c["quotes"]:
                if str(qq.get("name", "")).upper() in (convert_u, "USD") or qq.get("convertId") == 2781:
                    price = qq.get("price")
                    if price is not None:
                        break
        if price is None:
            continue

        rank_raw = c.get("cmcRank") or c.get("cmc_rank") or c.get("rank")
        try:
            rank_int = int(rank_raw) if rank_raw is not None else None
        except (TypeError, ValueError):
            rank_int = None

        cid = c.get("id")
        logo = c.get("logo") or (
            f"https://s2.coinmarketcap.com/static/img/coins/64x64/{cid}.png" if cid else ""
        )
        try:
            rows.append({
                "SECID": symbol,
                "PRICE": float(price),
                "SHORTNAME": c.get("name") or symbol,
                "CMC_ID": cid,
                "RANK": rank_int,
                "LOGO": logo or "",
                "SLUG": c.get("slug") or symbol.lower(),
            })
        except (TypeError, ValueError):
            continue
    return rows


def _parse_next_data(html: str, convert: str = "USD") -> list[dict]:
    soup = BeautifulSoup(html, "lxml")
    script = soup.find("script", id="__NEXT_DATA__")
    if script and script.string:
        try:
            payload = json.loads(script.string)
            coins = _extract_coin_list_recursive(payload)
            if coins:
                return _rows_from_generic(coins, convert=convert)
        except Exception as e:
            log.warning("CMC __NEXT_DATA__ parse error: %s", e)
    return []


def _parse_next_flight(html: str, convert: str = "USD") -> list[dict]:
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
    for m in re.finditer(r'"symbol"\s*:\s*"([^"]+)"', text):
        sym = m.group(1).upper().strip()
        if not sym or len(sym) > 20:
            continue
        start = max(0, m.start() - 500)
        end = min(len(text), m.end() + 2000)
        chunk = text[start:end]

        mp = re.search(r'"price"\s*:\s*([0-9.eE+\-]+)', chunk)
        if not mp:
            continue
        try:
            price_val = float(mp.group(1))
        except ValueError:
            continue
        if price_val <= 0:
            continue

        mn = re.search(r'"name"\s*:\s*"([^"]+)"', chunk)
        mr = re.search(r'"(?:cmcRank|cmc_rank|rank)"\s*:\s*(\d+)', chunk)
        mi = re.search(r'"id"\s*:\s*(\d+)', chunk)

        rows.append({
            "SECID": sym,
            "PRICE": price_val,
            "SHORTNAME": mn.group(1) if mn else sym,
            "CMC_ID": int(mi.group(1)) if mi else None,
            "RANK": int(mr.group(1)) if mr else None,
            "LOGO": f"https://s2.coinmarketcap.com/static/img/coins/64x64/{mi.group(1)}.png" if mi else "",
            "SLUG": sym.lower(),
        })

    seen = set()
    unique = []
    for r in rows:
        if r["SECID"] in seen:
            continue
        seen.add(r["SECID"])
        unique.append(r)
    return unique


def _fetch_historical_html(date_iso: str, convert: str = "USD", max_pages: int = 10) -> list[dict]:
    date_compact = date_iso.replace("-", "")
    base_url = CMC_HIST_HTML.format(date_compact=date_compact)
    convert_param = _cmc_convert(convert)

    try:
        r = _session.get(base_url, timeout=30)
        if r.status_code != 200:
            log.warning("CMC HTML page 1 (%s) → HTTP %s", date_iso, r.status_code)
            return []
        html = r.text
    except Exception as e:
        log.warning("CMC HTML page 1 failed: %s", e)
        return []

    rows = _parse_next_data(html, convert=convert_param)
    if rows and len(rows) >= 100:
        return rows

    rows = _parse_next_flight(html, convert=convert_param)
    if rows and len(rows) >= 100:
        return rows

    all_rows: list[dict] = []
    seen_syms: set[str] = set()
    for x in _parse_html_table(html):
        seen_syms.add(x["SECID"])
        all_rows.append(x)

    for page in range(2, max_pages + 1):
        params = []
        if convert_param != "USD":
            params.append(f"convert={convert_param}")
        params.append(f"page={page}")
        url = base_url + "?" + "&".join(params)

        try:
            r = _session.get(url, timeout=30)
            if r.status_code != 200:
                break
            page_rows = _parse_html_table(r.text)
        except Exception:
            break

        if not page_rows:
            break
        new_rows = [x for x in page_rows if x["SECID"] not in seen_syms]
        if not new_rows:
            break
        for x in new_rows:
            seen_syms.add(x["SECID"])
        all_rows.extend(new_rows)

    return all_rows


def fetch_cmc_historical_snapshot(
    date_iso: str, convert: str = "USD", max_coins: int = 1000
) -> pd.DataFrame:
    """
    Цены на дату. Пробуем все источники, берём самый полный.
    v3 — основной (пагинация), v1/Pro/HTML — как fallback.
    """
    convert_param = _cmc_convert(convert)
    cols = ["SECID", "PRICE", "SHORTNAME", "CMC_ID", "RANK", "LOGO", "SLUG"]

    candidates: list[tuple[int, str, list[dict]]] = []

    # 1) v3 — основной для USD
    if convert_param == "USD":
        try:
            rows = _fetch_historical_v3(date_iso, convert="USD", max_coins=max_coins)
            if rows:
                log.info("CMC hist v3: %d монет", len(rows))
                candidates.append((len(rows), "v3", rows))
        except Exception as e:
            log.warning("v3 failed: %s", e)

    # 2) v1 — fallback
    try:
        rows = _fetch_historical_v1(date_iso, convert=convert_param, max_coins=max_coins)
        if rows:
            log.info("CMC hist v1: %d монет", len(rows))
            candidates.append((len(rows), "v1", rows))
    except Exception as e:
        log.warning("v1 failed: %s", e)

    # 3) Pro API
    try:
        rows = _fetch_historical_pro(date_iso, convert=convert_param, max_coins=max_coins)
        if rows:
            log.info("CMC hist pro: %d монет", len(rows))
            candidates.append((len(rows), "pro", rows))
    except Exception as e:
        log.warning("pro failed: %s", e)

    # 4) HTML — если всё остальное дало < 100 монет
    best_so_far = max((c[0] for c in candidates), default=0)
    if best_so_far < 100:
        try:
            rows = _fetch_historical_html(date_iso, convert=convert_param, max_pages=10)
            if rows:
                log.info("CMC hist html: %d монет", len(rows))
                candidates.append((len(rows), "html", rows))
        except Exception as e:
            log.warning("html failed: %s", e)

    # Кросс-курс через USD для BTC/ETH
    if convert_param in ("BTC", "ETH") and not candidates:
        usd_rows = _fetch_historical_v3(date_iso, convert="USD", max_coins=max_coins)
        if not usd_rows:
            usd_rows = _fetch_historical_v1(date_iso, convert="USD", max_coins=max_coins)
        if usd_rows:
            base_price = next((r["PRICE"] for r in usd_rows if r["SECID"] == convert_param), None)
            if base_price and base_price > 0:
                converted = [{**r, "PRICE": float(r["PRICE"]) / base_price} for r in usd_rows]
                candidates.append((len(converted), "usd-converted", converted))

    if not candidates:
        log.warning("CMC historical (%s, %s): все источники пусты", date_iso, convert_param)
        return pd.DataFrame(columns=cols)

    candidates.sort(key=lambda x: x[0], reverse=True)
    n, source, rows = candidates[0]
    log.warning("CMC historical (%s, %s): выбран %s (%d монет)", date_iso, convert_param, source, n)

    df = pd.DataFrame(rows)
    for col in cols:
        if col not in df.columns:
            df[col] = None
    df = df[df["SECID"].astype(bool)]
    df = df[pd.to_numeric(df["PRICE"], errors="coerce") > 0]
    df = df.drop_duplicates(subset=["SECID"], keep="first").reset_index(drop=True)
    return df


def fetch_cmc_historical_map(date_iso: str, convert: str = "USD", max_coins: int = 1000) -> dict[str, float]:
    df = fetch_cmc_historical_snapshot(date_iso, convert=convert, max_coins=max_coins)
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
