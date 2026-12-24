from __future__ import annotations

import hashlib
import re
from datetime import datetime

import pandas as pd
import streamlit as st

from core import state, storage
from core.cmc_historical import (
    fetch_cmc_current_snapshot,
    fetch_cmc_historical_map,
    get_cmc_debug_log,
)
from core.config import APP_TITLE, CURRENCIES
from core.ranking import calc_ranking
from ui.theme import inject_css

st.set_page_config(page_title=APP_TITLE, layout="wide", initial_sidebar_state="expanded")
inject_css()

# ============================================================
# Боковая панель: закрепление на десктопе + видимая кнопка на мобильных
# ============================================================
st.markdown(
    """
<style>
@media (min-width: 768px) {
    [data-testid="stSidebarCollapseButton"],
    [data-testid="stSidebar"] button[kind="header"],
    [data-testid="stSidebar"] [data-testid="baseButton-headerNoPadding"] {
        display: none !important;
    }
    section[data-testid="stSidebar"],
    [data-testid="stSidebar"] {
        transform: none !important;
        visibility: visible !important;
        display: block !important;
        left: 0 !important;
        min-width: 320px !important;
    }
    [data-testid="collapsedControl"],
    [data-testid="stExpandSidebarButton"] {
        display: none !important;
    }
}
@media (max-width: 767px) {
    [data-testid="collapsedControl"],
    [data-testid="stExpandSidebarButton"] {
        display: flex !important;
        visibility: visible !important;
        opacity: 1 !important;
        pointer-events: auto !important;
        position: fixed !important;
        top: 12px !important;
        left: 12px !important;
        z-index: 999999 !important;
        background-color: #1976D2 !important;
        color: #ffffff !important;
        border-radius: 12px !important;
        width: 44px !important;
        height: 44px !important;
        min-width: 44px !important;
        min-height: 44px !important;
        align-items: center !important;
        justify-content: center !important;
        box-shadow: 0 4px 12px rgba(0, 0, 0, 0.35) !important;
        border: 1px solid rgba(255, 255, 255, 0.25) !important;
    }
    [data-testid="collapsedControl"] svg,
    [data-testid="stExpandSidebarButton"] svg {
        fill: #ffffff !important;
        color: #ffffff !important;
        width: 22px !important;
        height: 22px !important;
    }
    [data-testid="stSidebarCollapseButton"] {
        display: flex !important;
        align-items: center !important;
        justify-content: center !important;
        min-width: 40px !important;
        min-height: 40px !important;
        background-color: rgba(255, 255, 255, 0.10) !important;
        border-radius: 8px !important;
    }
    section[data-testid="stSidebar"],
    [data-testid="stSidebar"] {
        width: 85vw !important;
        max-width: 340px !important;
    }
    .block-container {
        padding-top: 3.5rem !important;
    }
}
</style>
""",
    unsafe_allow_html=True,
)

S = state.get_state()
G = S["global"]

_CURRENCY_SET = set(str(x).upper() for x in CURRENCIES) | {"USDT", "USD", "BTC", "ETH", "RUB"}


