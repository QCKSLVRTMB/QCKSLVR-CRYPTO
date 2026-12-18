# core/ranking.py
"""
Рейтинг: 3 критерия — ранг CMC + W-формация + сила актива.
Максимум 300 баллов.
"""

from __future__ import annotations

import pandas as pd

_W_MAP = {"вверх": 100, "рейндж": 50, "вниз": 0}


def _rank_score(rank) -> int:
    """rank 1 → 100, rank 2 → 99, …, rank 100 → 1, rank 101+ → 0."""
    try:
        r = int(rank)
    except (TypeError, ValueError):
        return 0
    if r < 1:
        return 0
    return max(0, 101 - r)


def _strength(price, ext_price) -> float:
    """(PRICE / EXT_PRICE − 1) × 100."""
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
      strength       — % изменение от экстремума
      score_rank     — 0..100
      score_w        — 0 / 50 / 100
      score_strength — 0 / 100
      total_score    — 0..300

    Оставляет только монеты с RANK в [1, top_n].
    """
    if df is None or df.empty:
        return df if df is not None else pd.DataFrame()

    w_forms = w_forms or {}
    out = df.copy()

    # 1) Сила актива
    out["strength"] = out.apply(
        lambda r: _strength(r.get("PRICE"), r.get("EXT_PRICE")), axis=1
    )

    # 2) Ранг
    rank_col = next(
        (c for c in ("RANK", "rank", "cmcRank", "rank_cmc", "cmc_rank") if c in out.columns),
        None,
    )
    if rank_col:
        out["_rank_num"] = pd.to_numeric(out[rank_col], errors="coerce")
        out["score_rank"] = out["_rank_num"].apply(_rank_score)
        # фильтр топ-N
        out = out[out["_rank_num"].between(1, top_n)].copy()
    else:
        out["_rank_num"] = None
        out["score_rank"] = 0

    if out.empty:
        return out

    # 3) W-формация
    out["score_w"] = out["SECID"].apply(
        lambda t: _W_MAP.get(str(w_forms.get(str(t).upper(), "рейндж")).lower(), 50)
    )

    # 4) Сила > 0 → 100, иначе 0
    out["score_strength"] = (out["strength"] > 0).astype(int) * 100

    # 5) Сумма
    out["total_score"] = out["score_rank"] + out["score_w"] + out["score_strength"]

    return out
