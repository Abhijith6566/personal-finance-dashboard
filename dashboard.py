"""
Personal Finance Dashboard (Streamlit + SQLite + Plaid)

Run locally:
    streamlit run dashboard.py
"""

from __future__ import annotations

from datetime import date, timedelta
import re

import pandas as pd
import streamlit as st

import db
import plaid_connect

US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA",
    "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD",
    "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ",
    "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC",
    "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY",
    "DC",
}
_TRAILING_STATE_RE = re.compile(r"(?:^|[\s,])([A-Z]{2})(?:\s+\d{5}(?:-\d{4})?)?\s*$")


def resolve_location(
    city: str, region: str, description: str, payment_channel: str
) -> str:
    """Format location as 'City, ST' or 'ST', falling back to description state or 'Online'."""
    c = (city or "").strip()
    r = (region or "").strip()
    if c and r:
        return f"{c}, {r}"
    if c:
        return c
    if r:
        return r

    # Fallback 1: check raw description for a trailing 2-letter US state code
    desc = (description or "").strip()
    match = _TRAILING_STATE_RE.search(desc)
    if match and match.group(1) in US_STATES:
        return match.group(1)

    # Fallback 3: label digital purchases as Online
    if (payment_channel or "").strip().lower() == "online":
        return "Online"

    return ""

st.set_page_config(
    page_title="Personal Finance Dashboard",
    page_icon="💳",
    layout="wide",
)

db.init_db()


@st.cache_data(ttl=15)
def load_accounts_df() -> pd.DataFrame:
    with db.get_connection() as conn:
        return pd.read_sql_query(
            """
            SELECT
                a.account_id,
                i.label AS bank,
                i.env,
                a.name,
                a.mask,
                a.type,
                a.subtype,
                a.available,
                a.current,
                a.credit_limit,
                a.currency,
                a.updated_at
            FROM accounts a
            JOIN items i ON i.item_id = a.item_id
            ORDER BY i.label, a.type, a.name
            """,
            conn,
        )


@st.cache_data(ttl=15)
def load_transactions_df() -> pd.DataFrame:
    with db.get_connection() as conn:
        df = pd.read_sql_query(
            """
            SELECT
                t.transaction_id,
                t.date,
                i.label AS bank,
                a.name AS account_name,
                a.type AS account_type,
                a.subtype AS account_subtype,
                COALESCE(NULLIF(t.merchant_name, ''), t.name) AS merchant,
                t.name AS description,
                t.amount,
                COALESCE(t.custom_category, t.category_primary, 'UNCATEGORIZED') AS category,
                t.category_primary AS plaid_category,
                t.category_detailed AS subcategory,
                t.custom_category,
                t.pending,
                t.payment_channel,
                t.location_address,
                t.location_city,
                t.location_region,
                t.location_postal_code,
                t.location_country,
                t.location_lat,
                t.location_lon
            FROM transactions t
            JOIN accounts a ON a.account_id = t.account_id
            JOIN items i ON i.item_id = t.item_id
            ORDER BY t.date DESC, t.transaction_id DESC
            """,
            conn,
        )
    if not df.empty:
        df["date"] = pd.to_datetime(df["date"])
        df["month"] = df["date"].dt.to_period("M").astype(str)
        df["location"] = [
            resolve_location(c, r, d, ch)
            for c, r, d, ch in zip(
                df["location_city"].fillna(""),
                df["location_region"].fillna(""),
                df["description"].fillna(""),
                df["payment_channel"].fillna(""),
            )
        ]
    return df


@st.cache_data(ttl=15)
def load_balance_history_df() -> pd.DataFrame:
    with db.get_connection() as conn:
        df = pd.read_sql_query(
            """
            SELECT
                bh.recorded_date,
                i.label || ' - ' || a.name AS account_label,
                a.type AS account_type,
                bh.current
            FROM balance_history bh
            JOIN accounts a ON a.account_id = bh.account_id
            JOIN items i ON i.item_id = a.item_id
            ORDER BY bh.recorded_date ASC
            """,
            conn,
        )
    if not df.empty:
        df["recorded_date"] = pd.to_datetime(df["recorded_date"])
    return df


