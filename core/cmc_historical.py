# core/cmc_historical.py
"""
CoinMarketCap:
  - текущие цены/date_added → Pro API (если CMC_API_KEY) → data-api
  - исторический снимок:
      * listings/historical (основной, пагинация start=1,101,...)
      * Pro API (если дата в пределах тарифа)
      * HTML ru/en (fallback, 20 монет)
      * валидация: BTC/ETH vs текущие цены (отбраковка источников с текущими ценами)
  - подробный лог через get_cmc_debug_log()
"""

from __future__ import annotations

import datetime as _dt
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
CMC_HIST_LISTINGS_URL = "https://api.coinmarketcap.com/data-api/v3/cryptocurrency/listings/historical"
CMC_HIST_V1_URL = "https://web-api.coinmarketcap.com/v1/cryptocurrency/listings/historical"
CMC_OHLC_URL = "https://api.coinmarketcap.com/data-api/v3/cryptocurrency/ohlcv/historical"
CMC_HIST_HTML_RU = "https://coinmarketcap.com/ru/historical/{date_compact}/"
CMC_HIST_HTML_EN = "https://coinmarketcap.com/historical/{date_compact}/"
CMC_PRO_LATEST_URL = "https://pro-api.coinmarketcap.com/v1/cryptocurrency/listings/latest"
CMC_PRO_HIST_URL = "https://pro-api.coinmarketcap.com/v1/cryptocurrency/listings/historical"

# ─── Буфер отладки для UI ──────────────────────────────────────────────────
_DEBUG_LOG: list[str] = []


def clear_cmc_debug_log() -> None:
    _DEBUG_LOG.clear()


def get_cmc_debug_log() -> list[str]:
    return list(_DEBUG_LOG)


def _dbg(msg: str) -> None:
    line = f"[CMC_DEBUG] {msg}"
    _DEBUG_LOG.append(msg)
    if len(_DEBUG_LOG) > 500:
        del _DEBUG_LOG[:-500]
    print(line, flush=True)
    log.warning(line)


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


def _safe_float(x) -> float | None:
    if x is None:
        return None
    try:
        s = str(x).strip().replace(",", "").replace("\u00a0", "")
        return float(s)
    except (TypeError, ValueError):
        return None


def _is_recent_date(date_iso: str, days: int = 30) -> bool:
    try:
        dt = _dt.datetime.strptime(date_iso[:10], "%Y-%m-%d")
        return abs((_dt.datetime.now() - dt).days) < days
    except Exception:
        return False


def _validate_historical_rows(
    rows: list[dict], current_prices: dict, date_iso: str, label: str
) -> bool:
    """Отбраковывает источники, вернувшие текущие цены вместо исторических."""
    if not rows:
        return False
    if _is_recent_date(date_iso):
        _dbg(f"{label}: дата {date_iso} свежая (<30дн.) — валидация пропущена")
        return True
    if not current_prices:
        _dbg(f"{label}: нет current_prices — принимаю как есть")
        return True

    for ref in ("BTC", "ETH"):
        hist_row = next((r for r in rows if r["SECID"] == ref), None)
        curr_price = current_prices.get(ref)
        if not hist_row or not curr_price or curr_price <= 0:
            continue
        hist_price = float(hist_row.get("PRICE") or 0)
        if hist_price <= 0:
            continue
        diff_pct = abs(hist_price - curr_price) / curr_price * 100.0
        if diff_pct < 5.0:
            _dbg(
                f"{label}: ОТКЛОНЁН — {ref} hist={hist_price:.4f} ≈ "
                f"current={curr_price:.4f} (diff {diff_pct:.1f}%, это текущие цены)"
            )
            return False
    _dbg(f"{label}: валидация пройдена (BTC/ETH отличаются от текущих)")
    return True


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
                _dbg(f"Pro latest HTTP {r.status_code}: {r.text[:200]}")
                break
            payload = r.json()
            status = payload.get("status") or {}
            if status.get("error_code") not in (0, None):
                _dbg(f"Pro latest error: {status}")
                break
            rows = _parse_pro_listing(payload, convert)
        except Exception as e:
            _dbg(f"Pro latest exception: {e}")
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
            _dbg(f"Current: Pro API, {len(all_rows)} монет")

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
                    _dbg(f"Current listing HTTP {r.status_code}: {r.text[:200]}")
                    break
                rows = _parse_listing(r.json(), convert_param)
            except Exception as e:
                _dbg(f"Current listing exception: {e}")
                break
            if not rows:
                break
            all_rows.extend(rows)
            if len(rows) < limit:
                break
            start += limit
        if all_rows:
            _dbg(f"Current: data-api, {len(all_rows)} монет")

    if not all_rows:
        return pd.DataFrame(columns=cols)

    df = pd.DataFrame(all_rows)
    for col in cols:
        if col not in df.columns:
            df[col] = ""
    df = df[df["SECID"].astype(bool)]
    return df.drop_duplicates(subset=["SECID"], keep="first").reset_index(drop=True)


