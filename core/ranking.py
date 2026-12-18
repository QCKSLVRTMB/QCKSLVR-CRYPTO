# core/ranking.py
"""
Рейтинг: 3 критерия — ранг CMC + W-формация + сила актива.
Максимум 300 баллов.
  rank:      1 → 100, 2 → 99, … 100 → 1, 101+ → 0
  W:         вверх=100, рейндж=50, вниз=0, нет данных=0
  strength:  >0 → 100, иначе 0 (в т.ч. если нет EXT_PRICE → 0)
"""

from __future__ import annotations

import pandas as pd

_W_MAP = {"вверх": 100, "рейндж": 50, "вниз": 0}


def _rank_score(rank) -> int:
    try:
        r = int(rank)
    except (TypeError, ValueError):
        return 0
    if r < 1:
        return 0
    return max(0, 101 - r)


def _strength(price, ext_price) -> float:
    """(PRICE / EXT_PRICE − 1) × 100. Нет данных → 0.0."""
    try:
        p = float(price or 0)
        e = float(ext_price or 0)
    except (TypeError, ValueError):
        return 0.0
    if e <= 0 or p <= 0:
        return 0.0
    return (p / e - 1.0) * 100.0


def calc_ranking(
    df: pd.DataFrame,
    w_forms: dict | None = None,
    extreme_date: str = "",
    btc_ext: float = 0.0,
    btc_curr: float = 0.0,
    top_n: int = 1000,
) -> pd.DataFrame:
    """
    Добавляет колонки:
      strength        — % изменение от экстремума (0.0 если данных нет)
      has_ext_data    — True, если есть цена на экстремуме (EXT_PRICE > 0)
      score_rank      — 0..100
      score_w         — 0 / 50 / 100 (0 если нет W-данных)
      score_strength  — 0 / 100
      total_score     — 0..300
      w_form_raw      — 'вверх' / 'рейндж' / 'вниз' / '' (нет данных)
    Оставляет только RANK в [1, top_n].
    """
    if df is None or df.empty:
        return df if df is not None else pd.DataFrame()

    w_forms = w_forms or {}
    out = df.copy()

    # 1) Сила актива
    out["strength"] = out.apply(
        lambda r: _strength(r.get("PRICE"), r.get("EXT_PRICE")), axis=1
    )
    if "EXT_PRICE" in out.columns:
        _ext = pd.to_numeric(out["EXT_PRICE"], errors="coerce").fillna(0.0)
    else:
        _ext = pd.Series(0.0, index=out.index)
    out["has_ext_data"] = _ext > 0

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

    # 4) Сила > 0 → 100, иначе 0 (в т.ч. если нет данных о цене на экстремуме)
    out["score_strength"] = (out["strength"] > 0).astype(int) * 100

    # 5) Итого
    out["total_score"] = out["score_rank"] + out["score_w"] + out["score_strength"]
    return out
