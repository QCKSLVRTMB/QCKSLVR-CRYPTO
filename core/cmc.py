from __future__ import annotations

import time
import requests
import pandas as pd
import streamlit as st
from requests.adapters import HTTPAdapter, Retry
from core.config import CMC_TOP_N

CMC_BASE = "https://pro-api.coinmarketcap.com"
_HEADERS = {"Accept": "application/json"}  # было "Accepts" — исправлено


@st.cache_resource(show_spinner=False)
def _session(api_key: str) -> requests.Session:
    s = requests.Session()
    s.headers.update(_HEADERS)
    s.headers["X-CMC_PRO_API_KEY"] = api_key
    retries = Retry(
        total=4,
        backoff_factor=0.8,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"],
        respect_retry_after_header=True,
    )
    s.mount("https://", HTTPAdapter(max_retries=retries))
    return s


def _get(session, path, params=None, timeout=15):
    r = session.get(f"{CMC_BASE}{path}", params=params, timeout=timeout)
    r.raise_for_status()
    data = r.json()
    if data.get("status", {}).get("error_code", 0) != 0:
        raise RuntimeError(data["status"].get("error_message", "CMC error"))
    return data.get("data", {})


@st.cache_data(ttl=600, show_spinner=False)
def fetch_cmc_listings(api_key: str, limit: int = CMC_TOP_N) -> pd.DataFrame:
    """Топ-N монет CMC: цена, mcap, объём, изменения, ранг, slug, first_historical_data, категории."""
    data = _get(
        _session(api_key),
        "/v1/cryptocurrency/listings/latest",
        params={"limit": limit, "convert": "USD", "sort": "market_cap"},
    )
    rows = []
    for c in data:
        quote = c["quote"]["USD"]
        tags = c.get("tags") or []
        rows.append({
            "ID":            c["id"],
            "SECID":         c["symbol"],
            "SHORTNAME":     c["name"],
            "slug":          c["slug"],
            "PRICE":         quote["price"],
            "MCAP":          quote["market_cap"],
            "VALTODAY":      quote["volume_24h"],
            "VOL_CHG_24H":   quote.get("volume_change_24h") or 0.0,
            "CHANGE_1H":     quote.get("percent_change_1h") or 0.0,
            "CHANGE_24H":    quote.get("percent_change_24h") or 0.0,
            "CHANGE_7D":     quote.get("percent_change_7d") or 0.0,
            "CHANGE_30D":    quote.get("percent_change_30d") or 0.0,
            "CHANGE_90D":    quote.get("percent_change_90d") or 0.0,
            "RANK":          c["cmc_rank"],
            "FIRST_HIST":    c.get("date_added") or c.get("first_historical_data") or "",
            "tags":          tags,
        })
    return pd.DataFrame(rows)


@st.cache_data(ttl=86400, show_spinner=False)
def fetch_cmc_map(api_key: str) -> dict:
    """Маппинг symbol -> list[{id, slug, name}] для разрешения коллизий."""
    data = _get(
        _session(api_key),
        "/v1/cryptocurrency/map",
        params={"listing_status": "active", "limit": 5000},
    )
    out = {}
    for c in data:
        sym = c["symbol"]
        out.setdefault(sym, []).append({"id": c["id"], "slug": c["slug"], "name": c["name"]})
    return out


@st.cache_data(ttl=300, show_spinner=False)
def fetch_cmc_quotes(api_key: str, ids: list, convert: str = "USD") -> dict:
    """Котировки по списку CMC id."""
    if not ids:
        return {}
    data = _get(
        _session(api_key),
        "/v2/cryptocurrency/quotes/latest",
        params={"id": ",".join(str(i) for i in ids), "convert": convert},
    )
    out = {}
    for c in data:
        out[c["id"]] = c["quote"][convert]["price"]
    return out


def cmc_credits_used(api_key: str) -> dict:
    """Сколько кредитов потрачено (из заголовков ответа)."""
    try:
        s = _session(api_key)
        r = s.get(
            f"{CMC_BASE}/v1/cryptocurrency/listings/latest",
            params={"limit": 1, "convert": "USD"},
            timeout=10,
        )
        return {
            "credits_used": r.headers.get("X-CMC-Credits-Used", "?"),
            "credits_left": r.headers.get("X-CMC-Credits-Left", "?"),
        }
    except Exception:
        return {"credits_used": "?", "credits_left": "?"}
