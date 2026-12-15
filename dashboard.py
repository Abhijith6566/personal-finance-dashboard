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


RETIREMENT_SUBTYPES = {
    "401k", "401a", "403b", "457b", "ira", "roth", "roth 401k",
    "sep ira", "simple ira", "pension", "retirement",
}


def classify_investment_bucket(name: str, subtype: str) -> str:
    """Separate investment accounts into Active, 401(k) & Retirement, Future RSUs, or HSA."""
    n = (name or "").strip().lower()
    st_val = (subtype or "").strip().lower()

    if any(k in n for k in ("rsu", "stock plan", "unvested", "equity award")):
        return "Future RSUs"
    if st_val in RETIREMENT_SUBTYPES or any(k in n for k in ("401(k)", "401k", "roth", "ira")):
        return "401(k) & Retirement"
    if st_val == "hsa" or "health savings" in n or re.search(r"\bhsa\b", n):
        return "HSA"
    return "Active Investments"


def is_month_end_payroll(row: pd.Series, window_days: int = 5) -> bool:
    """Return True for salary/payroll direct deposits landing in the last N days of a month."""
    if float(row.get("amount", 0.0)) >= 0:
        return False
    if str(row.get("account_type", "")).lower() != "depository":
        return False

    tx_dt = row["date"]
    days_left = (tx_dt + pd.offsets.MonthEnd(0) - tx_dt).days
    if days_left >= window_days:
        return False

    subcat = str(row.get("subcategory") or "").upper()
    desc = str(row.get("description") or "").upper()
    if "INTEREST" in subcat or "INTEREST PAID" in desc:
        return False

    if subcat in ("INCOME_SALARY", "INCOME_WAGES"):
        return True
    if any(k in desc for k in ("PAYROLL", "SALARY", "DIRECT DEP", "AMAZON.COM SVCS")):
        return True
    return False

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
                COALESCE(NULLIF(i.owner, ''), 'Abhijith') AS owner,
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
                COALESCE(a.is_excluded, 0) AS is_excluded,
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
                COALESCE(NULLIF(i.owner, ''), 'Abhijith') AS owner,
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
            WHERE COALESCE(a.is_excluded, 0) = 0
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
        # Auto-classify Zelle / transfers from Abhijith into Jahnavi's accounts as TRANSFER_IN
        # (unless the user explicitly set a custom_category override).
        is_zelle_to_jahnavi = (
            df["custom_category"].isna()
            & (df["amount"] < 0)
            & (df["owner"].str.lower() == "jahnavi")
            & df["description"].fillna("").str.upper().str.contains("ABHIJITH", regex=False)
        )
        df.loc[is_zelle_to_jahnavi, "category"] = "TRANSFER_IN"
    return df


@st.cache_data(ttl=15)
def load_balance_history_df() -> pd.DataFrame:
    with db.get_connection() as conn:
        df = pd.read_sql_query(
            """
            SELECT
                bh.recorded_date,
                a.account_id,
                COALESCE(NULLIF(i.owner, ''), 'Abhijith') AS owner,
                i.label || ' - ' || a.name AS account_label,
                a.type AS account_type,
                a.subtype AS account_subtype,
                bh.current
            FROM balance_history bh
            JOIN accounts a ON a.account_id = bh.account_id
            JOIN items i ON i.item_id = a.item_id
            WHERE COALESCE(a.is_excluded, 0) = 0
            ORDER BY bh.recorded_date ASC
            """,
            conn,
        )
    if not df.empty:
        df["recorded_date"] = pd.to_datetime(df["recorded_date"])
    return df


@st.cache_data(ttl=15)
def load_savings_goals_df() -> pd.DataFrame:
    with db.get_connection() as conn:
        return pd.read_sql_query(
            "SELECT account_id, goal_name, target_amount FROM savings_goals",
            conn,
        )


@st.cache_data(ttl=15)
def load_holdings_df() -> pd.DataFrame:
    with db.get_connection() as conn:
        return pd.read_sql_query(
            """
            SELECT
                h.account_id,
                COALESCE(NULLIF(i.owner, ''), 'Abhijith') AS owner,
                i.label AS institution,
                a.name AS account_name,
                COALESCE(NULLIF(h.ticker, ''), h.security_name) AS ticker,
                h.security_name,
                h.security_type,
                h.quantity,
                h.institution_price,
                h.institution_value,
                h.cost_basis,
                h.currency
            FROM investment_holdings h
            JOIN accounts a ON a.account_id = h.account_id
            JOIN items i ON i.item_id = h.item_id
            WHERE COALESCE(a.is_excluded, 0) = 0
            ORDER BY h.institution_value DESC
            """,
            conn,
        )


