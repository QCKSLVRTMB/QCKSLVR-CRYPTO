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
# Форматирование цены как на CMC:
#   >= 1     → $16,444.63 (2 знака, запятая для тысяч)
#   0.01..1  → $0.8449   (4 знака)
#   < 0.01   → $0.00000927 (до 8 знаков)
# ============================================================
def fmt_price_cmc(value) -> str:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "—"
    if v <= 0:
        return "—"
    if v >= 1:
        return f"${v:,.2f}"
    if v >= 0.01:
        return f"${v:.4f}"
    # мелкие цены — до 8 знаков, без тысяч
    s = f"{v:.8f}".rstrip("0").rstrip(".")
    return f"${s}"


# ============================================================
# Парсер «W формация.xlsx»
# ============================================================
def parse_w_file(xls: pd.ExcelFile) -> dict:
    sheet = "Лист1" if "Лист1" in xls.sheet_names else xls.sheet_names[0]
    df = pd.read_excel(xls, sheet_name=sheet, header=None)

    result = {"currency": None, "extreme_date": None, "w_forms": {}}
    if df.shape[0] == 0:
        return result

    if df.shape[1] > 2 and pd.notna(df.iloc[0, 2]):
        result["currency"] = str(df.iloc[0, 2]).strip().upper()

    if df.shape[1] > 3 and pd.notna(df.iloc[0, 3]):
        try:
            val = df.iloc[0, 3]
            dt = val if isinstance(val, (pd.Timestamp, datetime)) else pd.to_datetime(val)
            result["extreme_date"] = dt.strftime("%d.%m.%Y")
        except Exception:
            pass

    if df.shape[0] > 1 and df.shape[1] >= 2:
        for i in range(1, df.shape[0]):
            t_raw, w_raw = df.iloc[i, 0], df.iloc[i, 1]
            if pd.isna(t_raw) or pd.isna(w_raw):
                continue
            w = str(w_raw).strip().lower()
            if w in ("вверх", "рейндж", "вниз"):
                result["w_forms"][str(t_raw).strip().upper()] = w

    return result