# ============================================================
# ИСТОРИЧЕСКИЙ СНИМОК — УСТОЙЧИВЫЙ ПАРСЕР
# ============================================================
def _extract_price_from_coin(c: dict, convert_id: int = 2781) -> float | None:
    """
    Устойчиво извлекает цену из объекта монеты CMC.
    Поддерживает:
      - quotes / quote как list или dict
      - ключи USD/USDT/2781 в любом регистре
      - convertId как int или str
      - fallback: любой price внутри quotes/quote
      - fallback: price / priceUSD / price_usd
      - fallback: рекурсивный поиск price до глубины 3
    """
    cid_str = str(convert_id)

    for qkey in ("quotes", "quote"):
        qobj = c.get(qkey)
        if qobj is None:
            continue

        if isinstance(qobj, list):
            # 1) точное совпадение
            for q in qobj:
                if not isinstance(q, dict):
                    continue
                q_cid = q.get("convertId")
                q_name = str(q.get("name", "") or q.get("symbol", "")).upper()
                if (q_cid is not None and str(q_cid) == cid_str) or q_name in ("USD", "USDT"):
                    p = _safe_float(q.get("price"))
                    if p is not None:
                        return p
            # 2) любой price
            for q in qobj:
                if isinstance(q, dict):
                    p = _safe_float(q.get("price"))
                    if p is not None:
                        return p

        elif isinstance(qobj, dict):
            # 1) ключ совпадает
            for k, v in qobj.items():
                ku = str(k).upper()
                if ku in ("USD", "USDT", cid_str.upper()):
                    if isinstance(v, dict):
                        p = _safe_float(v.get("price"))
                        if p is not None:
                            return p
                    else:
                        p = _safe_float(v)
                        if p is not None:
                            return p
            # 2) любое значение с price
            for k, v in qobj.items():
                if isinstance(v, dict):
                    p = _safe_float(v.get("price"))
                    if p is not None:
                        return p

    # прямые поля
    for f in ("price", "priceUSD", "price_usd", "priceUsd"):
        p = _safe_float(c.get(f))
        if p is not None:
            return p

    # рекурсивный поиск price
    def _find_price(obj, depth=0):
        if depth > 3:
            return None
        if isinstance(obj, dict):
            if "price" in obj:
                p = _safe_float(obj.get("price"))
                if p is not None:
                    return p
            for v in obj.values():
                p = _find_price(v, depth + 1)
                if p is not None:
                    return p
        elif isinstance(obj, list):
            for it in obj:
                p = _find_price(it, depth + 1)
                if p is not None:
                    return p
        return None

    return _find_price(c)


def _parse_historical_universal(payload: Any, convert_id: int = 2781) -> list[dict]:
    """Универсальный парсер: list / {data: [...]} / {data: {cryptoCurrencyList: [...]}}."""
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
        if not isinstance(c, dict):
            continue
        symbol = str(c.get("symbol", "")).upper().strip()
        if not symbol:
            continue

        price = _extract_price_from_coin(c, convert_id=convert_id)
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


def _describe_payload_structure(payload: Any) -> str:
    """Краткое описание структуры ответа для отладки."""
    try:
        if isinstance(payload, dict):
            d = payload.get("data")
            if isinstance(d, list) and d:
                first = d[0]
                if isinstance(first, dict):
                    return (
                        f"data[0] keys={list(first.keys())[:20]}, "
                        f"quotes={str(first.get('quotes') or first.get('quote'))[:150]}"
                    )
            return f"payload keys={list(payload.keys())[:20]}"
        if isinstance(payload, list) and payload:
            first = payload[0]
            if isinstance(first, dict):
                return (
                    f"list[0] keys={list(first.keys())[:20]}, "
                    f"quotes={str(first.get('quotes') or first.get('quote'))[:150]}"
                )
    except Exception as e:
        return f"describe error: {e}"
    return "unknown structure"