# ============================================================
# Категории CMC → значки
# ============================================================
_CMC_BUCKETS: list[tuple[str, tuple[str, ...], str]] = [
    ("L1 блокчейны", (
        "layer-1", "l1", "layer-0", "blockchain", "smart-contracts-platform",
        "pow", "pos", "mineable", "sha-256", "store-of-value", "state-channel",
    ), "🔗"),
    ("L2 / Масштабирование", (
        "layer-2", "l2", "scaling", "rollup", "optimistic", "zk-rollup",
        "zero-knowledge-rollup", "plasma",
    ), "⚡"),
    ("DeFi", (
        "defi", "dex", "decentralized-exchange", "lending", "yield-farming",
        "liquid-staking", "liquid-staking-tokens", "amm", "perpetuals",
        "derivatives", "options", "insurance", "money-market", "yield",
    ), "🏦"),
    ("AI / DePIN", (
        "ai", "artificial-intelligence", "depin", "machine-learning",
        "big-data", "ai-agents", "gpu",
    ), "🤖"),
    ("Мемы", (
        "memes", "meme", "dog-themed", "cat-themed", "frog-themed",
        "elon-musk-inspired",
    ), "🐸"),
    ("Приватность", (
        "privacy", "privacy-coins", "zero-knowledge", "zk", "mixer",
    ), "🔒"),
    ("Биржевые токены", (
        "exchange-based-tokens", "centralized-exchange", "cex", "dex-token",
        "decentralized-exchange-token",
    ), "💱"),
    ("RWA / Золото", (
        "real-world-assets", "rwa", "tokenized-gold", "gold", "commodities",
        "real-estate", "tokenized-real-estate", "treasury",
    ), "🥇"),
    ("Инфраструктура", (
        "infrastructure", "oracle", "storage", "cloud", "data-availability",
        "interoperability", "cross-chain", "bridge", "wallet", "identity",
        "smart-contract-platform",
    ), "🔧"),
    ("Стейблкоины", (
        "stablecoin", "usd-stablecoin", "asset-backed-stablecoin",
        "algorithmic-stablecoin", "fiat-stablecoin",
    ), "💵"),
]
_CMC_DEFAULT_ICON = "🧩"


def _tag_to_icon(tag: str) -> str:
    t = str(tag).strip().lower()
    if not t:
        return ""
    for _label, keywords, icon in _CMC_BUCKETS:
        for kw in keywords:
            if kw in t:
                return icon
    return _CMC_DEFAULT_ICON


def render_category_icons(raw, max_icons: int = 4) -> str:
    """'layer-1, defi, memes' → '🔗🏦🐸' (до max_icons уникальных)."""
    if raw is None:
        return "—"
    s = str(raw).strip()
    if not s or s.lower() in ("nan", "none"):
        return "—"
    tags = [t.strip() for t in s.split(",") if t.strip()]
    if not tags:
        return "—"
    icons: list[str] = []
    seen: set[str] = set()
    for tag in tags:
        ic = _tag_to_icon(tag)
        if ic and ic not in seen:
            seen.add(ic)
            icons.append(ic)
        if len(icons) >= max_icons:
            break
    return "".join(icons) if icons else _CMC_DEFAULT_ICON


def render_category_legend() -> None:
    """Expander с расшифровкой значков."""
    with st.expander("ℹ️ Легенда категорий CMC (значки)", expanded=False):
        items = [(label, icon) for label, _kw, icon in _CMC_BUCKETS] + [("Прочее", _CMC_DEFAULT_ICON)]
        cols = st.columns(2)
        for i, (label, icon) in enumerate(items):
            cols[i % 2].markdown(f"### {icon}  \n**{label}**")
        st.caption(
            "Значок определяется по тегам CMC (`tagNames`). "
            "Если тег не распознан — используется 🧩. "
            "В таблице показывается до 4 уникальных категорий на монету."
        )


def _categories_series(df: pd.DataFrame) -> pd.Series:
    if "CATEGORIES" not in df.columns:
        return pd.Series(["—"] * len(df), index=df.index)
    return df["CATEGORIES"].fillna("").astype(str).map(render_category_icons)


# ============================================================
# Форматирование
# ============================================================
def fmt_price_ru(value, currency: str = "USD") -> str:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "—"
    if v <= 0:
        return "—"

    curr = (currency or "USD").upper()
    if curr in ("BTC", "ETH"):
        decimals = 4 if v >= 1 else (6 if v >= 0.001 else 10)
    else:
        decimals = 2 if v >= 1 else (4 if v >= 0.01 else 10)

    if decimals >= 10:
        s = f"{v:.10f}".rstrip("0").rstrip(".")
    else:
        s = f"{v:,.{decimals}f}"

    s = s.replace(",", " ").replace(".", ",")

    if curr in ("USD", "USDT"):
        return f"${s}"
    if curr == "BTC":
        return f"₿{s}"
    if curr == "ETH":
        return f"Ξ{s}"
    if curr == "RUB":
        return f"{s} ₽"
    return f"{s} {curr}"


