from __future__ import annotations

import numpy as np
import pandas as pd

_W_MAP = {"вверх": 100, "рейндж": 50, "вниз": 0}


def _rank_score(rank) -> int:
    """Ранг CMC: 1 → 100, 2 → 99, … 100 → 1, 101+ → 0."""
    try:
        r = int(rank)
    except (TypeError, ValueError):
        return 0
    if r < 1:
        return 0
    return max(0, 101 - r)


def _strength_score(rel: float, has_ext: bool) -> int:
    """Оценка силы относительно BTC:
    >0 → 100, -5..0 → 50, <-5 → 0, нет данных → 0.
    """
    if not has_ext:
        return 0
    if rel > 0:
        return 100
    if rel >= -5.0:
        return 50
    return 0


def calc_ranking(
    df: pd.DataFrame,
    w_forms: dict | None = None,
    extreme_date: str = "",
    btc_ext: float = 0.0,
    btc_curr: float = 0.0,
    top_n: int = 1000,
) -> pd.DataFrame:
    """
    Рассчитывает рейтинг криптовалют относительно BTC.
    
    Критерии (макс. 300 баллов):
      1. Ранг CMC: 1 → 100, 2 → 99, … 100 → 1, 101+ → 0
      2. W-форма: вверх=100, рейндж=50, вниз=0, нет данных=0
      3. Сила vs BTC: >0 → 100, -5..0 → 50, <-5 → 0, нет данных → 0
    
    BTC всегда имеет strength = 0.0 (якорь).
    
    Добавляет колонки:
      strength        — % изменения относительно BTC (BTC = 0.0)
      has_ext_data    — True, если есть цена на экстремуме
      score_rank      — 0..100
      score_w         — 0 / 50 / 100
      score_strength  — 0 / 50 / 100
      total_score     — 0..300
      w_form_raw      — 'вверх' / 'рейндж' / 'вниз' / ''
    """
    if df is None or df.empty:
        return df if df is not None else pd.DataFrame()

    w_forms = w_forms or {}
    out = df.copy()

    # 0) Якорь BTC: рост индекса от экстремума
    try:
        btc_chg = (float(btc_curr) / float(btc_ext) - 1.0) * 100.0
    except (TypeError, ValueError, ZeroDivisionError):
        btc_chg = 0.0

    # 1) Сила относительно BTC (векторизованно)
    price = pd.to_numeric(out.get("PRICE"), errors="coerce").fillna(0.0)
    ext = pd.to_numeric(out.get("EXT_PRICE"), errors="coerce").fillna(0.0)
    ok = (price > 0) & (ext > 0)
    
    out["has_ext_data"] = ok
    # Формула: (Рост монеты - Рост BTC)
    out["strength"] = np.where(ok, (price / ext - 1.0) * 100.0 - btc_chg, 0.0)
    
    # BTC — сам бенчмарк: гарантированно 0
    if "SECID" in out.columns:
        out.loc[out["SECID"].astype(str).str.upper() == "BTC", "strength"] = 0.0

    # 2) Ранг
    rank_col = next(
        (c for c in ("RANK", "rank", "cmcRank", "rank_cmc", "cmc_rank") if c in out.columns),
        None,
    )
    if rank_col:
        out["_rank_num"] = pd.to_numeric(out[rank_col], errors="coerce")
        out["score_rank"] = out["_rank_num"].apply(_rank_score)
        out = out[out["_rank_num"].between(1, top_n)].copy()
    else:
        out["_rank_num"] = None
        out["score_rank"] = 0

    if out.empty:
        return out

    # 3) W-формация: нет данных → 0 баллов, пустая строка
    def _w_lookup(ticker: str) -> tuple[int, str]:
        w = w_forms.get(str(ticker).upper())
        if not w:
            return 0, ""
        w_low = str(w).strip().lower()
        return _W_MAP.get(w_low, 0), w_low

    _w_res = out["SECID"].apply(_w_lookup)
    out["score_w"] = _w_res.map(lambda x: x[0])
    out["w_form_raw"] = _w_res.map(lambda x: x[1])

    # 4) Сила относительно BTC
    out["score_strength"] = [
        _strength_score(s, h)
        for s, h in zip(out["strength"], out["has_ext_data"])
    ]

    # 5) Итого
    out["total_score"] = out["score_rank"] + out["score_w"] + out["score_strength"]
    return out


def get_asset_color(rel_strength: float, total_score: int) -> str:
    """Цвет строки в таблице рейтинга."""
    if total_score >= 200 and rel_strength > 0:
        return "green"
    if total_score >= 150:
        return "yellow"
    if rel_strength > 0:
        return "orange"
    return "red"