def _fetch_paginated_variant(
    label: str,
    url: str,
    base_params: dict,
    max_coins: int = 1000,
    headers: dict | None = None,
) -> list[dict]:
    """Пагинация start=1, 101, ... для одного варианта запроса."""
    all_rows: list[dict] = []
    seen: set[str] = set()
    page_size = 100
    start = 1
    max_iterations = (max_coins // page_size) + 2

    for it in range(max_iterations):
        params = dict(base_params)
        params["start"] = start
        params["limit"] = page_size

        try:
            r = _session.get(url, headers=headers, params=params, timeout=20)
        except Exception as e:
            _dbg(f"{label} start={start} EXCEPTION: {e}")
            break

        if r.status_code != 200:
            _dbg(
                f"{label} start={start} HTTP {r.status_code} "
                f"url={r.url} body={r.text[:250]!r}"
            )
            if it == 0:
                return []
            break

        text = r.text or ""
        try:
            payload = r.json()
        except Exception as e:
            _dbg(f"{label} start={start} JSON error: {e}, body={text[:250]!r}")
            if it == 0:
                return []
            break

        rows = _parse_historical_universal(payload)
        if it == 0:
            keys = list(payload.keys()) if isinstance(payload, dict) else type(payload).__name__
            _dbg(f"{label} start=1 HTTP 200, len={len(text)}, parsed={len(rows)}, keys={keys}")
            if not rows:
                _dbg(f"{label} structure: {_describe_payload_structure(payload)}")
        else:
            _dbg(f"{label} start={start} HTTP 200, parsed={len(rows)}")

        if not rows:
            if it == 0:
                _dbg(f"{label} body sample: {text[:300]!r}")
            break

        new_rows = [x for x in rows if x["SECID"] not in seen]
        if not new_rows:
            _dbg(f"{label} start={start}: только дубли → стоп (total={len(all_rows)})")
            break

        for x in new_rows:
            seen.add(x["SECID"])
        all_rows.extend(new_rows)

        if len(rows) < page_size:
            _dbg(f"{label}: получено меньше limit ({len(rows)} < {page_size}) → конец")
            break

        start += page_size
        time.sleep(0.1)

    if all_rows:
        _dbg(f"{label}: ИТОГО {len(all_rows)} монет")
    return all_rows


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
        price = _extract_price_from_coin(c, convert_id=2781)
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


def _parse_next_data(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "lxml")
    script = soup.find("script", id="__NEXT_DATA__")
    if script and script.string:
        try:
            payload = json.loads(script.string)
            coins = _extract_coin_list_recursive(payload)
            if coins:
                return _rows_from_generic(coins)
        except Exception as e:
            _dbg(f"__NEXT_DATA__ parse error: {e}")
    return []


def _parse_next_flight(html: str) -> list[dict]:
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


def _fetch_historical_all_sources(
    date_iso: str, current_prices: dict | None = None, max_coins: int = 1000
) -> list[dict]:
    current_prices = current_prices or {}
    date_compact = date_iso.replace("-", "")
    sources: list[tuple[str, list[dict]]] = []

    def _try_add(name: str, rows: list[dict]) -> None:
        if not rows:
            return
        if _validate_historical_rows(rows, current_prices, date_iso, name):
            sources.append((name, rows))
        else:
            _dbg(f"{name}: пропущен после валидации (всего {len(rows)} монет)")

    # 1) listings/historical — основной источник
    for label, params in [
        ("listings/historical?convertId=2781", {"date": date_iso, "convertId": 2781}),
        ("listings/historical?convert=USD", {"date": date_iso, "convert": "USD"}),
    ]:
        rows = _fetch_paginated_variant(label, CMC_HIST_LISTINGS_URL, params, max_coins)
        _try_add(label, rows)

    # 2) web-api v1 legacy
    try:
        r = _session.get(
            CMC_HIST_V1_URL,
            params={
                "date": date_iso,
                "start": 1,
                "limit": 5000,
                "convert": "USD",
                "cryptoType": "all",
                "tagType": "all",
                "audited": "false",
            },
            timeout=25,
        )
        if r.status_code == 200:
            rows = _parse_historical_universal(r.json())
            _dbg(f"web-api v1 HTTP 200, parsed={len(rows)}")
            _try_add("web-api-v1", rows)
        else:
            _dbg(f"web-api v1 HTTP {r.status_code}: {r.text[:200]!r}")
    except Exception as e:
        _dbg(f"web-api v1 EXCEPTION: {e}")

    # 3) Pro API historical (если в пределах тарифа)
    api_key = _get_cmc_api_key()
    if api_key:
        try:
            r = _session.get(
                CMC_PRO_HIST_URL,
                headers={"X-CMC_PRO_API_KEY": api_key, "Accept": "application/json"},
                params={"date": date_iso, "start": 1, "limit": 5000, "convert": "USD"},
                timeout=25,
            )
            if r.status_code == 200:
                payload = r.json()
                status = payload.get("status") or {}
                if status.get("error_code") not in (0, None):
                    _dbg(f"Pro hist status error: {status}")
                else:
                    rows = _parse_pro_listing(payload, convert="USD")
                    _dbg(f"Pro hist HTTP 200, parsed={len(rows)}")
                    _try_add("pro-hist", rows)
            else:
                _dbg(f"Pro hist HTTP {r.status_code}: {r.text[:200]!r}")
        except Exception as e:
            _dbg(f"Pro hist EXCEPTION: {e}")

    # 4) HTML fallback (ru, en)
    for label, tpl in [("html-ru", CMC_HIST_HTML_RU), ("html-en", CMC_HIST_HTML_EN)]:
        url = tpl.format(date_compact=date_compact)
        try:
            r = _session.get(url, timeout=30)
            _dbg(f"{label} {url} → HTTP {r.status_code}, len={len(r.text)}")
            if r.status_code != 200:
                continue
            html = r.text

            rows = _parse_next_data(html)
            _dbg(f"{label} __NEXT_DATA__: {len(rows)}")
            if not rows:
                rows = _parse_next_flight(html)
                _dbg(f"{label} __next_f: {len(rows)}")
            if not rows:
                rows = _parse_html_table(html)
                _dbg(f"{label} table page1: {len(rows)}")
                if rows:
                    seen = {x["SECID"] for x in rows}
                    for page in range(2, 11):
                        pr = _session.get(url, params={"page": page}, timeout=30)
                        if pr.status_code != 200:
                            _dbg(f"{label} table page={page} HTTP {pr.status_code}")
                            break
                        prows = _parse_html_table(pr.text)
                        newr = [x for x in prows if x["SECID"] not in seen]
                        _dbg(f"{label} table page={page}: parsed={len(prows)}, new={len(newr)}")
                        if not newr:
                            break
                        for x in newr:
                            seen.add(x["SECID"])
                        rows.extend(newr)
            _try_add(label, rows)
        except Exception as e:
            _dbg(f"{label} EXCEPTION: {e}")

    if not sources:
        _dbg(f"ИТОГ {date_iso}: ВСЕ ИСТОЧНИКИ ОТКЛОНЕНЫ ИЛИ ПУСТЫ")
        return []

    sources.sort(key=lambda x: len(x[1]), reverse=True)
    _dbg("Валидные источники: " + ", ".join(f"{name}={len(rows)}" for name, rows in sources))

    merged: dict[str, dict] = {}
    for name, rows in sources:
        for r in rows:
            if r["SECID"] not in merged:
                merged[r["SECID"]] = r

    _dbg(f"ИТОГ {date_iso}: {len(merged)} уникальных монет (база: {sources[0][0]})")
    return list(merged.values())[:max_coins]


def fetch_cmc_historical_snapshot(
    date_iso: str,
    convert: str = "USD",
    max_coins: int = 1000,
    current_prices: dict | None = None,
) -> pd.DataFrame:
    clear_cmc_debug_log()
    convert_param = _cmc_convert(convert)
    cols = ["SECID", "PRICE", "SHORTNAME", "CMC_ID", "RANK", "LOGO", "SLUG"]

    _dbg(
        f"fetch_cmc_historical_snapshot(date={date_iso}, convert={convert}->{convert_param}, "
        f"max_coins={max_coins}, current_prices={current_prices})"
    )

    rows = _fetch_historical_all_sources(
        date_iso, current_prices=current_prices, max_coins=max_coins
    )

    if not rows:
        return pd.DataFrame(columns=cols)

    df = pd.DataFrame(rows)
    for col in cols:
        if col not in df.columns:
            df[col] = None
    df = df[df["SECID"].astype(bool)]
    df = df[pd.to_numeric(df["PRICE"], errors="coerce") > 0]
    df = df.drop_duplicates(subset=["SECID"], keep="first").reset_index(drop=True)
    return df


def fetch_cmc_historical_map(
    date_iso: str,
    convert: str = "USD",
    max_coins: int = 1000,
    current_prices: dict | None = None,
) -> dict[str, float]:
    df = fetch_cmc_historical_snapshot(
        date_iso, convert=convert, max_coins=max_coins, current_prices=current_prices
    )
    if df.empty:
        return {}
    return dict(zip(df["SECID"].astype(str), df["PRICE"].astype(float)))


# ============================================================
# OHLC (не используется по умолчанию)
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