def fmt_pct_ru(value) -> str:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "—"
    s = f"{v:.2f}".replace(".", ",")
    return f"+{s}%" if v > 0 else f"{s}%"


def fmt_strength_emoji(value, has_data: bool = True) -> str:
    if not has_data:
        return "—"
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "—"
    s = fmt_pct_ru(v)
    if v > 0:
        return f"🟢 {s}"
    if v < 0:
        return f"🔴 {s}"
    return f"⚪ {s}"


def fmt_date_ru(value) -> str:
    if value is None:
        return "—"
    s = str(value).strip()
    if not s or s.lower() in ("nan", "none", "nat"):
        return "—"
    try:
        return pd.to_datetime(s, utc=True).strftime("%d.%m.%Y")
    except Exception:
        return "—"


def make_ticker_url(slug, symbol) -> str:
    sym = str(symbol).upper().strip()
    sl = str(slug).strip() if slug and str(slug) != "nan" else sym.lower()
    if not sl:
        sl = sym.lower()
    return f"https://coinmarketcap.com/currencies/{sl}/?tick={sym}"


def _re_match_date(s: str) -> bool:
    return bool(re.search(r"\d{2,4}[-./]\d{1,2}[-./]\d{1,4}", s))


# ============================================================
# Парсер «W формация.xlsx»
# ============================================================
def parse_w_file(xls: pd.ExcelFile) -> dict:
    sheet = "Лист1" if "Лист1" in xls.sheet_names else xls.sheet_names[0]
    df = pd.read_excel(xls, sheet_name=sheet, header=None)

    result = {"currency": None, "extreme_date": None, "w_forms": {}, "old_ticker_map": {}}
    if df.shape[0] == 0:
        return result

    header = df.iloc[0].tolist()
    ticker_col = old_col = None
    currency_val = None
    dates: list[datetime] = []

    for idx, cell in enumerate(header):
        if pd.isna(cell):
            continue
        s = str(cell).strip()
        sl = s.lower()
        if "старый" in sl or "old" in sl:
            old_col = idx
        elif ("тикер" in sl or "ticker" in sl or "symbol" in sl) and ticker_col is None:
            ticker_col = idx
        if s.upper() in _CURRENCY_SET:
            currency_val = s.upper()

        dt = None
        if isinstance(cell, (pd.Timestamp, datetime)):
            dt = cell
        elif _re_match_date(s):
            try:
                dt = pd.to_datetime(s)
            except Exception:
                dt = None
        if dt is not None and not pd.isna(dt):
            dates.append(dt)

    if ticker_col is None:
        ticker_col = 1 if old_col == 0 else 0

    dir_col = ticker_col + 1
    if dir_col >= df.shape[1]:
        dir_col = ticker_col - 1 if ticker_col > 0 else 1

    if currency_val:
        result["currency"] = currency_val
    if dates:
        try:
            result["extreme_date"] = min(dates).strftime("%d.%m.%Y")
        except Exception:
            pass

    for i in range(1, df.shape[0]):
        row = df.iloc[i]
        if ticker_col >= len(row) or dir_col >= len(row):
            continue
        t_raw, w_raw = row.iloc[ticker_col], row.iloc[dir_col]
        if pd.isna(t_raw) or pd.isna(w_raw):
            continue
        ticker = str(t_raw).strip().upper()
        w = str(w_raw).strip().lower()
        if w not in ("вверх", "рейндж", "вниз"):
            continue
        result["w_forms"][ticker] = w
        if old_col is not None and old_col < len(row):
            o_raw = row.iloc[old_col]
            if not pd.isna(o_raw) and str(o_raw).strip():
                result["old_ticker_map"][ticker] = str(o_raw).strip().upper()

    return result


