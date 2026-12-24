"""
Рейтинг криптовалют: 3 критерия — ранг CMC + W-формация + сила актива ОТНОСИТЕЛЬНО BTC.
Максимум 300 баллов.

  rank:      1 → 100, 2 → 99, … 100 → 1, 101+ → 0
  W:         вверх=100, рейндж=50, вниз=0, нет данных=0
  strength:  rel = рост_монеты − рост_BTC
             >0  → 100  (обогнала BTC)
             =0  → 50   (сам BTC или держит рынок)
             <0  → 0    (отстаёт от BTC)
             нет EXT_PRICE → 0

BTC — бенчмарк: его strength ВСЕГДА = 0, score_strength = 50.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

# ---------------------------------------------------------------------------
# Константы
# ---------------------------------------------------------------------------
_W_MAP = {"вверх": 100, "рейндж": 50, "вниз": 0}

# Если хотите трёхступенчатую шкалу силы (−5%..0 → 50 баллов),
# поставьте -5.0. Бинарная шкала — 0.0 (любое отставание = 0).
_STRENGTH_NEUTRAL_BAND = 0.0

# Максимальный ранг CMC, который участвует в рейтинге
_DEFAULT_TOP_N = 1000


# ---------------------------------------------------------------------------
# Вспомогательные функции
# ---------------------------------------------------------------------------
def _rank_score(rank) -> int:
    """Линейное убывание: ранг 1 → 100, ранг 100 → 1, 101+ → 0."""
    try:
        r = int(rank)
    except (TypeError, ValueError):
        return 0
    if r < 1:
        return 0
    return max(0, 101 - r)


def _strength_score(rel: float, has_ext: bool) -> int:
    """Оценка силы относительно BTC."""
    if not has_ext:
        return 0
    if rel > 0:
        return 100
    if rel >= _STRENGTH_NEUTRAL_BAND:
        return 50
    return 0


def _w_lookup(ticker: str, w_forms: dict) -> tuple[int, str]:
    """Возвращает (баллы, нормализованное направление)."""
    w = w_forms.get(str(ticker).upper())
    if not w:
        return 0, ""
    w_low = str(w).strip().lower()
    return _W_MAP.get(w_low, 0), w_low


# ---------------------------------------------------------------------------
# Основная функция
# ---------------------------------------------------------------------------
def calc_ranking(
    df: pd.DataFrame,
    w_forms: dict | None = None,
    extreme_date: str = "",
    btc_ext: float = 0.0,
    btc_curr: float = 0.0,
    top_n: int = _DEFAULT_TOP_N,
) -> pd.DataFrame:
    """
    Добавляет колонки:
      strength        — % относительно BTC (BTC = 0.0; нет данных → 0.0)
      has_ext_data    — True, если есть цена на экстремуме (EXT_PRICE > 0)
      score_rank      — 0..100
      score_w         — 0 / 50 / 100
      score_strength  — 0 / 50 / 100
      total_score     — 0..300
      w_form_raw      — 'вверх' / 'рейндж' / 'вниз' / ''
    Оставляет только RANK в [1, top_n].
    """
    if df is None or df.empty:
        return df if df is not None else pd.DataFrame()

    w_forms = w_forms or {}
    out = df.copy()

    # ------------------------------------------------------------------
    # 0) Якорь BTC: рост индекса от экстремума
    # ------------------------------------------------------------------
    try:
        btc_chg = (float(btc_curr) / float(btc_ext) - 1.0) * 100.0
    except (TypeError, ValueError, ZeroDivisionError):
        btc_chg = 0.0

    # ------------------------------------------------------------------
    # 1) Сила относительно BTC (векторизованно)
    # ------------------------------------------------------------------
    price = pd.to_numeric(out.get("PRICE"), errors="coerce").fillna(0.0)
    ext = pd.to_numeric(out.get("EXT_PRICE"), errors="coerce").fillna(0.0)
    ok = (price > 0) & (ext > 0)

    out["has_ext_data"] = ok
    out["strength"] = np.where(ok, (price / ext - 1.0) * 100.0 - btc_chg, 0.0)

    # BTC — сам бенчмарк: гарантированно 0 (страховка от float-дрейфа
    # и от несовпадения btc_ext/btc_curr с колонками строки).
    btc_mask = out["SECID"].astype(str).str.upper() == "BTC"
    out.loc[btc_mask, "strength"] = 0.0

    # ------------------------------------------------------------------
    # 2) Ранг
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # 3) W-формация: нет данных → 0 баллов, пустая строка
    # ------------------------------------------------------------------
    _w_res = out["SECID"].apply(lambda t: _w_lookup(t, w_forms))
    out["score_w"] = _w_res.map(lambda x: x[0])
    out["w_form_raw"] = _w_res.map(lambda x: x[1])

    # ------------------------------------------------------------------
    # 4) Сила относительно BTC
    # ------------------------------------------------------------------
    out["score_strength"] = [
        _strength_score(s, h)
        for s, h in zip(out["strength"], out["has_ext_data"])
    ]

    # ------------------------------------------------------------------
    # 5) Итого
    # ------------------------------------------------------------------
    out["total_score"] = out["score_rank"] + out["score_w"] + out["score_strength"]

    # Чистим служебные колонки
    if "_rank_num" in out.columns:
        out = out.drop(columns=["_rank_num"])

    return out


# ---------------------------------------------------------------------------
# Цвет строки в таблице рейтинга
# ---------------------------------------------------------------------------
def get_asset_color(rel_strength: float, total_score: int) -> str:
    """
    Зелёный: лидер (≥200 и обогнал BTC).
    Жёлтый: умеренный (≥150).
    Оранжевый: обогнал BTC, но слабый рейтинг.
    Красный: отстаёт от BTC.
    """
    if total_score >= 200 and rel_strength > 0:
        return "green"
    if total_score >= 150:
        return "yellow"
    if rel_strength > 0:
        return "orange"
    return "red"


# ---------------------------------------------------------------------------
# Кастомная сортировка по силе актива
# Порядок: обогнали BTC → BTC (0) → отстают → нет данных
# ---------------------------------------------------------------------------
def sort_by_strength(df_in: pd.DataFrame) -> pd.DataFrame:
    """
    Сортировка по колонке 'strength':
      1) strength > 0   (выше BTC)   — по убыванию: +240% → +1%
      2) strength == 0  (сам BTC)
      3) strength < 0   (ниже BTC)   — по убыванию: −1% → −200%
      4) NaN            (нет данных) — в самом хвосте
    """
    df = df_in.copy()
    s = df["strength"]

    # Группа: 1 = выше BTC, 2 = BTC (0), 3 = ниже BTC, 4 = нет данных
    group = pd.Series(4, index=df.index, dtype=int)
    group[s > 0] = 1
    group[s == 0] = 2
    group[s < 0] = 3

    # Внутри группы: инвертируем знак, чтобы sort_values(ascending=True)
    # дал нужный порядок.
    order = s.fillna(0).copy()
    order[s > 0] = -s[s > 0]     # +240 → -240, +1 → -1
    order[s < 0] = -s[s < 0]     # -1   → +1,  -200 → +200
    order[s == 0] = 0

    df["_sg"] = group
    df["_so"] = order
    df = df.sort_values(["_sg", "_so"]).reset_index(drop=True)
    return df.drop(columns=["_sg", "_so"])
