from __future__ import annotations

import hashlib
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
# Парсер «W формация.xlsx»
#   C1 = валюта (USDT)
#   D1 = дата экстремума (2022-11-27 00:00:00)
#   A2:Bn = тикер → W-формация (вверх/рейндж/вниз)
# ============================================================
def parse_w_file(xls: pd.ExcelFile) -> dict:
    sheet = "Лист1" if "Лист1" in xls.sheet_names else xls.sheet_names[0]
    df = pd.read_excel(xls, sheet_name=sheet, header=None)

    result = {"currency": None, "extreme_date": None, "w_forms": {}}
    if df.shape[0] == 0:
        return result

    # C1 (col idx 2, row 0) — валюта
    if df.shape[1] > 2:
        val = df.iloc[0, 2]
        if pd.notna(val):
            result["currency"] = str(val).strip().upper()

    # D1 (col idx 3, row 0) — дата экстремума
    if df.shape[1] > 3:
        val = df.iloc[0, 3]
        if pd.notna(val):
            try:
                if isinstance(val, (pd.Timestamp, datetime)):
                    dt = val
                else:
                    dt = pd.to_datetime(val)
                result["extreme_date"] = dt.strftime("%d.%m.%Y")
            except Exception:
                pass

    # A2:Bn — тикер → W-формация
    if df.shape[0] > 1 and df.shape[1] >= 2:
        for i in range(1, df.shape[0]):
            t_raw = df.iloc[i, 0]
            w_raw = df.iloc[i, 1]
            if pd.isna(t_raw) or pd.isna(w_raw):
                continue
            ticker = str(t_raw).strip().upper()
            w = str(w_raw).strip().lower()
            if w in ("вверх", "рейндж", "вниз"):
                result["w_forms"][ticker] = w

    return result


# ============================================================
# Загрузка рыночных данных (CMC current + CMC historical)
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
# W-формации по CMC OHLC (fallback, если файл не загружен)
# ============================================================
@st.cache_data(ttl=3600, show_spinner="Расчёт W-формаций по CMC OHLC...")
def load_w_forms(ticker_id_pairs: tuple, days_back: int = 180) -> dict:
    df_w = pd.DataFrame(list(ticker_id_pairs), columns=["SECID", "CMC_ID"])
    try:
        return build_w_forms(df_w, days_back=days_back, max_coins=150, max_workers=8)
    except Exception as e:
        st.warning(f"Ошибка расчёта W-формаций: {e}")
        return {t[0]: "рейндж" for t in ticker_id_pairs}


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

    # --- Загрузчик «W формация.xlsx» ---
    w_file = st.file_uploader(
        "Excel с W-формациями",
        type=["xlsx", "xls"],
        key="upl_w",
        help="Файл «W формация.xlsx»: W-формации (столбец B), "
             "валюта (C1), дата экстремума (D1).",
    )

    if w_file is not None:
        _hash = hashlib.md5(w_file.getvalue()).hexdigest()
        if st.session_state.get("_w_applied_hash") != _hash:
            try:
                parsed = parse_w_file(pd.ExcelFile(w_file))

                if parsed["extreme_date"]:
                    state.set_global("extreme_date", parsed["extreme_date"])
                    st.session_state["sb_extreme"] = parsed["extreme_date"]

                if parsed["currency"] and parsed["currency"] in CURRENCIES:
                    state.set_global("currency", parsed["currency"])
                    st.session_state["sb_currency"] = parsed["currency"]

                if parsed["w_forms"]:
                    st.session_state["w_forms_from_file"] = parsed["w_forms"]

                st.session_state["_w_applied_hash"] = _hash
                st.success(
                    f"Файл: W={len(parsed['w_forms'])}, "
                    f"дата={parsed['extreme_date']}, "
                    f"валюта={parsed['currency']}"
                )
            except Exception as e:
                st.error(f"Ошибка парсинга: {e}")

    st.divider()

    # --- Дата экстремума ---
    st.text_input(
        "Дата экстремума (DD.MM.YYYY)",
        value=G.get("extreme_date", "27.11.2022"),
        key="sb_extreme",
        on_change=_sync_extreme,
        help="Автозаполняется из файла (D1). "
             "Цены на эту дату берутся с CMC Historical.",
    )

    # --- Валюта ---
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
        help="Автозаполняется из файла (C1).",
    )

    st.checkbox(
        "Мобильный вид",
        value=bool(G.get("mobile_view", False)),
        key="sb_mobile",
        on_change=_sync,
        args=("sb_mobile", "mobile_view"),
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
# Загрузка данных (после сайдбара — чтобы учесть изменения)
# ============================================================
G = state.get_state()["global"]

df_stocks = load_market_data(G["extreme_date"])

if not df_stocks.empty:
    _tickers = tuple(df_stocks["SECID"].dropna().astype(str).str.upper().unique())
else:
    _tickers = ()

# W-формации: файл → приоритет; иначе CMC OHLC
_w_file_w = st.session_state.get("w_forms_from_file", {})
if w_file is not None and _w_file_w:
    _w_forms = dict(_w_file_w)
    for t in _tickers:
        _w_forms.setdefault(t, "рейндж")
    _w_source = "файл"
else:
    if not df_stocks.empty and "CMC_ID" in df_stocks.columns:
        _pairs = tuple(zip(df_stocks["SECID"].astype(str), df_stocks["CMC_ID"]))
        _w_forms = load_w_forms(_pairs, days_back=180)
    else:
        _w_forms = {}
    _w_source = "CMC"

if G.get("w_formations") != _w_forms:
    state.set_global("w_formations", _w_forms)

# Индикатор источника
st.caption(
    f"Тикеров: **{len(df_stocks)}** · "
    f"W-формаций: **{len(_w_forms)}** (источник: {_w_source}) · "
    f"Дата экстремума: **{G['extreme_date']}**"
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