def clear_caches() -> None:
    load_accounts_df.clear()
    load_transactions_df.clear()
    load_balance_history_df.clear()


# --- Sidebar Controls ---
st.sidebar.title("Personal Finance")
active_env = plaid_connect.get_plaid_env()
st.sidebar.caption(f"Plaid environment: **{active_env}**")

if st.sidebar.button("Sync Now from Plaid", type="primary", use_container_width=True):
    with st.spinner("Syncing accounts and transactions from Plaid..."):
        try:
            results = plaid_connect.sync_all_banks()
            clear_caches()
            if not results:
                st.sidebar.warning(
                    f"No saved banks for '{active_env}'. Run `python plaid_connect.py` to link one first."
                )
            else:
                added = sum(r["added"] for r in results)
                modified = sum(r["modified"] for r in results)
                st.sidebar.success(
                    f"Synced {len(results)} bank(s): +{added} added, {modified} updated."
                )
        except Exception as exc:
            st.sidebar.error(f"Sync failed: {exc}")

if st.sidebar.button("Full Re-sync (Backfill Locations)", use_container_width=True):
    with st.spinner("Re-syncing all transactions from Plaid to backfill locations..."):
        try:
            results = plaid_connect.sync_all_banks(full_resync=True)
            clear_caches()
            if not results:
                st.sidebar.warning(f"No saved banks for '{active_env}'.")
            else:
                total_tx = sum(r["added"] + r["modified"] for r in results)
                st.sidebar.success(
                    f"Backfilled {total_tx} transaction(s) across {len(results)} bank(s)."
                )
        except Exception as exc:
            st.sidebar.error(f"Full re-sync failed: {exc}")

st.sidebar.divider()

accounts_df = load_accounts_df()
tx_df = load_transactions_df()

if accounts_df.empty and tx_df.empty:
    st.title("Personal Finance Dashboard")
    st.info(
        "No financial data in `finance.db` yet.\n\n"
        "1. Configure `.env` with your Plaid credentials.\n"
        "2. Run `python plaid_connect.py` in your terminal to link a bank and sync.\n"
        "3. Refresh this page or click **Sync Now from Plaid** in the sidebar."
    )
    st.stop()

# Date range filter
date_preset = st.sidebar.selectbox(
    "Date Range",
    ["Last 30 Days", "This Month", "Last 90 Days", "Year to Date", "All Time", "Custom"],
    index=4,
)

today = date.today()
min_tx_date = tx_df["date"].min().date() if not tx_df.empty else today - timedelta(days=30)
max_tx_date = tx_df["date"].max().date() if not tx_df.empty else today

if date_preset == "Last 30 Days":
    start_date, end_date = today - timedelta(days=30), today
elif date_preset == "This Month":
    start_date, end_date = today.replace(day=1), today
elif date_preset == "Last 90 Days":
    start_date, end_date = today - timedelta(days=90), today
elif date_preset == "Year to Date":
    start_date, end_date = today.replace(month=1, day=1), today
elif date_preset == "All Time":
    start_date, end_date = min_tx_date, max(max_tx_date, today)
else:
    start_date = st.sidebar.date_input("Start Date", value=min_tx_date)
    end_date = st.sidebar.date_input("End Date", value=max(max_tx_date, today))

banks = sorted(accounts_df["bank"].dropna().unique().tolist())
selected_banks = st.sidebar.multiselect("Banks", banks, default=banks)

acct_types = sorted(accounts_df["type"].dropna().unique().tolist())
selected_types = st.sidebar.multiselect("Account Types", acct_types, default=acct_types)

exclude_transfers = st.sidebar.checkbox(
    "Exclude internal transfers & CC payments", value=True
)

# Apply filters
filtered_accounts = accounts_df[
    accounts_df["bank"].isin(selected_banks) & accounts_df["type"].isin(selected_types)
]

