from __future__ import annotations

from datetime import datetime

import pandas as pd
import streamlit as st

from core import state, storage
from core.cmc_historical import fetch_cmc_current_snapshot, fetch_cmc_historical_map
from core.config import APP_TITLE, CURRENCIES
from core.ranking import calc_ranking
from core.w_pattern import build_w_forms
from ui.theme import inject_css

st.set_page_config(page_title=APP_TITLE, layout="wide", initial_sidebar_state="expanded")
inject_css()

S = state.get_state()
G = S["global"]


# ============================================================
# Загрузка рыночных данных — ВСЁ из CMC
#   текущая цена  → CMC listing
#   цена на экстремум → CMC historical listing
# ============================================================
@st.cache_data(ttl=3600, show_spinner="Загрузка данных CMC...")
def load_market_data(ext_date: str) -> pd.DataFrame:
    df_current = fetch_cmc_current_snapshot(convert="USD")
    if df_current.empty:
        return df_current

    try:
        ext_date_iso = datetime.strptime(ext_date, "%d.%m.%Y").strftime("%Y-%m-%d")
    except ValueError:
        ext_date_iso = ext_date

    try:
        ext_map = fetch_cmc_historical_map(ext_date_iso, convert="USD") or {}
    except Exception as e:
        st.warning(f"CMC historical ({ext_date_iso}): {e}")
        ext_map = {}

    df_current = df_current.copy()
    df_current["EXT_PRICE"] = df_current["SECID"].map(
        lambda t: float(ext_map.get(str(t).upper(), 0.0))
    )
    return df_current


# ============================================================
# W-формации — по OHLC CMC (топ-N по капитализации)
# ============================================================
@st.cache_data(ttl=3600, show_spinner="Расчёт W-формаций по CMC OHLC...")
def load_w_forms(ticker_id_pairs: tuple, days_back: int = 180) -> dict:
    df_w = pd.DataFrame(list(ticker_id_pairs), columns=["SECID", "CMC_ID"])
    try:
        return build_w_forms(df_w, days_back=days_back, max_coins=150, max_workers=8)
    except Exception as e:
        st.warning(f"Ошибка расчёта W-формаций: {e}")
        return {t[0]: "рейндж" for t in ticker_id_pairs}


df_stocks = load_market_data(G["extreme_date"])

if not df_stocks.empty and "CMC_ID" in df_stocks.columns:
    _pairs = tuple(zip(df_stocks["SECID"].astype(str), df_stocks["CMC_ID"]))
    _w_forms = load_w_forms(_pairs, days_back=180)
else:
    _w_forms = {}

if G.get("w_formations") != _w_forms:
    state.set_global("w_formations", _w_forms)


def _sync(key: str, gkey: str) -> None:
    state.set_global(gkey, st.session_state[key])


def _sync_extreme() -> None:
    val = st.session_state.sb_extreme
    try:
        datetime.strptime(val, "%d.%m.%Y")
        state.set_global("extreme_date", val)
        st.cache_data.clear()
        st.rerun()
    except ValueError:
        st.error("Формат даты: DD.MM.YYYY")


# ============================================================
# Сайдбар
# ============================================================
with st.sidebar:
    st.header("Настройки")

    st.text_input(
        "Дата экстремума (DD.MM.YYYY)",
        value=G.get("extreme_date", "27.11.2022"),
        key="sb_extreme",
        on_change=_sync_extreme,
        help="Цены на эту дату берутся с CMC Historical",
    )

    curr_val = G.get("currency", "USDT")
    if curr_val not in CURRENCIES:
        curr_val = CURRENCIES[0]

    st.selectbox(
        "Валюта отображения",
        CURRENCIES,
        index=CURRENCIES.index(curr_val),
        key="sb_currency",
        on_change=_sync,
        args=("sb_currency", "currency"),
    )

    st.checkbox(
        "Мобильный вид",
        value=bool(G.get("mobile_view", False)),
        key="sb_mobile",
        on_change=_sync,
        args=("sb_mobile", "mobile_view"),
    )

    st.divider()
    st.caption(f"Тикеров загружено: **{len(df_stocks)}**")
    st.caption(f"W-формаций рассчитано: **{len(_w_forms)}**")

    if _w_forms:
        with st.expander("Показать W-формации (топ-150)"):
            st.dataframe(
                pd.DataFrame(
                    sorted(_w_forms.items()),
                    columns=["Тикер", "Формация"],
                ),
                use_container_width=True,
                height=220,
            )

    st.divider()

    if st.button("Экспорт состояния в JSON"):
        st.session_state["_export_blob"] = storage.dumps(state.get_state())

    blob = st.session_state.get("_export_blob")
    if blob:
        st.download_button(
            "Скачать backup.json",
            data=blob,
            file_name="qckslvr-crypto-backup.json",
            mime="application/json",
        )


# ============================================================
# Вкладки
# ============================================================
tab_market, tab_rating, tab_calc = st.tabs(
    ["Обзор рынка", "Рейтинг силы", "Калькулятор сделок"]
)

with tab_market:
    st.subheader("Обзор рынка")
    if not df_stocks.empty:
        cols = [
            c for c in ["SECID", "SHORTNAME", "PRICE", "EXT_PRICE", "VALTODAY", "CHANGE_24H"]
            if c in df_stocks.columns
        ]
        st.dataframe(df_stocks[cols].head(100), use_container_width=True)
    else:
        st.warning("Не удалось загрузить данные CMC.")

with tab_rating:
    st.subheader("Рейтинг силы активов")
    if not df_stocks.empty:
        btc_row = df_stocks[
            df_stocks["SECID"].astype(str).str.upper().isin(["BTC", "BTCUSDT"])
        ]
        if not btc_row.empty:
            btc_ext = float(btc_row["EXT_PRICE"].values[0] or 0.0)
            btc_curr = float(btc_row["PRICE"].values[0] or 0.0)
        else:
            btc_ext, btc_curr = 0.0, 0.0

        df_ranked = calc_ranking(
            df_stocks,
            _w_forms,
            G["extreme_date"],
            btc_ext,
            btc_curr,
        )
        df_ranked = df_ranked.sort_values(
            by=["total_score", "VALTODAY"], ascending=[False, False]
        )

        rank_cols = [
            c for c in [
                "SECID", "SHORTNAME", "PRICE", "EXT_PRICE",
                "rel_strength", "score_w", "score_strength", "total_score",
            ]
            if c in df_ranked.columns
        ]
        st.dataframe(df_ranked[rank_cols].head(100), use_container_width=True)
    else:
        st.warning("Не удалось загрузить данные для рейтинга.")

with tab_calc:
    st.subheader("Калькулятор сделок")
    st.info("Модуль калькулятора сделок будет добавлен в следующей версии.")

try:
    state.autosave()
except Exception:
    pass
