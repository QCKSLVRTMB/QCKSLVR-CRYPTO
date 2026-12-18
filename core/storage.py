from __future__ import annotations
import json
import os
import re
import tempfile
import time
from datetime import datetime, timezone, date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from core.config import SCHEMA_VERSION, DEFAULT_GLOBAL

CACHE_DIR = Path(os.getenv("QCKSLVR_CACHE_DIR", ".cache"))
CACHE_DIR.mkdir(parents=True, exist_ok=True)
PROFILE_RE = re.compile(r"[^A-Za-z0-9_\-а-яА-Я ]+")


def json_serializer(obj):
    if isinstance(obj, (datetime, date, pd.Timestamp)):
        return obj.isoformat()
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.floating):
        return float(obj)
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    if pd is not None and pd.isna(obj):
        return None
    raise TypeError(f"Unserializable: {type(obj)}")


def dumps(state: dict, pretty: bool = False) -> str:
    state = dict(state)
    state["version"] = SCHEMA_VERSION
    state["saved_at"] = datetime.now(timezone.utc).isoformat()
    indent = 2 if pretty else None
    return json.dumps(state, ensure_ascii=False, default=json_serializer, indent=indent)


def loads(data: str) -> dict | None:
    try:
        raw = json.loads(data)
    except Exception:
        return None
    return migrate(raw)


def default_state() -> dict:
    import copy
    return {
        "version":   SCHEMA_VERSION,
        "saved_at":  None,
        "global":    copy.deepcopy(DEFAULT_GLOBAL),
        "tickers":   {},
    }


def default_ticker_state() -> dict:
    return {
        "charts": {
            "W":  {"channel": [], "fib": [], "cluster_range": [],
                   "show_tools": True, "show_position": True, "show_info": True},
            "D1": {"channel": [], "zigzag": [], "fib": [], "cluster_range": [],
                   "show_tools": True, "show_position": True, "show_info": True},
            "H1": {"zigzag": [], "fib": [],
                   "show_tools": True, "show_position": True, "show_info": True},
        },
        "entries": [],
        "buy_level": None,
        "sell_level": None,
        "show_clusters": False,
        "show_custom_clusters": False,
        "cluster_threshold": 50,
    }


def migrate(raw: Any) -> dict:
    """Миграция старых JSON-бэкапов (MOEX → Crypto)."""
    if not isinstance(raw, dict):
        return default_state()
    st_ = default_state()
    g_ = dict(raw.get("global") or {})
    ver = int(raw.get("version") or 5)

    if ver < 6:
        # Удаляем MOEX-специфичные ключи
        for k in ("cb_rate", "cash_reserve", "tax_rate", "deposit",
                  "portfolio_data", "portfolio_cash", "portfolio_cash_file",
                  "portfolio_cash_pct", "fundamental_data",
                  "div_12m_from_dsi", "future_dividends", "future_div_list",
                  "index_div_yield", "ticker_overrides",
                  "sector_weights", "rebal_sectors_data", "rebal_tickers_data",
                  "rebalance_planned_amounts"):
            g_.pop(k, None)
        g_.setdefault("currency", "USDT")
        g_.setdefault("category_weights", {})
        g_.setdefault("w_formations", {})
        g_.setdefault("active_tickers", [])

    st_["global"].update(g_)
    st_["tickers"] = {str(k): _normalize_ticker(v)
                      for k, v in (raw.get("tickers") or {}).items() if k is not None}
    st_["saved_at"] = raw.get("saved_at")
    return st_


def _normalize_ticker(v: Any) -> dict:
    if not isinstance(v, dict):
        return default_ticker_state()
    base = default_ticker_state()
    charts = v.get("charts") or {}
    for tf in ("W", "D1", "H1"):
        tf_data = charts.get(tf) or {}
        for key in base["charts"][tf]:
            if key in tf_data:
                base["charts"][tf][key] = tf_data[key]
    for key in ("entries", "buy_level", "sell_level",
                "show_clusters", "show_custom_clusters", "cluster_threshold"):
        if key in v:
            base[key] = v[key]
    return base


def _profile_path(name: str) -> Path:
    safe = PROFILE_RE.sub("_", name).strip("_") or "default"
    return CACHE_DIR / f"state_{safe}.json"


def load_profile(name: str) -> dict:
    p = _profile_path(name)
    if not p.exists():
        return default_state()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return migrate(raw)
    except Exception:
        return default_state()


def save_profile(state: dict, name: str) -> bool:
    p = _profile_path(name)
    try:
        data = dumps(state, pretty=False)
        fd, tmp = tempfile.mkstemp(prefix=".state_", dir=str(p.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, str(p))
            return True
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            return False
    except Exception:
        return False