filtered_tx = tx_df.copy()
if not filtered_tx.empty:
    filtered_tx = filtered_tx[
        (filtered_tx["date"].dt.date >= start_date)
        & (filtered_tx["date"].dt.date <= end_date)
        & (filtered_tx["bank"].isin(selected_banks))
        & (filtered_tx["account_type"].isin(selected_types))
    ]
    if exclude_transfers:
        filtered_tx = filtered_tx[
            ~filtered_tx["category"].isin(db.TRANSFER_PRIMARY_CATEGORIES)
        ]

# --- Header & KPI Metrics ---
st.title("Personal Finance Dashboard")

# Plaid convention: amount > 0 is outflow (spending), amount < 0 is inflow (deposit/refund)
spending_df = (
    filtered_tx[filtered_tx["amount"] > 0] if not filtered_tx.empty else pd.DataFrame()
)
inflow_df = (
    filtered_tx[
        (filtered_tx["amount"] < 0) & (filtered_tx["account_type"] == "depository")
    ]
    if not filtered_tx.empty
    else pd.DataFrame()
)

total_inflow = float((-inflow_df["amount"]).sum()) if not inflow_df.empty else 0.0
total_spend = float(spending_df["amount"].sum()) if not spending_df.empty else 0.0
net_cash_flow = total_inflow - total_spend

cash_balance = float(
    filtered_accounts.loc[filtered_accounts["type"] == "depository", "current"]
    .fillna(0)
    .sum()
)
credit_balance = float(
    filtered_accounts.loc[filtered_accounts["type"] == "credit", "current"]
    .fillna(0)
    .sum()
)

c1, c2, c3, c4, c5 = st.columns(5)
c1.metric("Cash Inflow", f"${total_inflow:,.2f}")
c2.metric("Total Spending", f"${total_spend:,.2f}")
c3.metric("Net Cash Flow", f"${net_cash_flow:,.2f}")
c4.metric("Checking & Savings", f"${cash_balance:,.2f}")
c5.metric("Credit Card Balances", f"${credit_balance:,.2f}")

# --- Main Tabs ---
tab_overview, tab_locations, tab_accounts, tab_transactions = st.tabs(
    ["Overview & Categories", "Locations & Map", "Accounts & Balances", "Transactions & Overrides"]
)

with tab_overview:
    if spending_df.empty and inflow_df.empty:
        st.info("No transactions match the current filters.")
    else:
        col_left, col_right = st.columns(2)

        with col_left:
            st.subheader("Spending by Category")
            if spending_df.empty:
                st.write("No spending transactions in this range.")
            else:
                cat_summary = (
                    spending_df.groupby("category", as_index=False)
                    .agg(tx_count=("amount", "count"), total_spend=("amount", "sum"))
                    .sort_values("total_spend", ascending=False)
                )
                cat_summary["pct"] = (cat_summary["total_spend"] / total_spend * 100).round(1)
                st.bar_chart(cat_summary.set_index("category")["total_spend"])
                st.dataframe(
                    cat_summary.rename(
                        columns={
                            "category": "Category",
                            "tx_count": "Txns",
                            "total_spend": "Spend ($)",
                            "pct": "% of Spend",
                        }
                    ),
                    use_container_width=True,
                    hide_index=True,
                )

        with col_right:
            st.subheader("Monthly Cash Inflow vs. Spending")
            monthly_spend = (
                spending_df.groupby("month")["amount"].sum().rename("Spending")
                if not spending_df.empty
                else pd.Series(dtype=float, name="Spending")
            )
            monthly_inflow = (
                (-inflow_df.groupby("month")["amount"].sum()).rename("Inflow")
                if not inflow_df.empty
                else pd.Series(dtype=float, name="Inflow")
            )
            monthly_df = pd.concat([monthly_inflow, monthly_spend], axis=1).fillna(0).sort_index()
            if not monthly_df.empty:
                st.bar_chart(monthly_df)
                monthly_df["Net"] = monthly_df["Inflow"] - monthly_df["Spending"]
                st.dataframe(monthly_df.round(2), use_container_width=True)