def clear_caches() -> None:
    load_accounts_df.clear()
    load_transactions_df.clear()
    load_balance_history_df.clear()
    load_savings_goals_df.clear()
    load_holdings_df.clear()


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

all_accounts_df = load_accounts_df()
accounts_df = all_accounts_df[all_accounts_df["is_excluded"] == 0].copy() if not all_accounts_df.empty else all_accounts_df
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

owners = sorted(accounts_df["owner"].dropna().unique().tolist())
selected_owners = st.sidebar.multiselect("Owners (Household)", owners, default=owners)

banks = sorted(
    accounts_df.loc[accounts_df["owner"].isin(selected_owners), "bank"]
    .dropna()
    .unique()
    .tolist()
)
selected_banks = st.sidebar.multiselect("Banks", banks, default=banks)

acct_types = sorted(accounts_df["type"].dropna().unique().tolist())
selected_types = st.sidebar.multiselect("Account Types", acct_types, default=acct_types)

exclude_transfers = st.sidebar.checkbox(
    "Exclude internal transfers & CC payments", value=True
)
shift_month_end_payroll = st.sidebar.checkbox(
    "Carry month-end payroll to next month",
    value=True,
    help="Counts salary direct deposits posted in the last 5 days of a month (e.g., Nov 28–30) toward the next month's inflow (Dec).",
)

# Compute effective budget date/month without altering raw bank dates in SQLite
if not tx_df.empty:
    tx_df = tx_df.copy()
    if shift_month_end_payroll:
        is_carryover = tx_df.apply(is_month_end_payroll, axis=1)
        tx_df["effective_date"] = tx_df["date"].where(
            ~is_carryover,
            (tx_df["date"] + pd.offsets.MonthBegin(1)),
        )
    else:
        tx_df["effective_date"] = tx_df["date"]
    tx_df["month"] = tx_df["effective_date"].dt.to_period("M").astype(str)

# Apply filters
filtered_accounts = accounts_df[
    accounts_df["owner"].isin(selected_owners)
    & accounts_df["bank"].isin(selected_banks)
    & accounts_df["type"].isin(selected_types)
]

