# core/ranking.py
"""
Рейтинг: 6 критериев, максимум 600 баллов.
  1) Ранг CMC        : 1 → 100, 2 → 99, …, 100 → 1, 101+ → 0
  2) W-формация      : вверх=100, рейндж=50, вниз=0
  3) Сила vs BTC     : rel_strength > 0 → 100, иначе 0
  4) Доступность     : rank-based по цене (дешёвая → 100)
  5) Капитализация   : rank-based по MARKET_CAP (большая → 100)
  6) Возраст         : rank-based по DATE_ADDED (старая → 100)

При отсутствии данных по критерию → 0.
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
    """Простой % от экстремума: (PRICE / EXT_PRICE − 1) × 100 (для отображения)."""
    try:
        p = float(price or 0)
        e = float(ext_price or 0)
    except (TypeError, ValueError):
        return 0.0
    if e <= 0 or p <= 0:
        return 0.0
    return (p / e - 1.0) * 100.0


def _rank_points(series: pd.Series, ascending: bool = True) -> pd.Series:
    """
    Ранжирует значения (без NaN/≤0) и переводит в баллы 0..100.

    ascending=True  → меньшее = лучше (дешёвая цена, старая дата)
    ascending=False → большее = лучше (большая капитализация)

    Формула: round(100 × (N − rank) / (N − 1)), N = число валидных.
    При N = 1 валидное значение получает 100.
    При отсутствии данных → 0.
    """
    result = pd.Series(0, index=series.index, dtype=int)
    valid = series.dropna()
    if valid.empty:
        return result

    if pd.api.types.is_datetime64_any_dtype(valid):
        pass  # даты: NaT уже отфильтрованы
    else:
        valid = valid[valid > 0]
        if valid.empty:
            return result

    n = len(valid)
    if n == 1:
        result.loc[valid.index] = 100
        return result

    ranks = valid.rank(method="min", ascending=ascending)
    points = ((n - ranks) / (n - 1) * 100).round().astype(int)
    result.loc[valid.index] = points
    return result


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
      strength       — простой % от экстремума (для отображения)
      rel_strength   — сила относительно BTC (для бинарного балла)
      score_rank     — 0..100 (по RANK CMC)
      score_w        — 0 / 50 / 100
      score_strength — 0 / 100 (rel_strength > 0 и EXT_PRICE > 0)
      score_afford   — 0..100 (доступность; дешёвая = 100)
      score_mcap     — 0..100 (капитализация; большая = 100)
      score_age      — 0..100 (возраст; старая = 100)
      total_score    — 0..600

    Оставляет только монеты с RANK в [1, top_n].
    """
    if df is None or df.empty:
        return df if df is not None else pd.DataFrame()

    w_forms = w_forms or {}
    out = df.copy()

    # 1) Простой % (отображение)
    out["strength"] = out.apply(
        lambda r: _strength(r.get("PRICE"), r.get("EXT_PRICE")), axis=1
    )

    # 2) RANK CMC + фильтр топ-N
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

    # 3) W-формация
    out["score_w"] = out["SECID"].apply(
        lambda t: _W_MAP.get(str(w_forms.get(str(t).upper(), "рейндж")).lower(), 50)
    )

    # 4) Сила vs BTC (бинарный балл)
    btc_chg = 0.0
    try:
        if float(btc_ext or 0) > 0 and float(btc_curr or 0) > 0:
            btc_chg = float(btc_curr) / float(btc_ext) - 1.0
    except (TypeError, ValueError):
        btc_chg = 0.0

    def _rel(r) -> float:
        try:
            p = float(r.get("PRICE") or 0)
            e = float(r.get("EXT_PRICE") or 0)
        except (TypeError, ValueError):
            return 0.0
        if e <= 0 or p <= 0:
            return 0.0
        return ((p / e - 1.0) - btc_chg) * 100.0

    out["rel_strength"] = out.apply(_rel, axis=1)
    ext_num = pd.to_numeric(out["EXT_PRICE"], errors="coerce").fillna(0.0)
    out["score_strength"] = ((out["rel_strength"] > 0) & (ext_num > 0)).astype(int) * 100

    # 5) Доступность (цена: дешёвая → 100)
    price_s = pd.to_numeric(out["PRICE"], errors="coerce")
    out["score_afford"] = _rank_points(price_s, ascending=True)

    # 6) Капитализация (большая → 100)
    if "MARKET_CAP" in out.columns:
        mcap_s = pd.to_numeric(out["MARKET_CAP"], errors="coerce")
    else:
        mcap_s = pd.Series([0.0] * len(out), index=out.index)
    out["score_mcap"] = _rank_points(mcap_s, ascending=False)

    # 7) Возраст (старая → 100)
    if "DATE_ADDED" in out.columns:
        dates_s = pd.to_datetime(out["DATE_ADDED"], errors="coerce", utc=True)
        dates_s = dates_s.dt.tz_localize(None)
    else:
        dates_s = pd.Series([pd.NaT] * len(out), index=out.index)
    out["score_age"] = _rank_points(dates_s, ascending=True)

    # 8) Сумма
    out["total_score"] = (
        out["score_rank"].astype(int)
        + out["score_w"].astype(int)
        + out["score_strength"].astype(int)
        + out["score_afford"].astype(int)
        + out["score_mcap"].astype(int)
        + out["score_age"].astype(int)
    )
    return out