# ============================================================
# Загрузка рыночных данных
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

    if not ext_map:
        st.warning(
            f"EXT_PRICE пуст: CMC не вернул исторические данные на {ext_date_iso}. "
            "Проверь доступность API в логах."
        )

    return df_current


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

    w_file = st.file_uploader(
        "Excel с W-формациями",
        type=["xlsx", "xls"],
        key="upl_w",
        help="Файл «W формация.xlsx»: W-формации (B), валюта (C1), дата экстремума (D1).",
    )

    if w_file is not None:
        _hash = hashlib.md5(w_file.getvalue()).hexdigest()
        if st.session_state.get("_w_applied_hash") != _hash:
            try:
                parsed = parse_w_file(pd.ExcelFile(w_file))
                if parsed["extreme_date"]:
                    state.set_global("extreme_date", parsed["extreme_date"])
                if parsed["currency"] and parsed["currency"] in CURRENCIES:
                    state.set_global("currency", parsed["currency"])
                if parsed["w_forms"]:
                    st.session_state["w_forms_from_file"] = parsed["w_forms"]
                st.session_state["_w_applied_hash"] = _hash
                st.success(
                    f"W={len(parsed['w_forms'])}, дата={parsed['extreme_date']}, "
                    f"валюта={parsed['currency']}"
                )
                st.rerun()
            except Exception as e:
                st.error(f"Ошибка парсинга: {e}")

    st.divider()

    st.text_input(
        "Дата экстремума (DD.MM.YYYY)",
        value=G.get("extreme_date", "27.11.2022"),
        key="sb_extreme",
        on_change=_sync_extreme,
    )

    curr_val = G.get("currency", "USDT")
    if curr_val not in CURRENCIES:
        curr_val = CURRENCIES[0]

    st.selectbox(
        "Валюта отображения", CURRENCIES,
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
    if st.button("Экспорт состояния в JSON"):
        st.session_state["_export_blob"] = storage.dumps(state.get_state())
    blob = st.session_state.get("_export_blob")
    if blob:
        st.download_button(
            "Скачать backup.json", data=blob,
            file_name="qckslvr-crypto-backup.json", mime="application/json",
        )


# ============================================================
# Данные
# ============================================================
G = state.get_state()["global"]
df_stocks = load_market_data(G["extreme_date"])

_tickers = (
    tuple(df_stocks["SECID"].dropna().astype(str).str.upper().unique())
    if not df_stocks.empty else ()
)

_w_file = st.session_state.get("w_forms_from_file", {})
if w_file is not None and _w_file:
    _w_forms = dict(_w_file)
    for t in _tickers:
        _w_forms.setdefault(t, "рейндж")
    _w_source = "файл"
elif not df_stocks.empty and "CMC_ID" in df_stocks.columns:
    _pairs = tuple(zip(df_stocks["SECID"].astype(str), df_stocks["CMC_ID"]))
    _w_forms = load_w_forms(_pairs, days_back=180)
    _w_source = "CMC"
else:
    _w_forms, _w_source = {}, "—"

if G.get("w_formations") != _w_forms:
    state.set_global("w_formations", _w_forms)

st.caption(
    f"Тикеров: **{len(df_stocks)}** · W-формаций: **{len(_w_forms)}** "
    f"(источник: {_w_source}) · Дата экстремума: **{G['extreme_date']}**"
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
        cols = [c for c in ["RANK", "SECID", "SHORTNAME", "PRICE", "EXT_PRICE",
                            "VALTODAY", "CHANGE_24H"] if c in df_stocks.columns]
        st.dataframe(df_stocks[cols].head(100), use_container_width=True)
    else:
        st.warning("Не удалось загрузить данные CMC.")


# ---------- РЕЙТИНГ ----------
with tab_rating:
    st.subheader("Рейтинг силы активов (топ-1000 CMC)")

    if df_stocks.empty:
        st.warning("Нет данных для рейтинга.")
    else:
        df_ranked = calc_ranking(
            df_stocks, _w_forms,
            G["extreme_date"],
            top_n=1000,
        )

        if df_ranked.empty:
            st.warning("Рейтинг пуст: RANK отсутствует в данных CMC.")
        else:
            sort_cols = ["total_score"]
            sort_asc = [False]
            if "RANK" in df_ranked.columns:
                sort_cols.append("RANK")
                sort_asc.append(True)
            df_ranked = df_ranked.sort_values(by=sort_cols, ascending=sort_asc)

            df_ranked["w_form"] = df_ranked["SECID"].map(
                lambda t: _w_forms.get(str(t).upper(), "—")
            )

            show_cols = {
                "RANK": "№",
                "SECID": "Тикер",
                "SHORTNAME": "Название",
                "PRICE": "Рыночная цена",
                "EXT_PRICE": "Цена на экстремуме",
                "strength": "Сила актива, %",
                "w_form": "W формация",
                "total_score": "Сумма баллов",
            }
            avail = {k: v for k, v in show_cols.items() if k in df_ranked.columns}
            df_show = df_ranked[list(avail.keys())].copy()
            df_show.columns = list(avail.values())
            df_show = df_show.reset_index(drop=True)
            df_show.index = df_show.index + 1

            # Форматирование цен как на CMC
            for col in ("Рыночная цена", "Цена на экстремуме"):
                if col in df_show.columns:
                    df_show[col] = df_show[col].map(fmt_price_cmc)

            if "Сила актива, %" in df_show.columns:
                df_show["Сила актива, %"] = df_show["Сила актива, %"].round(2)

            def _color_strength(val):
                try:
                    v = float(val)
                except (TypeError, ValueError):
                    return ""
                if v > 0:
                    return "background-color: #16a34a; color: white;"
                if v < 0:
                    return "background-color: #dc2626; color: white;"
                return ""

            try:
                styled = df_show.style.map(_color_strength, subset=["Сила актива, %"])
            except AttributeError:
                styled = df_show.style.applymap(_color_strength, subset=["Сила актива, %"])

            st.dataframe(styled, use_container_width=True, height=600)

            st.caption(
                "Баллы: Ранг (rank 1 = 100, rank 2 = 99, …) + "
                "W (вверх=100, рейндж=50, вниз=0) + "
                "Сила (>0 = 100, <0 = 0). Максимум 300."
            )


with tab_calc:
    st.subheader("Калькулятор сделок")
    st.info("Модуль будет добавлен в следующей версии.")

try:
    state.autosave()
except Exception:
    pass