filtered_tx = tx_df.copy()
if not filtered_tx.empty:
    filtered_tx = filtered_tx[
        (filtered_tx["effective_date"].dt.date >= start_date)
        & (filtered_tx["effective_date"].dt.date <= end_date)
        & (filtered_tx["owner"].isin(selected_owners))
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

checking_balance = float(
    filtered_accounts.loc[
        filtered_accounts["subtype"].str.lower() == "checking", "current"
    ]
    .fillna(0)
    .sum()
)
savings_balance = float(
    filtered_accounts.loc[
        filtered_accounts["subtype"].str.lower() == "savings", "current"
    ]
    .fillna(0)
    .sum()
)
investment_accounts_all = filtered_accounts[
    filtered_accounts["type"].str.lower() == "investment"
].copy()
if not investment_accounts_all.empty:
    investment_accounts_all["inv_bucket"] = [
        classify_investment_bucket(n, s)
        for n, s in zip(
            investment_accounts_all["name"].fillna(""),
            investment_accounts_all["subtype"].fillna(""),
        )
    ]
    investment_balance = float(
        investment_accounts_all.loc[
            investment_accounts_all["inv_bucket"] != "Future RSUs", "current"
        ]
        .fillna(0)
        .sum()
    )
else:
    investment_balance = 0.0
credit_balance = float(
    filtered_accounts.loc[
        filtered_accounts["type"].str.lower() == "credit", "current"
    ]
    .fillna(0)
    .sum()
)

c1, c2, c3, c4, c5, c6 = st.columns(6)
c1.metric("Cash Inflow", f"${total_inflow:,.2f}")
c2.metric("Total Spending", f"${total_spend:,.2f}")
c3.metric("Checking", f"${checking_balance:,.2f}")
c4.metric("Savings", f"${savings_balance:,.2f}")
c5.metric("Investments (Excl. RSUs)", f"${investment_balance:,.2f}")
c6.metric("Credit Cards", f"${credit_balance:,.2f}")

# --- Main Tabs ---
tab_overview, tab_savings, tab_investments, tab_locations, tab_accounts, tab_transactions = st.tabs(
    [
        "Overview & Categories",
        "Savings",
        "Investments",
        "Locations & Map",
        "Accounts & Balances",
        "Transactions & Overrides",
    ]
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

with tab_savings:
    st.subheader("Savings Buckets & Goals")
    savings_accts = accounts_df[
        accounts_df["owner"].isin(selected_owners)
        & (accounts_df["subtype"].fillna("").str.lower() == "savings")
    ].copy()
    goals_df = load_savings_goals_df()

    if savings_accts.empty:
        st.info(
            "No savings accounts linked yet. Link a bank with savings accounts via "
            "`python plaid_connect.py` (option 1) and sync."
        )
    else:
        savings_accts = savings_accts.merge(goals_df, on="account_id", how="left")
        total_sav = float(savings_accts["current"].fillna(0).sum())

        # Per-account cards & goal progress bars
        cols = st.columns(min(len(savings_accts), 3))
        for idx, (_, row) in enumerate(savings_accts.iterrows()):
            col = cols[idx % len(cols)]
            bal = float(row["current"] or 0.0)
            pct_share = (bal / total_sav * 100) if total_sav > 0 else 0.0
            goal_label = row["goal_name"] if pd.notna(row["goal_name"]) and str(row["goal_name"]).strip() else row["name"]
            target = float(row["target_amount"]) if pd.notna(row["target_amount"]) else 0.0

            with col:
                st.metric(
                    label=f"{goal_label} ({row['bank']})",
                    value=f"${bal:,.2f}",
                    delta=f"{pct_share:.1f}% of savings",
                    delta_color="off",
                )
                if target > 0:
                    progress = min(max(bal / target, 0.0), 1.0)
                    st.progress(progress, text=f"Goal: ${bal:,.0f} / ${target:,.0f} ({progress*100:.0f}%)")
                else:
                    st.caption("No target set yet")

        # Savings contributions, interest earned, and savings rate
        sav_tx = tx_df[
            (tx_df["owner"].isin(selected_owners))
            & (tx_df["account_subtype"].fillna("").str.lower() == "savings")
            & (tx_df["date"].dt.date >= start_date)
            & (tx_df["date"].dt.date <= end_date)
        ].copy() if not tx_df.empty else pd.DataFrame()

        if not sav_tx.empty:
            # In Plaid, negative amount on a savings account = deposit/transfer IN; positive = withdrawal OUT
            sav_tx["net_saved"] = -sav_tx["amount"]
            net_saved_total = float(sav_tx["net_saved"].sum())
            interest_df = sav_tx[
                sav_tx["subcategory"].fillna("").str.contains("INTEREST", case=False)
                | sav_tx["description"].fillna("").str.contains("INTEREST", case=False)
            ]
            interest_total = float((-interest_df["amount"]).sum()) if not interest_df.empty else 0.0
            savings_rate = (net_saved_total / total_inflow * 100) if total_inflow > 0 else 0.0

            s1, s2, s3 = st.columns(3)
            s1.metric("Net Savings Contributions", f"${net_saved_total:,.2f}")
            s2.metric("Interest Earned", f"${interest_total:,.2f}")
            s3.metric("Savings Rate", f"{savings_rate:.1f}%")

            st.subheader("Monthly Net Contributions by Savings Account")
            monthly_sav = (
                sav_tx.pivot_table(
                    index="month", columns="account_name", values="net_saved", aggfunc="sum"
                )
                .fillna(0)
                .sort_index()
            )
            st.bar_chart(monthly_sav)

        # Growth over time from balance_history
        hist_df = load_balance_history_df()
        sav_hist = (
            hist_df[hist_df["account_subtype"].fillna("").str.lower() == "savings"]
            if not hist_df.empty
            else pd.DataFrame()
        )
        if not sav_hist.empty:
            st.subheader("Savings Balance History")
            sav_pivot = sav_hist.pivot_table(
                index="recorded_date", columns="account_label", values="current", aggfunc="last"
            )
            st.area_chart(sav_pivot)

        # Edit goal targets
        with st.expander("Set or Edit Savings Goals"):
            acct_map = {
                f"{r['bank']} - {r['name']} (${float(r['current'] or 0):,.2f})": r["account_id"]
                for _, r in savings_accts.iterrows()
            }
            chosen_acct = st.selectbox("Savings Account", list(acct_map.keys()))
            chosen_id = acct_map[chosen_acct]
            existing_row = savings_accts[savings_accts["account_id"] == chosen_id].iloc[0]
            default_name = (
                str(existing_row["goal_name"])
                if pd.notna(existing_row["goal_name"])
                else str(existing_row["name"])
            )
            default_target = (
                float(existing_row["target_amount"])
                if pd.notna(existing_row["target_amount"])
                else 0.0
            )
            g_name = st.text_input("Goal Name (e.g., Emergency Fund, Down Payment)", value=default_name)
            g_target = st.number_input("Target Amount ($)", min_value=0.0, step=500.0, value=default_target)
            if st.button("Save Goal"):
                db.set_savings_goal(chosen_id, g_name, g_target)
                clear_caches()
                st.success("Savings goal saved!")
                st.rerun()

with tab_investments:
    st.subheader("Investment Accounts & Holdings")
    inv_accts = accounts_df[
        accounts_df["owner"].isin(selected_owners)
        & (accounts_df["type"].fillna("").str.lower() == "investment")
    ].copy()
    holdings_df = load_holdings_df()
    if not holdings_df.empty:
        holdings_df = holdings_df[holdings_df["owner"].isin(selected_owners)].copy()

    if inv_accts.empty:
        st.info(
            "No investment accounts linked yet.\n\n"
            "Run `python plaid_connect.py`, choose **2** (*Link a NEW investment / brokerage account*), "
            "connect your brokerage (e.g., Fidelity, Vanguard, Schwab, Robinhood), and sync."
        )
    else:
        inv_accts["bucket"] = [
            classify_investment_bucket(n, s)
            for n, s in zip(
                inv_accts["name"].fillna(""),
                inv_accts["subtype"].fillna(""),
            )
        ]

        bucket_order = ["Active Investments", "401(k) & Retirement", "Future RSUs", "HSA"]
        bucket_totals = {
            b: float(inv_accts.loc[inv_accts["bucket"] == b, "current"].fillna(0).sum())
            for b in bucket_order
        }
        vested_total = (
            bucket_totals["Active Investments"]
            + bucket_totals["401(k) & Retirement"]
            + bucket_totals["HSA"]
        )
        grand_total = vested_total + bucket_totals["Future RSUs"]

        # Summary KPI row separating Active, 401(k), Future RSUs, and HSA
        k1, k2, k3, k4, k5 = st.columns(5)
        k1.metric("Active Investments", f"${bucket_totals['Active Investments']:,.2f}")
        k2.metric("401(k) & Retirement", f"${bucket_totals['401(k) & Retirement']:,.2f}")
        k3.metric("Future RSUs", f"${bucket_totals['Future RSUs']:,.2f}")
        k4.metric("HSA", f"${bucket_totals['HSA']:,.2f}")
        k5.metric(
            "Total (Excl. RSUs)",
            f"${vested_total:,.2f}",
            delta=f"${grand_total:,.2f} incl. RSUs",
            delta_color="off",
        )

        # Map account_id -> bucket so holdings and balance history can be filtered cleanly
        acct_bucket_map = dict(zip(inv_accts["account_id"], inv_accts["bucket"]))
        if not holdings_df.empty:
            holdings_df = holdings_df.copy()
            holdings_df["bucket"] = holdings_df["account_id"].map(acct_bucket_map).fillna("Active Investments")
            holdings_df["gain_loss"] = holdings_df["institution_value"].fillna(0) - holdings_df["cost_basis"].fillna(0)
            holdings_df["gain_loss_pct"] = holdings_df.apply(
                lambda r: (r["gain_loss"] / r["cost_basis"] * 100)
                if pd.notna(r["cost_basis"]) and r["cost_basis"] > 0
                else None,
                axis=1,
            )

        hist_df = load_balance_history_df()
        inv_hist = (
            hist_df[hist_df["account_type"].fillna("").str.lower() == "investment"].copy()
            if not hist_df.empty
            else pd.DataFrame()
        )
        if not inv_hist.empty:
            inv_hist["bucket"] = inv_hist["account_id"].map(acct_bucket_map).fillna("Active Investments")

        # Bucket selector / sub-tabs
        present_buckets = [b for b in bucket_order if not inv_accts[inv_accts["bucket"] == b].empty]
        sub_tabs = st.tabs(present_buckets + ["All Combined"])

        def _render_investment_slice(slice_accts: pd.DataFrame, slice_holdings: pd.DataFrame, slice_hist: pd.DataFrame, bucket_label: str) -> None:
            slice_total = float(slice_accts["current"].fillna(0).sum())
            cols = st.columns(min(len(slice_accts), 4))
            for idx, (_, row) in enumerate(slice_accts.iterrows()):
                bal = float(row["current"] or 0.0)
                pct = (bal / slice_total * 100) if slice_total > 0 else 0.0
                cols[idx % len(cols)].metric(
                    label=f"{row['name']} ({row['bank']})",
                    value=f"${bal:,.2f}",
                    delta=f"{pct:.1f}% of section",
                    delta_color="off",
                )

            if bucket_label == "Future RSUs" and slice_holdings.empty:
                st.caption(
                    "Future / unvested RSU grants are tracked by total grant value above and kept "
                    "separate from your vested Active Investments and 401(k)."
                )
            elif not slice_holdings.empty:
                h_left, h_right = st.columns(2)
                with h_left:
                    st.markdown("**Allocation by Ticker**")
                    by_ticker = (
                        slice_holdings.groupby("ticker", as_index=False)["institution_value"]
                        .sum()
                        .sort_values("institution_value", ascending=False)
                    )
                    st.bar_chart(by_ticker.set_index("ticker")["institution_value"].head(15))
                with h_right:
                    st.markdown("**Allocation by Asset Type**")
                    by_type = (
                        slice_holdings.groupby("security_type", as_index=False)["institution_value"]
                        .sum()
                        .sort_values("institution_value", ascending=False)
                    )
                    st.bar_chart(by_type.set_index("security_type")["institution_value"])

                st.markdown("**Holdings Detail**")
                st.dataframe(
                    slice_holdings[
                        [
                            "institution",
                            "account_name",
                            "ticker",
                            "security_name",
                            "security_type",
                            "quantity",
                            "institution_price",
                            "institution_value",
                            "cost_basis",
                            "gain_loss",
                            "gain_loss_pct",
                        ]
                    ].rename(
                        columns={
                            "institution": "Brokerage",
                            "account_name": "Account",
                            "ticker": "Ticker",
                            "security_name": "Name",
                            "security_type": "Type",
                            "quantity": "Qty",
                            "institution_price": "Price ($)",
                            "institution_value": "Value ($)",
                            "cost_basis": "Cost Basis ($)",
                            "gain_loss": "Gain/Loss ($)",
                            "gain_loss_pct": "Gain/Loss (%)",
                        }
                    ),
                    use_container_width=True,
                    hide_index=True,
                )

            if not slice_hist.empty:
                st.markdown("**Value Over Time**")
                inv_pivot = slice_hist.pivot_table(
                    index="recorded_date", columns="account_label", values="current", aggfunc="last"
                )
                st.line_chart(inv_pivot)

        for tab_obj, b_name in zip(sub_tabs[:-1], present_buckets):
            with tab_obj:
                _render_investment_slice(
                    inv_accts[inv_accts["bucket"] == b_name],
                    holdings_df[holdings_df["bucket"] == b_name] if not holdings_df.empty else pd.DataFrame(),
                    inv_hist[inv_hist["bucket"] == b_name] if not inv_hist.empty else pd.DataFrame(),
                    b_name,
                )

        with sub_tabs[-1]:
            _render_investment_slice(inv_accts, holdings_df, inv_hist, "All Combined")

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
        ["owner", "bank", "name", "mask", "type", "subtype", "available", "current", "credit_limit", "updated_at"]
    ]
    st.dataframe(display_accts, use_container_width=True, hide_index=True)

    with st.expander("Manage Excluded / Duplicate Accounts (Authorized Users or Joint Accounts)"):
        st.caption(
            "Excluded accounts are ignored in all KPIs, charts, and transaction tables, "
            "and stay excluded across future Plaid syncs."
        )
        if not all_accounts_df.empty:
            acct_choices = {
                f"[{'EXCLUDED' if r['is_excluded'] else 'ACTIVE'}] {r['owner']} | {r['bank']} - {r['name']} (...{r['mask'] or 'n/a'}) | ${float(r['current'] or 0):,.2f}": (
                    r["account_id"],
                    bool(r["is_excluded"]),
                )
                for _, r in all_accounts_df.iterrows()
            }
            chosen_lbl = st.selectbox("Select account", list(acct_choices.keys()))
            chosen_acct_id, currently_excluded = acct_choices[chosen_lbl]
            action_label = "Re-include Account" if currently_excluded else "Exclude Duplicate Account"
            if st.button(action_label):
                db.set_account_excluded(chosen_acct_id, not currently_excluded)
                clear_caches()
                st.success("Account visibility updated!")
                st.rerun()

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
            "owner",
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
