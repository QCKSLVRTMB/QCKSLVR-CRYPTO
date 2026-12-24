from __future__ import annotations

import streamlit as st
import pandas as pd

from core.ranking import calc_ranking, get_asset_color
from core import state
from ui.theme import fmt_price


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

    group = pd.Series(4, index=df.index, dtype=int)  # 4 = NaN по умолчанию
    group[s > 0] = 1
    group[s == 0] = 2
    group[s < 0] = 3

    order = s.fillna(-float("inf"))

    df["_sg"] = group
    df["_so"] = order
    df = df.sort_values(["_sg", "_so"], ascending=[True, False]).reset_index(drop=True)
    return df.drop(columns=["_sg", "_so"])


def _style_rows(row):
    """Цветовая индикация строк по сумме баллов и силе актива."""
    styles = [""] * len(row)
    score = row.get("total_score", 0)
    strength = row.get("strength", 0)

    if score >= 200 and strength > 0:
        bg = "#dcfce7"  # светло-зелёный
        fg = "#166534"
    elif score >= 150:
        bg = "#fef9c3"  # светло-жёлтый
        fg = "#854d0e"
    else:
        bg = "#fee2e2"  # светло-красный
        fg = "#991b1b"

    # Красим все ячейки строки
    for i in range(len(styles)):
        styles[i] = f"background-color: {bg}; color: {fg};"
    return styles


def _format_strength(v):
    """Форматирование силы актива: +198.35%, 0.00%, -167.53%, —."""
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return "—"
    try:
        v = float(v)
    except (TypeError, ValueError):
        return "—"
    return f"{v:+.2f}%"


def _format_price(v, currency: str = "USDT"):
    """Форматирование цены через адаптивную точность."""
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return "—"
    try:
        v = float(v)
    except (TypeError, ValueError):
        return "—"
    if currency in ("BTC", "ETH"):
        return f"{v:.8f}".rstrip("0").rstrip(".") + " " + currency
    if currency == "RUB":
        return fmt_price(v) + " ₽"
    return "$" + fmt_price(v)


def _reset_filters():
    for k in (
        "rating_search",
        "rating_min_score",
        "rating_w",
        "rating_category",
        "rating_price_from",
        "rating_price_to",
        "rating_date_from",
        "rating_date_to",
    ):
        st.session_state.pop(k, None)
    st.session_state["rating_sort"] = "Баллы ↓"
    st.rerun()