# ============================================================
# Загрузка данных
# ============================================================
@st.cache_data(ttl=3600, show_spinner="Загрузка данных CMC (текущие + исторические)...")
def load_market_data(ext_date: str, currency: str, old_map_items: tuple) -> pd.DataFrame:
    old_map = dict(old_map_items)
    df_current = fetch_cmc_current_snapshot(convert=currency)
    if df_current.empty:
        return df_current

    try:
        ext_date_iso = datetime.strptime(ext_date, "%d.%m.%Y").strftime("%Y-%m-%d")
    except ValueError:
        ext_date_iso = ext_date

    current_prices: dict[str, float] = {}
    for ref in ("BTC", "ETH"):
        try:
            m = df_current["SECID"].astype(str).str.upper() == ref
            if m.any():
                current_prices[ref] = float(df_current.loc[m, "PRICE"].iloc[0])
        except (ValueError, IndexError):
            pass

    try:
        ext_map = fetch_cmc_historical_map(
            ext_date_iso,
            convert=currency,
            max_coins=1000,
            current_prices=current_prices,
        ) or {}
    except Exception as e:
        st.warning(f"CMC historical ({ext_date_iso}): {e}")
        ext_map = {}

    df_current = df_current.copy()

    def _ext_price(ticker: str) -> float:
        t = str(ticker).upper()
        val = ext_map.get(t)
        if not val:
            old_t = old_map.get(t)
            if old_t:
                val = ext_map.get(old_t.upper())
        try:
            return float(val or 0.0)
        except (TypeError, ValueError):
            return 0.0

    df_current["EXT_PRICE"] = df_current["SECID"].map(_ext_price)

    if not ext_map:
        st.warning(f"Исторические цены на {ext_date_iso} ({currency}) не получены.")
    else:
        st.info(f"Цен на экстремум загружено: {len(ext_map)}")

    return df_current


def _sync(key: str, gkey: str) -> None:
    state.set_global(gkey, st.session_state[key])


def _sync_extreme() -> None:
    val = st.session_state.sb_extreme
    try:
        datetime.strptime(val, "%d.%m.%Y")
        state.set_global("extreme_date", val)
        st.rerun()
    except ValueError:
        st.error("Формат даты: DD.MM.YYYY")


# ============================================================
# Кастомная сортировка «Сила актива» (градусник)
# ============================================================
def _sort_by_strength(df_in: pd.DataFrame) -> pd.DataFrame:
    """
    Кастомная сортировка «градусник» для колонки «Сила актива»:
      1) +большее → +меньшее (по убыванию)
      2) 0 (BTC, якорь)
      3) −минимальный → −больший (по убыванию, т.е. от -0.01 к -200)
      4) NaN / нет данных — в хвосте
    """
    df = df_in.copy()
    s = df["strength"]

    # Группа: 1 = плюс, 2 = ноль (BTC), 3 = минус, 4 = нет данных
    group = pd.Series(4, index=df.index, dtype=int)
    group[s > 0] = 1
    group[s == 0] = 2
    group[s < 0] = 3

    # Внутри группы: обычное убывание значения
    order = s.fillna(-float("inf"))

    df["_sg"] = group
    df["_so"] = order
    df = df.sort_values(["_sg", "_so"], ascending=[True, False]).reset_index(drop=True)
    return df.drop(columns=["_sg", "_so"])