with tab_locations:
    st.subheader("Spending by Location")
    if spending_df.empty:
        st.info("No spending transactions in this range.")
    else:
        map_df = spending_df.dropna(subset=["location_lat", "location_lon"]).copy()
        loc_df = spending_df[spending_df["location"] != ""].copy()

        if not map_df.empty:
            st.caption(f"Showing {len(map_df)} in-store purchase(s) with GPS coordinates.")
            st.map(
                map_df.rename(columns={"location_lat": "lat", "location_lon": "lon"})[
                    ["lat", "lon"]
                ]
            )
        else:
            st.info(
                "No GPS coordinates found on current transactions yet. "
                "If you synced before this update, click **Full Re-sync (Backfill Locations)** in the sidebar. "
                "(Note: online purchases usually don't include coordinates.)"
            )

        if not loc_df.empty:
            st.subheader("Top Cities / States")
            city_summary = (
                loc_df.groupby("location", as_index=False)
                .agg(tx_count=("amount", "count"), total_spend=("amount", "sum"))
                .sort_values("total_spend", ascending=False)
            )
            c_left, c_right = st.columns(2)
            with c_left:
                st.bar_chart(city_summary.set_index("location")["total_spend"].head(15))
            with c_right:
                st.dataframe(
                    city_summary.rename(
                        columns={
                            "location": "City, State",
                            "tx_count": "Txns",
                            "total_spend": "Spend ($)",
                        }
                    ),
                    use_container_width=True,
                    hide_index=True,
                )

with tab_accounts:
    st.subheader("Linked Accounts")
    display_accts = filtered_accounts[
        ["bank", "name", "mask", "type", "subtype", "available", "current", "credit_limit", "updated_at"]
    ]
    st.dataframe(display_accts, use_container_width=True, hide_index=True)

    hist_df = load_balance_history_df()
    if not hist_df.empty:
        st.subheader("Balance History Over Time")
        pivot = hist_df.pivot_table(
            index="recorded_date", columns="account_label", values="current", aggfunc="last"
        )
        st.line_chart(pivot)

with tab_transactions:
    st.subheader("Transactions")
    if filtered_tx.empty:
        st.info("No transactions match the current filters.")
    else:
        f1, f2 = st.columns([2, 1])
        search_text = f1.text_input("Search merchant or description", "")
        all_cats = sorted(filtered_tx["category"].unique().tolist())
        selected_cats = f2.multiselect("Filter categories", all_cats, default=all_cats)

        table_df = filtered_tx[filtered_tx["category"].isin(selected_cats)].copy()
        if search_text.strip():
            q = search_text.strip().lower()
            table_df = table_df[
                table_df["merchant"].fillna("").str.lower().str.contains(q)
                | table_df["description"].fillna("").str.lower().str.contains(q)
            ]

        display_cols = [
            "date",
            "bank",
            "account_name",
            "merchant",
            "location",
            "category",
            "subcategory",
            "amount",
            "pending",
        ]
        st.dataframe(
            table_df[display_cols].assign(date=table_df["date"].dt.strftime("%Y-%m-%d")),
            use_container_width=True,
            hide_index=True,
        )

        csv_bytes = table_df[display_cols].to_csv(index=False).encode("utf-8")
        st.download_button(
            "Download Filtered CSV",
            data=csv_bytes,
            file_name="transactions.csv",
            mime="text/csv",
        )

        st.divider()
        st.subheader("Override a Transaction Category")
        st.caption(
            "Custom categories are stored in SQLite and preserved across future Plaid syncs."
        )
        if not table_df.empty:
            tx_options = {
                f"{row['date'].strftime('%Y-%m-%d')} | {row['merchant']} | ${row['amount']:.2f} ({row['category']})": row["transaction_id"]
                for _, row in table_df.head(100).iterrows()
            }
            chosen_label = st.selectbox("Select transaction", list(tx_options.keys()))
            new_cat = st.text_input(
                "New category (e.g., FOOD_AND_DRINK, TRAVEL, GROCERIES — leave blank to reset to Plaid default)"
            )
            if st.button("Save Category Override"):
                db.set_custom_category(tx_options[chosen_label], new_cat)
                clear_caches()
                st.success("Category updated! Refreshing...")
                st.rerun()
