# core/cmc_historical.py
"""
Загрузка исторического снимка CoinMarketCap на дату экстремума.
Источник: внутренний JSON API (без ключа).

Возвращает DataFrame с колонками:
  SECID  — тикер (BTC, ETH, ...)
  PRICE  — цена на дату (USD)
  NAME   — название
  CMC_ID — id монеты в CMC
"""

from __future__ import annotations

import logging

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

log = logging.getLogger(__name__)

CMC_BASE = "https://api.coinmarketcap.com/data-api/v3/cryptocurrency/listing/historical"
CMC_ALT = "https://web-api.coinmarketcap.com/v1/cryptocurrency/listings/historical"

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


def _fetch_page(date_iso: str, start: int, limit: int, convert: str) -> dict | None:
    """Один запрос к внутреннему API CMC."""
    params = {
        "date": date_iso,       # YYYY-MM-DD
        "start": start,         # 1-indexed
        "limit": limit,
        "convert": convert.upper(),
    }
    try:
        r = _session.get(CMC_BASE, params=params, timeout=20)
        r.raise_for_status()
        return r.json()
    except requests.HTTPError as e:
        log.warning("CMC HTTP error (%s): %s", r.status_code, e)
        return None
    except Exception as e:
        log.warning("CMC request failed: %s", e)
        return None


def _parse_list(payload: dict, convert: str) -> list[dict]:
    """Достаёт cryptoCurrencyList из ответа API."""
    data = payload.get("data", {}) or {}
    coins = data.get("cryptoCurrencyList") or data.get("cryptoCurrency") or []
    rows = []
    for c in coins:
        quotes = c.get("quotes") or c.get("quote") or {}
        # Формат 1: quotes = [{'name':'USD','price':123.4}, ...]
        price = None
        if isinstance(quotes, list):
            for q in quotes:
                if str(q.get("name", "")).upper() == convert.upper():
                    price = q.get("price") or q.get("price_usd")
                    break
            if price is None:
                # fallback: первая цена в списке
                for q in quotes:
                    price = q.get("price") or q.get("price_usd")
                    if price is not None:
                        break
        # Формат 2: quotes = {'USD': {'price': 123.4}}
        elif isinstance(quotes, dict):
            q = quotes.get(convert.upper()) or quotes.get("USD") or {}
            price = q.get("price")

        if price is None:
            continue
        try:
            rows.append({
                "SECID": str(c.get("symbol", "")).upper().strip(),
                "PRICE": float(price),
                "NAME": c.get("name"),
                "CMC_ID": c.get("id"),
            })
        except (TypeError, ValueError):
            continue
    return rows


def fetch_cmc_historical_snapshot(
    date_iso: str,
    convert: str = "USD",
    max_coins: int = 5000,
) -> pd.DataFrame:
    """
    Возвращает DataFrame [SECID, PRICE, NAME, CMC_ID] с ценами CMC на дату date_iso.

    Параметры
    ---------
    date_iso : str — 'YYYY-MM-DD'
    convert  : str — валюта котировки ('USD' / 'USDT' / ...)
    max_coins: int — максимум монет (5000 покрывает весь топ CMC)
    """
    all_rows: list[dict] = []
    start = 1
    limit = min(5000, max_coins)

    while start <= max_coins:
        payload = _fetch_page(date_iso, start, limit, convert)
        if payload is None:
            break

        rows = _parse_list(payload, convert)
        if not rows:
            break

        all_rows.extend(rows)

        # Если вернулось меньше limit — это последняя страница
        if len(rows) < limit:
            break

        start += limit

    if not all_rows:
        log.warning("CMC historical: пустой ответ на %s", date_iso)
        return pd.DataFrame(columns=["SECID", "PRICE", "NAME", "CMC_ID"])

    df = pd.DataFrame(all_rows)
    df = df[df["SECID"].astype(bool)]
    df = df.drop_duplicates(subset=["SECID"], keep="first").reset_index(drop=True)
    return df


def fetch_cmc_historical_map(date_iso: str, convert: str = "USD") -> dict[str, float]:
    """
    Удобная обёртка: возвращает {SECID: PRICE}.
    Используется в app.py для подстановки EXT_PRICE.
    """
    df = fetch_cmc_historical_snapshot(date_iso, convert=convert)
    if df.empty:
        return {}
    return dict(zip(df["SECID"].astype(str), df["PRICE"].astype(float)))