# ============================================================
# Сайдбар
# ============================================================
with st.sidebar:
    st.header("Настройки")

    w_file = st.file_uploader(
        "Excel с W-формациями",
        type=["xlsx", "xls"],
        key="upl_w",
        help="Колонки: Старый тикер, Тикер, W-формация, валюта, дата экстремума.",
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
                st.session_state["old_ticker_map"] = parsed["old_ticker_map"]

                st.session_state["_w_applied_hash"] = _hash
                st.session_state.pop("sb_extreme", None)
                st.session_state.pop("sb_currency", None)
                st.success(
                    f"W={len(parsed['w_forms'])}, старых={len(parsed['old_ticker_map'])}, "
                    f"дата={parsed['extreme_date']}, валюта={parsed['currency']}"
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
# Данные
# ============================================================
G = state.get_state()["global"]
currency = (G.get("currency") or "USD").upper()
old_ticker_map = st.session_state.get("old_ticker_map", {})
old_map_items = tuple(sorted(old_ticker_map.items()))

df_stocks = load_market_data(G["extreme_date"], currency, old_map_items)

_tickers = (
    tuple(df_stocks["SECID"].dropna().astype(str).str.upper().unique())
    if not df_stocks.empty
    else ()
)

_w_file = st.session_state.get("w_forms_from_file", {})
if w_file is not None and _w_file:
    _w_forms = dict(_w_file)
    _w_source = "файл"
else:
    _w_forms = {}
    _w_source = "нет данных (прикрепите W файл)"

if G.get("w_formations") != _w_forms:
    state.set_global("w_formations", _w_forms)

st.caption(
    f"Тикеров: **{len(df_stocks)}** · W-формаций: **{len(_w_forms)}** "
    f"(источник: {_w_source}) · Дата экстремума: **{G['extreme_date']}** · "
    f"Валюта: **{currency}**"
)

# Панель отладки CMC
_dbg_lines = get_cmc_debug_log()
if _dbg_lines:
    _no_ext = df_stocks.empty or df_stocks.get(
        "EXT_PRICE", pd.Series(dtype=float)
    ).fillna(0).le(0).all()
    with st.expander(f"🔍 Отладка CMC ({len(_dbg_lines)} строк)", expanded=_no_ext):
        st.code("\n".join(_dbg_lines[-80:]), language="text")

# Легенда значков категорий CMC
render_category_legend()

_COL_CONFIG = {
    "Лого": st.column_config.ImageColumn("Лого", width="small"),
    "Тикер": st.column_config.LinkColumn("Тикер", display_text=r"tick=([^&]+)"),
    "Категории CMC": st.column_config.TextColumn("Категории CMC", width="small"),
    "Сумма баллов": st.column_config.NumberColumn("Сумма баллов", format="%d"),
    "№": st.column_config.NumberColumn("№", format="%d"),
}


# ============================================================
# Вкладки
# ============================================================
tab_market, tab_rating, tab_calc = st.tabs(
    ["Обзор рынка", "Рейтинг силы", "Калькулятор сделок"]
)


# ---------- ОБЗОР РЫНКА ----------
with tab_market:
    st.subheader("Обзор рынка")
    if df_stocks.empty:
        st.warning("Не удалось загрузить данные CMC.")
    else:
        df_m = df_stocks.copy()
        df_m["TICKER_URL"] = df_m.apply(
            lambda r: make_ticker_url(r.get("SLUG"), r.get("SECID")), axis=1
        )
        if "RANK" in df_m.columns:
            df_m = df_m.sort_values("RANK", na_position="last")
        df_m = df_m.head(200)

        disp = pd.DataFrame({
            "Лого": df_m["LOGO"].fillna("") if "LOGO" in df_m.columns else "",
            "№": pd.to_numeric(df_m["RANK"], errors="coerce").fillna(0).astype(int)
                 if "RANK" in df_m.columns else 0,
            "Тикер": df_m["TICKER_URL"],
            "Название": df_m["SHORTNAME"].fillna(""),
            "Категории CMC": _categories_series(df_m),
            "Дата размещения": df_m["DATE_ADDED"].map(fmt_date_ru)
                               if "DATE_ADDED" in df_m.columns else "—",
            "Рыночная цена": df_m["PRICE"].map(lambda v: fmt_price_ru(v, currency)),
            "Цена на экстремуме": df_m["EXT_PRICE"].map(lambda v: fmt_price_ru(v, currency)),
            "Объём 24ч": df_m["VALTODAY"].map(lambda v: fmt_price_ru(v, currency))
                         if "VALTODAY" in df_m.columns else "",
            "Изм. 24ч, %": df_m["CHANGE_24H"].map(fmt_pct_ru)
                           if "CHANGE_24H" in df_m.columns else "",
        })
        st.dataframe(disp, column_config=_COL_CONFIG, width="stretch", height=650, hide_index=True)


# ---------- РЕЙТИНГ ----------
with tab_rating:
    st.subheader("Рейтинг силы активов (топ-1000 CMC)")

    if df_stocks.empty:
        st.warning("Нет данных для рейтинга.")
    else:
        # Якорь BTC: берём из строк BTC в df_stocks
        btc_rows = df_stocks[df_stocks["SECID"].str.upper() == "BTC"]
        btc_ext = float(btc_rows["EXT_PRICE"].iloc[0]) if "EXT_PRICE" in btc_rows.columns and not btc_rows.empty else 0.0
        btc_curr = float(btc_rows["PRICE"].iloc[0]) if not btc_rows.empty else 0.0

        df_ranked = calc_ranking(
            df_stocks,
            w_forms=_w_forms,
            extreme_date=G["extreme_date"],
            btc_ext=btc_ext,
            btc_curr=btc_curr,
            top_n=1000,
        )

        if df_ranked.empty:
            st.warning("Рейтинг пуст: RANK отсутствует в данных CMC.")
        else:
            df_ranked["w_form"] = (
                df_ranked["w_form_raw"].fillna("").replace("", "—")
                if "w_form_raw" in df_ranked.columns
                else "—"
            )

            if "DATE_ADDED" in df_ranked.columns:
                _dates = pd.to_datetime(df_ranked["DATE_ADDED"], errors="coerce", utc=True)
                _dates = _dates.dt.tz_localize(None).dt.normalize()
            else:
                df_ranked["DATE_ADDED"] = ""
                _dates = pd.Series([pd.NaT] * len(df_ranked), index=df_ranked.index)
            df_ranked["_date_added_dt"] = _dates

            # ---------- ФИЛЬТРЫ ----------
            with st.container(border=True):
                st.markdown("**Фильтры**")

                f_col1, f_col2, f_col3 = st.columns([1.3, 1.5, 1.2])
                with f_col1:
                    search_q = st.text_input(
                        "Поиск по имени / тикеру", value="", key="flt_search",
                        placeholder="Например: BTC, Ethereum…",
                    )
                with f_col2:
                    score_min, score_max = st.slider(
                        "Сумма баллов", 0, 300, (0, 300), 1, key="flt_score",
                    )
                with f_col3:
                    w_options = sorted(df_ranked["w_form"].dropna().unique().tolist())
                    w_selected = st.multiselect(
                        "W формация", options=w_options, default=[],
                        key="flt_w", placeholder="Все",
                    )

                f_col4, f_col5, f_col6 = st.columns([1, 1, 1.6])
                with f_col4:
                    price_min = st.number_input(
                        f"Цена от ({currency})", min_value=0.0, value=0.0,
                        step=0.01, format="%.8f", key="flt_price_min",
                        help="0 — без нижней границы",
                    )
                with f_col5:
                    price_max = st.number_input(
                        f"Цена до ({currency})", min_value=0.0, value=0.0,
                        step=0.01, format="%.8f", key="flt_price_max",
                        help="0 — без верхней границы",
                    )
                with f_col6:
                    strength_mode = st.selectbox(
                        "Сила актива",
                        options=["Все", "Только с данными",
                                 "Только сильные (> 0%)", "Только слабые (< 0%)"],
                        index=0, key="flt_strength",
                    )

                f_col7, f_col8, f_col9 = st.columns([1, 1, 1.6])
                with f_col7:
                    date_from = st.date_input(
                        "Дата размещения (от)", value=None,
                        format="DD.MM.YYYY", key="flt_date_from",
                        help="Пусто — без ограничения. dateAdded на CMC.",
                    )
                with f_col8:
                    date_to = st.date_input(
                        "Дата размещения (до)", value=None,
                        format="DD.MM.YYYY", key="flt_date_to",
                        help="Пусто — без ограничения. dateAdded на CMC.",
                    )
                with f_col9:
                    st.caption("Дата добавления монеты в базу CMC (dateAdded).")

            # ---------- СОРТИРОВКА КНОПКАМИ ----------
            if "rating_sort" not in st.session_state:
                st.session_state["rating_sort"] = "Баллы ↓"

            st.markdown("#### Сортировка")
            sort_options = ["Баллы ↓", "Баллы ↑", "Тикер", "Сила актива ↓", "Объём 24ч ↓", "Капитализация ↓"]
            sort_cols = st.columns(len(sort_options))
            for col, opt in zip(sort_cols, sort_options):
                with col:
                    if st.button(
                        opt,
                        key=f"sort_btn_{opt}",
                        use_container_width=True,
                        type="primary" if st.session_state["rating_sort"] == opt else "secondary",
                    ):
                        st.session_state["rating_sort"] = opt
                        st.rerun()

            sort_by = st.session_state["rating_sort"]

            # ---------- ПРИМЕНЕНИЕ ФИЛЬТРОВ ----------
            df_f = df_ranked.copy()

            if search_q.strip():
                q = search_q.strip().lower()
                mask_q = (
                    df_f["SECID"].astype(str).str.lower().str.contains(q, na=False)
                    | df_f["SHORTNAME"].astype(str).str.lower().str.contains(q, na=False)
                )
                df_f = df_f[mask_q]

            df_f = df_f[df_f["total_score"].between(score_min, score_max, inclusive="both")]

            if w_selected:
                df_f = df_f[df_f["w_form"].isin(w_selected)]

            price_series = pd.to_numeric(df_f["PRICE"], errors="coerce").fillna(0.0)
            if price_min > 0:
                df_f = df_f[price_series >= price_min]
                price_series = pd.to_numeric(df_f["PRICE"], errors="coerce").fillna(0.0)
            if price_max > 0:
                df_f = df_f[price_series <= price_max]

            if strength_mode == "Только с данными":
                df_f = df_f[df_f["has_ext_data"].fillna(False).astype(bool)]
            elif strength_mode == "Только сильные (> 0%)":
                df_f = df_f[df_f["has_ext_data"].fillna(False).astype(bool) & (df_f["strength"] > 0)]
            elif strength_mode == "Только слабые (< 0%)":
                df_f = df_f[df_f["has_ext_data"].fillna(False).astype(bool) & (df_f["strength"] < 0)]

            if date_from is not None:
                df_f = df_f[df_f["_date_added_dt"] >= pd.Timestamp(date_from).normalize()]
            if date_to is not None:
                df_f = df_f[df_f["_date_added_dt"] <= pd.Timestamp(date_to).normalize()]

            # ---------- ПРИМЕНЕНИЕ СОРТИРОВКИ ----------
            if sort_by == "Сила актива ↓":
                df_f = _sort_by_strength(df_f)
            elif sort_by == "Баллы ↓":
                df_f = df_f.sort_values("total_score", ascending=False, na_position="last").reset_index(drop=True)
            elif sort_by == "Баллы ↑":
                df_f = df_f.sort_values("total_score", ascending=True, na_position="last").reset_index(drop=True)
            elif sort_by == "Тикер":
                df_f = df_f.sort_values("SECID", ascending=True, na_position="last").reset_index(drop=True)
            elif sort_by == "Объём 24ч ↓":
                if "VALTODAY" in df_f.columns:
                    df_f = df_f.sort_values("VALTODAY", ascending=False, na_position="last").reset_index(drop=True)
                else:
                    df_f = df_f.sort_values("total_score", ascending=False, na_position="last").reset_index(drop=True)
            elif sort_by == "Капитализация ↓":
                if "MCAP" in df_f.columns:
                    df_f = df_f.sort_values("MCAP", ascending=False, na_position="last").reset_index(drop=True)
                elif "MARKET_CAP" in df_f.columns:
                    df_f = df_f.sort_values("MARKET_CAP", ascending=False, na_position="last").reset_index(drop=True)
                else:
                    df_f = df_f.sort_values("total_score", ascending=False, na_position="last").reset_index(drop=True)

            st.caption(f"Показано: **{len(df_f)}** из **{len(df_ranked)}** монет")

            if df_f.empty:
                st.info("По заданным фильтрам ничего не найдено.")
            else:
                df_f["TICKER_URL"] = df_f.apply(
                    lambda r: make_ticker_url(r.get("SLUG"), r.get("SECID")), axis=1
                )
                if "has_ext_data" in df_f.columns:
                    _strength_disp = [
                        fmt_strength_emoji(s, h)
                        for s, h in zip(df_f["strength"], df_f["has_ext_data"])
                    ]
                else:
                    _strength_disp = df_f["strength"].map(fmt_strength_emoji)

                disp = pd.DataFrame({
                    "Лого": df_f["LOGO"].fillna("") if "LOGO" in df_f.columns else "",
                    "№": pd.to_numeric(df_f["RANK"], errors="coerce").fillna(0).astype(int),
                    "Тикер": df_f["TICKER_URL"],
                    "Название": df_f["SHORTNAME"].fillna(""),
                    "Категории CMC": _categories_series(df_f),
                    "Дата размещения": df_f["DATE_ADDED"].map(fmt_date_ru),
                    "Рыночная цена": df_f["PRICE"].map(lambda v: fmt_price_ru(v, currency)),
                    "Цена на экстремуме": df_f["EXT_PRICE"].map(lambda v: fmt_price_ru(v, currency)),
                    "Сила актива, %": _strength_disp,
                    "W формация": df_f["w_form"],
                    "Сумма баллов": df_f["total_score"].astype(int),
                })
                st.dataframe(disp, column_config=_COL_CONFIG, width="stretch",
                             height=700, hide_index=True)

                st.caption(
                    "Баллы: Ранг (rank 1 = 100, rank 2 = 99, …) + "
                    "W (вверх=100, рейндж=50, вниз=0, нет данных=0) + "
                    "Сила vs BTC (>0 = 100, -5..0 = 50, <-5 = 0, нет данных=0). Максимум 300. "
                    "BTC всегда = 0% (якорь)."
                )


# ---------- КАЛЬКУЛЯТОР ----------
with tab_calc:
    st.subheader("Калькулятор сделок")
    st.info("Модуль будет добавлен в следующей версии.")

    if not df_stocks.empty:
        st.markdown("**Справочник активов**")
        df_ref = df_stocks.copy()
        if _w_file:
            wanted = set(_w_file.keys())
            df_ref = df_ref[df_ref["SECID"].astype(str).str.upper().isin(wanted)]
        if "RANK" in df_ref.columns:
            df_ref = df_ref.sort_values("RANK", na_position="last")
        df_ref = df_ref.head(200)
        df_ref["TICKER_URL"] = df_ref.apply(
            lambda r: make_ticker_url(r.get("SLUG"), r.get("SECID")), axis=1
        )
        df_ref["w_form"] = df_ref["SECID"].astype(str).str.upper().map(
            lambda t: _w_forms.get(t, "—")
        )
        disp_ref = pd.DataFrame({
            "Лого": df_ref["LOGO"].fillna("") if "LOGO" in df_ref.columns else "",
            "№": pd.to_numeric(df_ref["RANK"], errors="coerce").fillna(0).astype(int)
                 if "RANK" in df_ref.columns else 0,
            "Тикер": df_ref["TICKER_URL"],
            "Название": df_ref["SHORTNAME"].fillna(""),
            "Категории CMC": _categories_series(df_ref),
            "Дата размещения": df_ref["DATE_ADDED"].map(fmt_date_ru)
                               if "DATE_ADDED" in df_ref.columns else "—",
            "Рыночная цена": df_ref["PRICE"].map(lambda v: fmt_price_ru(v, currency)),
            "Цена на экстремуме": df_ref["EXT_PRICE"].map(lambda v: fmt_price_ru(v, currency)),
            "W формация": df_ref["w_form"],
        })
        st.dataframe(disp_ref, column_config=_COL_CONFIG, width="stretch",
                     height=500, hide_index=True)

try:
    state.autosave()
except Exception:
    pass
