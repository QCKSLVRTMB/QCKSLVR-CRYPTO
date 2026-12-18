# core/cmc_historical.py
"""
CoinMarketCap:
  - текущие цены/date_added → Pro API (если CMC_API_KEY) → data-api
  - исторический снимок → внутренний API с пагинацией start/limit=100 (до 1000 монет)
      1) https://api.coinmarketcap.com/api/data-api/v3/cryptocurrency/listings/historical
      2) Pro API /v1/cryptocurrency/listings/historical (если Business+)
      3) web-api.coinmarketcap.com/v1/cryptocurrency/listings/historical (legacy)
  - OHLC для W-формаций → data-api /ohlcv/historical (не используется по умолчанию)
"""

from __future__ import annotations

import logging
import re
import time

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

log = logging.getLogger(__name__)

CMC_LIST_URL = "https://api.coinmarketcap.com/data-api/v3/cryptocurrency/listing"
CMC_HIST_INTERNAL_URL = "https://api.coinmarketcap.com/api/data-api/v3/cryptocurrency/listings/historical"
CMC_HIST_V3_URL = "https://api.coinmarketcap.com/data-api/v3/cryptocurrency/listings/historical"
CMC_HIST_V1_URL = "https://web-api.coinmarketcap.com/v1/cryptocurrency/listings/historical"
CMC_OHLC_URL = "https://api.coinmarketcap.com/data-api/v3/cryptocurrency/ohlcv/historical"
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
def _parse_historical_universal(payload, convert_id: int = 2781) -> list[dict]:
    """
    Универсальный парсер ответа исторического API:
      - list монет
      - {data: [...]}
      - {data: {cryptoCurrencyList: [...]}}
      - {cryptoCurrencyList: [...]}
    """
    data = None
    if isinstance(payload, list):
        data = payload
    elif isinstance(payload, dict):
        d = payload.get("data")
        if isinstance(d, list):
            data = d
        elif isinstance(d, dict):
            data = d.get("cryptoCurrencyList") or d.get("cryptoCurrency") or []
        if not data:
            data = payload.get("cryptoCurrencyList") or payload.get("cryptoCurrency") or []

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
                if q.get("convertId") == convert_id or str(q.get("name", "")).upper() in ("USD", "USDT"):
                    price = q.get("price")
                    if price is not None:
                        break
        elif isinstance(quotes, dict):
            for k in ("USD", "USDT"):
                q = quotes.get(k)
                if isinstance(q, dict) and q.get("price") is not None:
                    price = q.get("price")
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


def _fetch_historical_internal(
    date_iso: str, convert: str = "USD", max_coins: int = 1000
) -> list[dict]:
    """
    Основной путь: внутренний API CMC с пагинацией start/limit=100.
    Пробуем по очереди:
      1) /api/data-api/v3/cryptocurrency/listings/historical (новый путь)
      2) /data-api/v3/cryptocurrency/listings/historical (старый путь)
    Останавливаемся на первом, который отдал > 100 монет.
    """
    if _cmc_convert(convert) != "USD":
        return []

    for url in (CMC_HIST_INTERNAL_URL, CMC_HIST_V3_URL):
        all_rows: list[dict] = []
        seen: set[str] = set()
        page_size = 100
        start = 1
        max_iterations = (max_coins // page_size) + 5
        worked = True

        for it in range(max_iterations):
            if start > max_coins:
                break

            try:
                r = _session.get(
                    url,
                    params={
                        "date": date_iso,
                        "start": start,
                        "limit": page_size,
                        "convertId": 2781,
                    },
                    timeout=20,
                )
                if r.status_code != 200:
                    log.warning("CMC internal hist %s (start=%d) → HTTP %s",
                                url.split("/")[-1], start, r.status_code)
                    worked = False
                    break
                payload = r.json()
            except Exception as e:
                log.warning("CMC internal hist start=%d failed: %s", start, e)
                worked = False
                break

            rows = _parse_historical_universal(payload, convert_id=2781)
            if not rows:
                log.info("CMC internal hist: start=%d — пусто", start)
                break

            new_rows = [x for x in rows if x["SECID"] not in seen]
            if not new_rows:
                log.info("CMC internal hist: start=%d — только дубли (всего %d)",
                         start, len(all_rows))
                break

            for x in new_rows:
                seen.add(x["SECID"])
            all_rows.extend(new_rows)

            log.info("CMC internal hist: start=%d → +%d, всего %d",
                     start, len(new_rows), len(all_rows))

            if it > 0:
                time.sleep(0.1)
            start += page_size

        if worked and all_rows:
            log.info("CMC internal hist (%s): итого %d", date_iso, len(all_rows))
            return all_rows
        else:
            log.warning("CMC internal hist: путь %s не сработал, пробуем следующий",
                        url.split("/")[-1])

    return []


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
            rows = _parse_historical_universal(payload, convert_id=2781)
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


def _fetch_historical_pro(date_iso: str, convert: str = "USD", max_coins: int = 1000) -> list[dict]:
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


def fetch_cmc_historical_snapshot(
    date_iso: str, convert: str = "USD", max_coins: int = 1000
) -> pd.DataFrame:
    """
    Цены на дату. Основной — внутренний API с пагинацией (start=1,101,201,...).
    Fallback: Pro → v1.
    """
    convert_param = _cmc_convert(convert)
    cols = ["SECID", "PRICE", "SHORTNAME", "CMC_ID", "RANK", "LOGO", "SLUG"]

    candidates: list[tuple[int, str, list[dict]]] = []

    # 1) Внутренний API (пагинация)
    if convert_param == "USD":
        try:
            rows = _fetch_historical_internal(date_iso, convert="USD", max_coins=max_coins)
            if rows:
                candidates.append((len(rows), "internal", rows))
        except Exception as e:
            log.warning("internal failed: %s", e)

    # 2) Pro API (если Business+)
    try:
        rows = _fetch_historical_pro(date_iso, convert=convert_param, max_coins=max_coins)
        if rows:
            candidates.append((len(rows), "pro", rows))
    except Exception as e:
        log.warning("pro failed: %s", e)

    # 3) v1 legacy
    try:
        rows = _fetch_historical_v1(date_iso, convert=convert_param, max_coins=max_coins)
        if rows:
            candidates.append((len(rows), "v1", rows))
    except Exception as e:
        log.warning("v1 failed: %s", e)

    # Кросс-курс через USD для BTC/ETH
    if convert_param in ("BTC", "ETH") and not candidates:
        usd_rows = _fetch_historical_internal(date_iso, convert="USD", max_coins=max_coins)
        if not usd_rows:
            usd_rows = _fetch_historical_pro(date_iso, convert="USD", max_coins=max_coins)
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
    log.warning("CMC historical (%s, %s): выбран %s (%d монет)",
                date_iso, convert_param, source, n)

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
# OHLC ДЛЯ W-ФОРМАЦИЙ (не используется по умолчанию)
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