def render_rating(df_stocks: pd.DataFrame):
    st.subheader("Рейтинг криптовалют")

    if df_stocks is None or df_stocks.empty:
        st.warning("Нет данных. Загрузите Excel-файл в боковом меню.")
        return

    # Исходные данные: только монеты с ценой > 0
    df = df_stocks[df_stocks["PRICE"] > 0].copy()

    # Параметры из состояния
    extreme_date = state.g("extreme_date", "13.04.2025")
    w_forms = state.g("w_formations", {})
    currency = state.g("currency", "USDT")

    # Якорь BTC: берём из строк BTC в df_stocks
    btc_rows = df[df["SECID"].str.upper() == "BTC"]
    btc_ext = float(btc_rows["EXT_PRICE"].iloc[0]) if "EXT_PRICE" in btc_rows.columns and not btc_rows.empty else 0.0
    btc_curr = float(btc_rows["PRICE"].iloc[0]) if not btc_rows.empty else 0.0

    # Расчёт рейтинга
    df_ranked = calc_ranking(
        df,
        w_forms=w_forms,
        extreme_date=extreme_date,
        btc_ext=btc_ext,
        btc_curr=btc_curr,
    )

    if df_ranked.empty:
        st.info("Нет данных для рейтинга после фильтрации.")
        return

    # ============================================================
    # ФИЛЬТРЫ
    # ============================================================
    st.markdown("#### Фильтры")
    fc1, fc2, fc3, fc4 = st.columns([2, 1, 1, 1])
    with fc1:
        search = st.text_input(
            "Поиск по имени / тикеру",
            placeholder="Например: BTC, Ethereum...",
            key="rating_search",
            label_visibility="collapsed",
        )
    with fc2:
        min_score = st.number_input(
            "Сумма баллов",
            min_value=0,
            max_value=300,
            value=0,
            step=50,
            key="rating_min_score",
        )
    with fc3:
        w_filter = st.selectbox(
            "W-формация",
            ["Все", "вверх", "рейндж", "вниз", "без данных"],
            key="rating_w",
        )
    with fc4:
        category_filter = st.selectbox(
            "Категория CMC",
            ["Все", "L1 блокчейны", "L2 / Масштабирование", "DeFi", "AI / DePIN",
             "Мемы", "Приватность", "Биржевые токены", "RWA / Золото",
             "Инфраструктура", "Стейблкоины", "Прочее"],
            key="rating_category",
        )

    fc5, fc6, fc7, fc8 = st.columns(4)
    with fc5:
        price_from = st.number_input(
            "Цена от (USDT)",
            min_value=0.0,
            value=0.0,
            step=1.0,
            format="%.8f",
            key="rating_price_from",
        )
    with fc6:
        price_to = st.number_input(
            "Цена до (USDT)",
            min_value=0.0,
            value=0.0,
            step=1.0,
            format="%.8f",
            key="rating_price_to",
        )
    with fc7:
        date_from = st.date_input(
            "Дата размещения (от)",
            value=None,
            key="rating_date_from",
        )
    with fc8:
        date_to = st.date_input(
            "Дата размещения (до)",
            value=None,
            key="rating_date_to",
        )

    # ============================================================
    # СОРТИРОВКА КНОПКАМИ
    # ============================================================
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

    # ============================================================
    # ПРИМЕНЕНИЕ ФИЛЬТРОВ
    # ============================================================
    mask = pd.Series(True, index=df_ranked.index)

    if search:
        q = search.strip().upper()
        mask &= (
            df_ranked["SECID"].str.upper().str.contains(q, na=False, regex=False)
            | df_ranked["SHORTNAME"].str.upper().str.contains(q, na=False, regex=False)
        )

    if min_score > 0:
        mask &= df_ranked["total_score"] >= min_score

    if w_filter == "без данных":
        mask &= df_ranked["w_form_raw"] == ""
    elif w_filter != "Все":
        mask &= df_ranked["w_form_raw"] == w_filter

    if category_filter != "Все":
        if "CATEGORY_NAME" in df_ranked.columns:
            mask &= df_ranked["CATEGORY_NAME"] == category_filter

    if price_from > 0:
        mask &= df_ranked["PRICE"] >= price_from
    if price_to > 0:
        mask &= df_ranked["PRICE"] <= price_to

    if date_from is not None:
        if "FIRST_HIST" in df_ranked.columns:
            df_ranked["_hist_date"] = pd.to_datetime(df_ranked["FIRST_HIST"], errors="coerce")
            mask &= df_ranked["_hist_date"].dt.date >= date_from

    if date_to is not None:
        if "FIRST_HIST" in df_ranked.columns:
            if "_hist_date" not in df_ranked.columns:
                df_ranked["_hist_date"] = pd.to_datetime(df_ranked["FIRST_HIST"], errors="coerce")
            mask &= df_ranked["_hist_date"].dt.date <= date_to

    df_filtered = df_ranked[mask].copy()

    # ============================================================
    # ПРИМЕНЕНИЕ СОРТИРОВКИ
    # ============================================================
    if sort_by == "Сила актива ↓":
        df_filtered = _sort_by_strength(df_filtered)
    elif sort_by == "Баллы ↓":
        df_filtered = df_filtered.sort_values("total_score", ascending=False, na_position="last").reset_index(drop=True)
    elif sort_by == "Баллы ↑":
        df_filtered = df_filtered.sort_values("total_score", ascending=True, na_position="last").reset_index(drop=True)
    elif sort_by == "Тикер":
        df_filtered = df_filtered.sort_values("SECID", ascending=True, na_position="last").reset_index(drop=True)
    elif sort_by == "Объём 24ч ↓":
        df_filtered = df_filtered.sort_values("VALTODAY", ascending=False, na_position="last").reset_index(drop=True)
    elif sort_by == "Капитализация ↓":
        df_filtered = df_filtered.sort_values("MCAP", ascending=False, na_position="last").reset_index(drop=True)

    # ============================================================
    # ПОДГОТОВКА ДИСПЛЕЙНОГО DataFrame
    # ============================================================
    display_cols = [
        "SECID", "SHORTNAME", "RANK", "PRICE", "EXT_PRICE",
        "strength", "w_form_raw", "total_score",
    ]
    if "CATEGORY_NAME" in df_filtered.columns:
        display_cols.append("CATEGORY_NAME")
    if "VALTODAY" in df_filtered.columns:
        display_cols.append("VALTODAY")
    if "MCAP" in df_filtered.columns:
        display_cols.append("MCAP")
    if "FIRST_HIST" in df_filtered.columns:
        display_cols.append("FIRST_HIST")

    display_df = df_filtered[[c for c in display_cols if c in df_filtered.columns]].copy()

    # Переименование колонок для отображения
    rename_map = {
        "SECID": "Тикер",
        "SHORTNAME": "Название",
        "RANK": "Ранг CMC",
        "PRICE": "Рыночная цена",
        "EXT_PRICE": "Цена на экстремуме",
        "strength": "Сила актива, %",
        "w_form_raw": "W-формация",
        "total_score": "Сумма баллов",
        "CATEGORY_NAME": "Категория",
        "VALTODAY": "Объём 24ч",
        "MCAP": "Капитализация",
        "FIRST_HIST": "Дата размещения",
    }
    display_df = display_df.rename(columns={k: v for k, v in rename_map.items() if k in display_df.columns})

    # Форматирование значений
    if "Рыночная цена" in display_df.columns:
        display_df["Рыночная цена"] = display_df["Рыночная цена"].apply(lambda v: _format_price(v, currency))
    if "Цена на экстремуме" in display_df.columns:
        display_df["Цена на экстремуме"] = display_df["Цена на экстремуме"].apply(lambda v: _format_price(v, currency))
    if "Сила актива, %" in display_df.columns:
        display_df["Сила актива, %"] = display_df["Сила актива, %"].apply(_format_strength)
    if "Объём 24ч" in display_df.columns:
        display_df["Объём 24ч"] = display_df["Объём 24ч"].apply(lambda v: f"${v:,.0f}" if pd.notna(v) else "—")
    if "Капитализация" in display_df.columns:
        display_df["Капитализация"] = display_df["Капитализация"].apply(
            lambda v: f"${v/1e9:.2f} млрд" if pd.notna(v) and v >= 1e9 else (f"${v/1e6:.0f} млн" if pd.notna(v) else "—")
        )
    if "Дата размещения" in display_df.columns:
        display_df["Дата размещения"] = display_df["Дата размещения"].apply(
            lambda v: pd.to_datetime(v).strftime("%d.%m.%Y") if pd.notna(v) else "—"
        )
    if "W-формация" in display_df.columns:
        display_df["W-формация"] = display_df["W-формация"].apply(
            lambda v: v if v else "—"
        )

    # ============================================================
    # ОТОБРАЖЕНИЕ ТАБЛИЦЫ
    # ============================================================
    st.markdown(f"Показано: {len(display_df)} из {len(df_ranked)} монет")

    # Цветовая индикация строк
    styled_df = display_df.style.apply(_style_rows, axis=1)

    # Настройка колонок
    column_config = {
        "Тикер": st.column_config.TextColumn("Тикер", width="small"),
        "Название": st.column_config.TextColumn("Название", width="medium"),
        "Ранг CMC": st.column_config.NumberColumn("Ранг", width="small", format="%d"),
        "Рыночная цена": st.column_config.TextColumn("Рыночная цена", width="small"),
        "Цена на экстремуме": st.column_config.TextColumn("Цена на экстремуме", width="small"),
        "Сила актива, %": st.column_config.TextColumn("Сила актива", width="small"),
        "W-формация": st.column_config.TextColumn("W-форма", width="small"),
        "Сумма баллов": st.column_config.NumberColumn("Баллы", width="small", format="%d"),
        "Категория": st.column_config.TextColumn("Категория", width="small"),
        "Объём 24ч": st.column_config.TextColumn("Объём 24ч", width="small"),
        "Капитализация": st.column_config.TextColumn("Капитализация", width="small"),
        "Дата размещения": st.column_config.TextColumn("Дата размещения", width="small"),
    }

    st.dataframe(
        styled_df,
        use_container_width=True,
        hide_index=True,
        height=800,
        column_config=column_config,
    )

    # Кнопка сброса фильтров
    st.markdown("---")
    if st.button("Сбросить все фильтры", key="rating_reset"):
        _reset_filters()
