"""
Personal Finance Dashboard (Streamlit + SQLite + Plaid)

Run locally:
    streamlit run dashboard.py
"""

from __future__ import annotations

import calendar
from datetime import date, timedelta
import re

import altair as alt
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
    payroll_keywords = ("PAYROLL", "SALARY", "DIRECT DEP", *plaid_connect.get_payroll_keywords())
    if any(k in desc for k in payroll_keywords):
        return True
    return False


def resolve_budget_category(
    budget_override: str,
    custom_category: str,
    merchant: str,
    description: str,
    subcategory: str,
    plaid_category: str,
    valid_categories: list[str],
    plaid_rules: dict[str, str],
    merchant_rules: dict[str, str],
) -> tuple[str, str]:
    """Resolve a transaction to (budget_category, mapping_source)."""
    valid_set = set(valid_categories)
    valid_lower = {c.lower(): c for c in valid_categories}
    fallback = "Misc" if "Misc" in valid_set else (valid_categories[-1] if valid_categories else "Misc")

    override_clean = (budget_override or "").strip()
    if override_clean:
        if override_clean in valid_set:
            return override_clean, "Override"
        if override_clean.lower() in valid_lower:
            return valid_lower[override_clean.lower()], "Override"

    custom_clean = (custom_category or "").strip()
    if custom_clean and custom_clean.lower() in valid_lower:
        return valid_lower[custom_clean.lower()], "Override"

    desc_key = (description or "").strip().lower()
    merch_key = (merchant or "").strip().lower()
    sub_key = (subcategory or "").strip().upper()
    prim_key = (plaid_category or "").strip().upper()

    # 1. Exact description match in merchant rules (e.g., 'costco gas' beats generic 'costco')
    if desc_key and desc_key in merchant_rules:
        target = merchant_rules[desc_key]
        if target in valid_set:
            return target, "Merchant Rule"

    # 2. Multi-word merchant rule substring match on description (longest rule first, e.g. 'costco gas' matches 'COSTCO GAS #0110')
    if desc_key and merchant_rules:
        for rule_key in sorted(merchant_rules.keys(), key=len, reverse=True):
            if " " in rule_key and rule_key in desc_key:
                target = merchant_rules[rule_key]
                if target in valid_set:
                    return target, "Merchant Rule"

    # 3. Fuel / gas transactions (TRANSPORTATION_GAS) take priority over generic store rules
    #    so warehouse fuel stations (e.g., Costco Gas where merchant_name='Costco') stay in Gasoline.
    if sub_key == "TRANSPORTATION_GAS" and sub_key in plaid_rules:
        target = plaid_rules[sub_key]
        if target in valid_set:
            return target, "Category Rule"

    # 4. Exact merchant match in merchant rules (e.g., 'costco' -> 'Grocery')
    if merch_key and merch_key in merchant_rules:
        target = merchant_rules[merch_key]
        if target in valid_set:
            return target, "Merchant Rule"

    # 5. Plaid detailed subcategory rule
    if sub_key and sub_key in plaid_rules:
        target = plaid_rules[sub_key]
        if target in valid_set:
            return target, "Category Rule"

    # 6. Plaid primary category rule
    if prim_key and prim_key in plaid_rules:
        target = plaid_rules[prim_key]
        if target in valid_set:
            return target, "Category Rule"

    return fallback, "Auto (Misc)"


def budget_status_label(actual: float, min_amt: float, max_amt: float) -> str:
    if max_amt <= 0 and min_amt <= 0:
        return "Uncapped"
    if max_amt > 0 and actual > max_amt:
        return "Over Max"
    if actual < min_amt:
        return "Below Min"
    return "In Target Range"


def is_excluded_transfer(df: pd.DataFrame) -> pd.Series:
    """Return True for internal transfers/CC payments unless mapped to a spending budget via override/merchant rule."""
    is_transfer_cat = df["category"].isin(db.TRANSFER_PRIMARY_CATEGORIES)
    explicit_transfer_override = df["custom_category"].fillna("").isin(
        db.TRANSFER_PRIMARY_CATEGORIES
    )
    has_explicit_budget_mapping = (
        (df["amount"] > 0)
        & df["budget_source"].isin(["Override", "Merchant Rule"])
        & ~explicit_transfer_override
    )
    return is_transfer_cat & ~has_explicit_budget_mapping


def is_spending_tx(df: pd.DataFrame) -> pd.Series:
    """Return True for purchases (amount > 0) and credit card returns/refunds (amount < 0 on credit)."""
    return (df["amount"] > 0) | (
        (df["amount"] < 0) & (df["account_type"].str.lower() == "credit")
    )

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
                COALESCE(NULLIF(i.owner, ''), 'Primary') AS owner,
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
                COALESCE(NULLIF(i.owner, ''), 'Primary') AS owner,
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
                t.budget_category AS budget_category_override,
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
        # Auto-classify household P2P transfers from primary owner into partner's accounts as TRANSFER_IN
        # (unless the user explicitly set a custom_category override).
        primary_owner = plaid_connect.get_owner_name("primary").strip()
        partner_owner = plaid_connect.get_owner_name("partner").strip()
        if primary_owner and partner_owner and primary_owner.lower() != partner_owner.lower():
            is_household_transfer_in = (
                df["custom_category"].isna()
                & (df["amount"] < 0)
                & (df["owner"].str.lower() == partner_owner.lower())
                & df["description"].fillna("").str.upper().str.contains(primary_owner.upper(), regex=False)
            )
            df.loc[is_household_transfer_in, "category"] = "TRANSFER_IN"
    return df


@st.cache_data(ttl=15)
def load_balance_history_df() -> pd.DataFrame:
    with db.get_connection() as conn:
        df = pd.read_sql_query(
            """
            SELECT
                bh.recorded_date,
                a.account_id,
                COALESCE(NULLIF(i.owner, ''), 'Primary') AS owner,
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
                COALESCE(NULLIF(i.owner, ''), 'Primary') AS owner,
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


@st.cache_data(ttl=15)
def load_monthly_budgets_df() -> pd.DataFrame:
    rows = db.get_monthly_budgets()
    return pd.DataFrame(rows) if rows else pd.DataFrame(
        columns=["category", "min_amount", "max_amount", "sort_order", "updated_at"]
    )


@st.cache_data(ttl=15)
def load_budget_rules() -> tuple[dict[str, str], dict[str, str]]:
    return db.get_budget_category_rules(), db.get_merchant_budget_rules()


def clear_caches() -> None:
    load_accounts_df.clear()
    load_transactions_df.clear()
    load_balance_history_df.clear()
    load_savings_goals_df.clear()
    load_holdings_df.clear()
    load_monthly_budgets_df.clear()
    load_budget_rules.clear()


# --- Sidebar Controls ---
st.sidebar.title("Personal Finance")
active_env = plaid_connect.get_plaid_env()
st.sidebar.caption(f"Plaid environment: **{active_env}**")

if st.sidebar.button("Sync Now from Plaid", type="primary", width="stretch"):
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

if st.sidebar.button("Full Re-sync (Backfill Locations)", width="stretch"):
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
budgets_df = load_monthly_budgets_df()
plaid_budget_rules, merchant_budget_rules = load_budget_rules()
budget_categories = (
    budgets_df["category"].tolist()
    if not budgets_df.empty
    else ["Rent", "Grocery", "Eating Out", "Shopping", "Personal Health", "Misc"]
)

if not tx_df.empty:
    tx_df = tx_df.copy()
    resolved = [
        resolve_budget_category(
            b_ovr, c_cat, merch, desc, subcat, p_cat,
            budget_categories, plaid_budget_rules, merchant_budget_rules,
        )
        for b_ovr, c_cat, merch, desc, subcat, p_cat in zip(
            tx_df["budget_category_override"].fillna(""),
            tx_df["custom_category"].fillna(""),
            tx_df["merchant"].fillna(""),
            tx_df["description"].fillna(""),
            tx_df["subcategory"].fillna(""),
            tx_df["plaid_category"].fillna(""),
        )
    ]
    tx_df["budget_category"] = [r[0] for r in resolved]
    tx_df["budget_source"] = [r[1] for r in resolved]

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
        filtered_tx = filtered_tx[~is_excluded_transfer(filtered_tx)]

# --- Header & KPI Metrics ---
st.title("Personal Finance Dashboard")

# Plaid convention: amount > 0 is outflow (spending); amount < 0 on credit cards is a return/refund that reduces net spending.
spending_df = (
    filtered_tx[is_spending_tx(filtered_tx)] if not filtered_tx.empty else pd.DataFrame()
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
(
    tab_budget,
    tab_overview,
    tab_savings,
    tab_investments,
    tab_locations,
    tab_accounts,
    tab_transactions,
) = st.tabs(
    [
        "Monthly Budget",
        "Overview & Categories",
        "Savings",
        "Investments",
        "Locations & Map",
        "Accounts & Balances",
        "Transactions & Overrides",
    ]
)

with tab_budget:
    st.subheader("Monthly Budget Tracker")

    # Apply sidebar household/bank/type/transfer filters (but let this tab pick its own calendar month)
    budget_base_tx = tx_df.copy()
    if not budget_base_tx.empty:
        budget_base_tx = budget_base_tx[
            budget_base_tx["owner"].isin(selected_owners)
            & budget_base_tx["bank"].isin(selected_banks)
            & budget_base_tx["account_type"].isin(selected_types)
        ]
        if exclude_transfers:
            budget_base_tx = budget_base_tx[~is_excluded_transfer(budget_base_tx)]

    budget_spend_all_months = (
        budget_base_tx[is_spending_tx(budget_base_tx)].copy()
        if not budget_base_tx.empty
        else pd.DataFrame()
    )

    available_months = sorted(
        budget_spend_all_months["month"].dropna().unique().tolist(), reverse=True
    ) if not budget_spend_all_months.empty else []
    current_ym = today.strftime("%Y-%m")
    if current_ym not in available_months:
        available_months = [current_ym] + available_months

    m_col1, m_col2 = st.columns([1, 3])
    selected_budget_month = m_col1.selectbox(
        "Budget Month",
        available_months,
        index=0,
        key="budget_month_select",
    )

    sel_year, sel_month_num = map(int, selected_budget_month.split("-"))
    days_in_sel_month = calendar.monthrange(sel_year, sel_month_num)[1]
    if selected_budget_month == current_ym:
        elapsed_pct = today.day / days_in_sel_month * 100
        m_col2.info(
            f"**{selected_budget_month}** — Day **{today.day}** of **{days_in_sel_month}** "
            f"({elapsed_pct:.0f}% of month elapsed). Respects your sidebar Owner, Bank, and Transfer filters."
        )
    else:
        m_col2.info(
            f"Viewing completed month **{selected_budget_month}** "
            f"(respects your sidebar Owner, Bank, and Transfer filters)."
        )

    month_spend_df = (
        budget_spend_all_months[budget_spend_all_months["month"] == selected_budget_month].copy()
        if not budget_spend_all_months.empty
        else pd.DataFrame()
    )

    # Aggregate actual spending per configured budget category
    if not month_spend_df.empty:
        agg_by_cat = (
            month_spend_df.groupby("budget_category", as_index=False)
            .agg(actual=("amount", "sum"), tx_count=("amount", "count"))
        )
    else:
        agg_by_cat = pd.DataFrame(columns=["budget_category", "actual", "tx_count"])

    tracker_df = budgets_df[["category", "min_amount", "max_amount", "sort_order"]].copy()
    tracker_df = tracker_df.merge(
        agg_by_cat, left_on="category", right_on="budget_category", how="left"
    )
    tracker_df["actual"] = tracker_df["actual"].fillna(0.0).round(2)
    tracker_df["tx_count"] = tracker_df["tx_count"].fillna(0).astype(int)
    tracker_df["status"] = [
        budget_status_label(a, mn, mx)
        for a, mn, mx in zip(
            tracker_df["actual"], tracker_df["min_amount"], tracker_df["max_amount"]
        )
    ]
    tracker_df["remaining_to_max"] = tracker_df.apply(
        lambda r: round(r["max_amount"] - r["actual"], 2) if r["max_amount"] > 0 else None,
        axis=1,
    )
    tracker_df["pct_of_max"] = tracker_df.apply(
        lambda r: round(r["actual"] / r["max_amount"] * 100, 1) if r["max_amount"] > 0 else None,
        axis=1,
    )

    # Top Monthly Budget KPIs
    total_month_spent = float(tracker_df["actual"].sum())
    capped_rows = tracker_df[tracker_df["max_amount"] > 0]
    total_min_target = float(tracker_df["min_amount"].sum())
    total_max_target = float(capped_rows["max_amount"].sum())
    capped_spent = float(capped_rows["actual"].sum())
    misc_spent = float(
        tracker_df.loc[tracker_df["max_amount"] <= 0, "actual"].sum()
    )
    over_max_count = int((tracker_df["status"] == "Over Max").sum())
    remaining_budgeted = total_max_target - capped_spent

    bk1, bk2, bk3, bk4, bk5 = st.columns(5)
    bk1.metric("Month Spend (All)", f"${total_month_spent:,.2f}")
    bk2.metric(
        "Target Range (Min–Max)",
        f"${total_min_target:,.0f}–${total_max_target:,.0f}",
    )
    bk3.metric(
        "Budgeted Spend vs Max",
        f"${capped_spent:,.2f}",
        delta=f"${remaining_budgeted:,.2f} left" if remaining_budgeted >= 0 else f"${abs(remaining_budgeted):,.2f} over",
        delta_color="normal" if remaining_budgeted >= 0 else "inverse",
    )
    bk4.metric("Uncapped / Misc Spend", f"${misc_spent:,.2f}")
    bk5.metric(
        "Categories Over Max",
        f"{over_max_count} / {len(capped_rows)}",
    )

    # Per-Category Cards with Progress Bars & Status Badges
    st.markdown("### Category Progress")
    status_badge_map = {
        "Over Max": "🔴 Over Max",
        "In Target Range": "🟢 In Range",
        "Below Min": "🔵 Below Min",
        "Uncapped": "⚪ Uncapped",
    }
    card_cols = st.columns(3)
    for idx, (_, row) in enumerate(tracker_df.iterrows()):
        col = card_cols[idx % 3]
        cat_name = row["category"]
        actual = float(row["actual"])
        min_a = float(row["min_amount"])
        max_a = float(row["max_amount"])
        tx_cnt = int(row["tx_count"])
        status = row["status"]
        badge = status_badge_map.get(status, status)

        with col:
            with st.container(border=True):
                if max_a > 0:
                    diff = max_a - actual
                    delta_txt = (
                        f"${diff:,.2f} left to max"
                        if diff >= 0
                        else f"${abs(diff):,.2f} over max"
                    )
                    st.metric(
                        label=f"{cat_name}  •  {badge}",
                        value=f"${actual:,.2f}",
                        delta=delta_txt,
                        delta_color="normal" if diff >= 0 else "inverse",
                    )
                    prog = min(max(actual / max_a, 0.0), 1.0)
                    st.progress(
                        prog,
                        text=f"Target: ${min_a:,.0f} – ${max_a:,.0f} ({actual / max_a * 100:.0f}% of max) • {tx_cnt} txns",
                    )
                else:
                    st.metric(
                        label=f"{cat_name}  •  {badge}",
                        value=f"${actual:,.2f}",
                        delta=f"{tx_cnt} txns (no max set)",
                        delta_color="off",
                    )
                    st.caption("Set a Min/Max below if you'd like to cap this category.")

    # Visual Chart: Actual Spend vs Min-Max Target Range + Monthly Trend
    st.markdown("### Spend vs. Min–Max Target Band")
    ch_left, ch_right = st.columns([3, 2])

    with ch_left:
        chart_data = tracker_df.copy()
        cat_order = chart_data["category"].tolist()
        status_colors = alt.Scale(
            domain=["Below Min", "In Target Range", "Over Max", "Uncapped"],
            range=["#3B82F6", "#10B981", "#EF4444", "#6B7280"],
        )

        band_df = chart_data[chart_data["max_amount"] > 0]
        layers = []

        if not band_df.empty:
            target_band = (
                alt.Chart(band_df)
                .mark_bar(opacity=0.22, color="#94A3B8", height=28, cornerRadius=3)
                .encode(
                    y=alt.Y("category:N", sort=cat_order, title=None),
                    x=alt.X("min_amount:Q", title="Monthly Spend ($)"),
                    x2="max_amount:Q",
                    tooltip=[
                        alt.Tooltip("category:N", title="Category"),
                        alt.Tooltip("min_amount:Q", title="Min ($)", format="$,.2f"),
                        alt.Tooltip("max_amount:Q", title="Max ($)", format="$,.2f"),
                    ],
                )
            )
            min_ticks = (
                alt.Chart(band_df)
                .mark_tick(color="#475569", thickness=2, size=30)
                .encode(
                    y=alt.Y("category:N", sort=cat_order),
                    x="min_amount:Q",
                )
            )
            max_ticks = (
                alt.Chart(band_df)
                .mark_tick(color="#DC2626", thickness=2.5, size=30)
                .encode(
                    y=alt.Y("category:N", sort=cat_order),
                    x="max_amount:Q",
                )
            )
            layers.extend([target_band, min_ticks, max_ticks])

        actual_bars = (
            alt.Chart(chart_data)
            .mark_bar(height=16, cornerRadiusEnd=4)
            .encode(
                y=alt.Y("category:N", sort=cat_order, title=None),
                x=alt.X("actual:Q", title="Monthly Spend ($)"),
                color=alt.Color("status:N", scale=status_colors, title="Status"),
                tooltip=[
                    alt.Tooltip("category:N", title="Category"),
                    alt.Tooltip("actual:Q", title="Actual ($)", format="$,.2f"),
                    alt.Tooltip("min_amount:Q", title="Min ($)", format="$,.2f"),
                    alt.Tooltip("max_amount:Q", title="Max ($)", format="$,.2f"),
                    alt.Tooltip("status:N", title="Status"),
                    alt.Tooltip("tx_count:Q", title="Transactions"),
                ],
            )
        )
        labels = (
            alt.Chart(chart_data)
            .mark_text(align="left", dx=6, fontSize=12, fontWeight="bold")
            .encode(
                y=alt.Y("category:N", sort=cat_order),
                x="actual:Q",
                text=alt.Text("actual:Q", format="$,.0f"),
            )
        )
        layers.extend([actual_bars, labels])

        bullet_chart = (
            alt.layer(*layers)
            .properties(height=max(260, len(chart_data) * 48))
            .configure_view(stroke=None)
        )
        st.altair_chart(bullet_chart, width="stretch")
        st.caption(
            "Shaded gray band = Min–Max target range; dark slate tick = Min; red tick = Max."
        )

    with ch_right:
        st.markdown("**Monthly Spending Trend by Budget Category**")
        if not budget_spend_all_months.empty:
            trend_pivot = (
                budget_spend_all_months.pivot_table(
                    index="month",
                    columns="budget_category",
                    values="amount",
                    aggfunc="sum",
                )
                .fillna(0)
                .sort_index()
            )
            ordered_cols = [c for c in budget_categories if c in trend_pivot.columns] + [
                c for c in trend_pivot.columns if c not in budget_categories
            ]
            st.bar_chart(trend_pivot[ordered_cols])
        else:
            st.info("No spending history available.")

    # Summary Table
    st.dataframe(
        tracker_df[
            [
                "category",
                "actual",
                "min_amount",
                "max_amount",
                "remaining_to_max",
                "pct_of_max",
                "status",
                "tx_count",
            ]
        ].rename(
            columns={
                "category": "Budget Category",
                "actual": "Actual ($)",
                "min_amount": "Min ($)",
                "max_amount": "Max ($)",
                "remaining_to_max": "Left to Max ($)",
                "pct_of_max": "% of Max",
                "status": "Status",
                "tx_count": "Txns",
            }
        ),
        width="stretch",
        hide_index=True,
    )

    # Inline Transaction Review & Quick Overrides for Selected Month
    st.divider()
    st.markdown(f"### Review & Override Transactions ({selected_budget_month})")
    st.caption(
        "Change any transaction's **Budget Category** directly in the table below and click **Save Transaction Overrides**. "
        "Pick **Auto (Reset)** to clear a manual override, or **Exclude (Transfer)** to exclude it from spending."
    )

    if month_spend_df.empty:
        st.info(f"No spending transactions recorded for {selected_budget_month}.")
    else:
        bf1, bf2 = st.columns([1, 2])
        cat_filter_opts = ["All"] + budget_categories
        sel_bcat_filter = bf1.selectbox(
            "Filter by Budget Category",
            cat_filter_opts,
            index=0,
            key="budget_tx_cat_filter",
        )
        budget_tx_search = bf2.text_input(
            "Search merchant or description",
            "",
            key="budget_tx_search",
        )

        edit_src = month_spend_df.copy()
        if sel_bcat_filter != "All":
            edit_src = edit_src[edit_src["budget_category"] == sel_bcat_filter]
        if budget_tx_search.strip():
            q = budget_tx_search.strip().lower()
            edit_src = edit_src[
                edit_src["merchant"].fillna("").str.lower().str.contains(q)
                | edit_src["description"].fillna("").str.lower().str.contains(q)
            ]

        if edit_src.empty:
            st.info("No transactions match that filter.")
        else:
            editor_df = pd.DataFrame(
                {
                    "transaction_id": edit_src["transaction_id"].values,
                    "Date": edit_src["date"].dt.strftime("%Y-%m-%d").values,
                    "Owner": edit_src["owner"].values,
                    "Bank": edit_src["bank"].values,
                    "Merchant": edit_src["merchant"].fillna("").values,
                    "Amount ($)": edit_src["amount"].round(2).values,
                    "Plaid Subcategory": edit_src["subcategory"].fillna(edit_src["plaid_category"]).values,
                    "Budget Category": edit_src["budget_category"].values,
                    "Source": edit_src["budget_source"].values,
                }
            )
            orig_map = dict(zip(editor_df["transaction_id"], editor_df["Budget Category"]))
            override_choices = budget_categories + ["Auto (Reset)", "Exclude (Transfer)"]

            edited_tx = st.data_editor(
                editor_df,
                width="stretch",
                hide_index=True,
                key=f"budget_tx_editor_{selected_budget_month}_{sel_bcat_filter}",
                column_config={
                    "transaction_id": None,
                    "Date": st.column_config.TextColumn(disabled=True),
                    "Owner": st.column_config.TextColumn(disabled=True),
                    "Bank": st.column_config.TextColumn(disabled=True),
                    "Merchant": st.column_config.TextColumn(disabled=True),
                    "Amount ($)": st.column_config.NumberColumn(format="$%.2f", disabled=True),
                    "Plaid Subcategory": st.column_config.TextColumn(disabled=True),
                    "Budget Category": st.column_config.SelectboxColumn(
                        options=override_choices,
                        required=True,
                    ),
                    "Source": st.column_config.TextColumn(disabled=True),
                },
            )

            if st.button("Save Transaction Overrides", type="primary", key="save_budget_tx_overrides"):
                budget_updates: dict[str, str | None] = {}
                excluded_ids: list[str] = []
                for _, r in edited_tx.iterrows():
                    tx_id = r["transaction_id"]
                    new_val = r["Budget Category"]
                    if new_val != orig_map.get(tx_id):
                        if new_val == "Auto (Reset)":
                            budget_updates[tx_id] = None
                        elif new_val == "Exclude (Transfer)":
                            excluded_ids.append(tx_id)
                            budget_updates[tx_id] = None
                        else:
                            budget_updates[tx_id] = new_val

                if not budget_updates and not excluded_ids:
                    st.info("No changes detected.")
                else:
                    if budget_updates:
                        db.set_transactions_budget_categories_bulk(budget_updates)
                    for tx_id in excluded_ids:
                        db.set_custom_category(tx_id, "TRANSFER_OUT")
                    clear_caches()
                    st.success(
                        f"Saved {len(budget_updates)} transaction override(s)!"
                    )
                    st.rerun()

        # Quick Merchant Auto-Rule creator (e.g., always map Costco or Fred Meyer -> Grocery)
        with st.expander("Always Map a Merchant to a Budget Category (Past & Future)"):
            st.caption(
                "For example, map **Costco** or **Fred Meyer** to **Grocery** so every past and future transaction from that merchant automatically lands there."
            )
            merchant_list = sorted(
                budget_spend_all_months["merchant"].dropna().astype(str).str.strip().unique().tolist()
            )
            mr1, mr2, mr3 = st.columns([2, 1, 1])
            chosen_merchant = mr1.selectbox(
                "Merchant",
                [m for m in merchant_list if m],
                key="merchant_rule_select",
            ) if merchant_list else ""
            chosen_merch_cat = mr2.selectbox(
                "Budget Category",
                budget_categories,
                key="merchant_rule_cat",
            )
            if mr3.button("Save Merchant Rule", width="stretch") and chosen_merchant:
                db.set_merchant_budget_rule(chosen_merchant, chosen_merch_cat)
                clear_caches()
                st.success(f"All '{chosen_merchant}' transactions now map to '{chosen_merch_cat}'.")
                st.rerun()

            if merchant_budget_rules:
                st.markdown("**Active Merchant Rules**")
                for m_key, m_cat in merchant_budget_rules.items():
                    rc1, rc2 = st.columns([4, 1])
                    rc1.write(f"`{m_key}` → **{m_cat}**")
                    if rc2.button("Remove", key=f"del_mrule_{m_key}"):
                        db.set_merchant_budget_rule(m_key, None)
                        clear_caches()
                        st.rerun()

    # Budget Configuration Expanders (always editable whenever dashboard is opened)
    st.divider()
    with st.expander("Edit Monthly Budget Categories & Min/Max Limits"):
        st.caption(
            "Adjust Min/Max monthly targets or display order below and click **Save Budget Limits**. "
            "Set both Min and Max to `0` to leave a category uncapped (like Misc)."
        )
        budget_edit_df = budgets_df[["category", "min_amount", "max_amount", "sort_order"]].rename(
            columns={
                "category": "Category",
                "min_amount": "Min ($)",
                "max_amount": "Max ($)",
                "sort_order": "Order",
            }
        )
        edited_budgets = st.data_editor(
            budget_edit_df,
            width="stretch",
            hide_index=True,
            key="monthly_budgets_editor",
            column_config={
                "Category": st.column_config.TextColumn(disabled=True),
                "Min ($)": st.column_config.NumberColumn(min_value=0.0, step=25.0, format="$%.2f"),
                "Max ($)": st.column_config.NumberColumn(min_value=0.0, step=25.0, format="$%.2f"),
                "Order": st.column_config.NumberColumn(min_value=1, max_value=999, step=1),
            },
        )
        if st.button("Save Budget Limits", type="primary", key="save_budget_limits_btn"):
            invalid_rows = edited_budgets[
                (edited_budgets["Max ($)"] > 0) & (edited_budgets["Min ($)"] > edited_budgets["Max ($)"])
            ]
            if not invalid_rows.empty:
                st.error(
                    f"Min ($) cannot exceed Max ($) for: {', '.join(invalid_rows['Category'].tolist())}"
                )
            else:
                payload = [
                    {
                        "category": r["Category"],
                        "min_amount": float(r["Min ($)"]),
                        "max_amount": float(r["Max ($)"]),
                        "sort_order": int(r["Order"]),
                    }
                    for _, r in edited_budgets.iterrows()
                ]
                db.save_monthly_budgets_bulk(payload)
                clear_caches()
                st.success("Monthly budget limits saved!")
                st.rerun()

        st.markdown("---")
        add_c, ren_c, del_c = st.columns(3)

        with add_c:
            st.markdown("**Add New Category**")
            new_b_name = st.text_input("Category Name", placeholder="e.g., Travel, Utilities", key="add_bcat_name")
            new_b_min = st.number_input("Min ($)", min_value=0.0, step=25.0, value=0.0, key="add_bcat_min")
            new_b_max = st.number_input("Max ($)", min_value=0.0, step=25.0, value=200.0, key="add_bcat_max")
            if st.button("Add Category", key="add_bcat_btn"):
                if not new_b_name.strip():
                    st.error("Enter a category name.")
                elif new_b_max > 0 and new_b_min > new_b_max:
                    st.error("Min ($) cannot exceed Max ($).")
                else:
                    db.upsert_monthly_budget(new_b_name.strip(), new_b_min, new_b_max)
                    clear_caches()
                    st.success(f"Added budget category '{new_b_name.strip()}'.")
                    st.rerun()

        with ren_c:
            st.markdown("**Rename Category**")
            renamable = [c for c in budget_categories if c != "Misc"]
            if renamable:
                ren_old = st.selectbox("Existing Category", renamable, key="ren_bcat_old")
                ren_new = st.text_input("New Name", placeholder="e.g., Gym & Health", key="ren_bcat_new")
                if st.button("Rename Category", key="ren_bcat_btn"):
                    try:
                        db.rename_monthly_budget(ren_old, ren_new)
                        clear_caches()
                        st.success(f"Renamed '{ren_old}' → '{ren_new.strip()}'.")
                        st.rerun()
                    except ValueError as exc:
                        st.error(str(exc))

        with del_c:
            st.markdown("**Delete Category**")
            deletable = [c for c in budget_categories if c != "Misc"]
            if deletable:
                del_cat = st.selectbox("Category to Remove", deletable, key="del_bcat_sel")
                st.caption("Transactions & rules in a deleted category automatically fall back to **Misc**.")
                if st.button("Delete Category", key="del_bcat_btn"):
                    try:
                        db.delete_monthly_budget(del_cat)
                        clear_caches()
                        st.success(f"Deleted '{del_cat}'.")
                        st.rerun()
                    except ValueError as exc:
                        st.error(str(exc))

    with st.expander("Edit Plaid Category → Budget Category Mapping Rules"):
        st.caption(
            "Customize which Plaid subcategories automatically roll up into each Budget Category. "
            "Any unmapped category defaults to **Misc**."
        )
        observed_subcats = set()
        if not budget_spend_all_months.empty:
            observed_subcats.update(
                budget_spend_all_months["subcategory"].dropna().astype(str).str.strip().str.upper().tolist()
            )
        all_plaid_keys = sorted(
            k for k in (observed_subcats | set(plaid_budget_rules.keys())) if k
        )
        rules_rows = [
            {
                "Plaid Category / Subcategory": k,
                "Budget Category": plaid_budget_rules.get(k, "Misc")
                if plaid_budget_rules.get(k, "Misc") in budget_categories
                else "Misc",
            }
            for k in all_plaid_keys
        ]
        rules_df = pd.DataFrame(rules_rows)
        edited_rules = st.data_editor(
            rules_df,
            width="stretch",
            hide_index=True,
            key="plaid_budget_rules_editor",
            column_config={
                "Plaid Category / Subcategory": st.column_config.TextColumn(disabled=True),
                "Budget Category": st.column_config.SelectboxColumn(
                    options=budget_categories,
                    required=True,
                ),
            },
        )
        if st.button("Save Mapping Rules", type="primary", key="save_plaid_rules_btn"):
            new_rules = dict(
                zip(
                    edited_rules["Plaid Category / Subcategory"],
                    edited_rules["Budget Category"],
                )
            )
            db.save_budget_category_rules_bulk(new_rules)
            clear_caches()
            st.success("Category mapping rules saved!")
            st.rerun()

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
                overview_group_mode = st.radio(
                    "Group by",
                    ["Budget Categories", "Plaid Categories"],
                    horizontal=True,
                    key="overview_cat_mode",
                )
                group_col = "budget_category" if overview_group_mode == "Budget Categories" else "category"
                cat_summary = (
                    spending_df.groupby(group_col, as_index=False)
                    .agg(tx_count=("amount", "count"), total_spend=("amount", "sum"))
                    .sort_values("total_spend", ascending=False)
                )
                cat_summary["pct"] = (cat_summary["total_spend"] / total_spend * 100).round(1)
                st.bar_chart(cat_summary.set_index(group_col)["total_spend"])
                st.dataframe(
                    cat_summary.rename(
                        columns={
                            group_col: "Category",
                            "tx_count": "Txns",
                            "total_spend": "Spend ($)",
                            "pct": "% of Spend",
                        }
                    ),
                    width="stretch",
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
                st.dataframe(monthly_df.round(2), width="stretch")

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
                    width="stretch",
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
        map_df = spending_df[spending_df["amount"] > 0].dropna(subset=["location_lat", "location_lon"]).copy()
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
                    width="stretch",
                    hide_index=True,
                )

with tab_accounts:
    st.subheader("Linked Accounts")
    display_accts = filtered_accounts[
        ["owner", "bank", "name", "mask", "type", "subtype", "available", "current", "credit_limit", "updated_at"]
    ]
    st.dataframe(display_accts, width="stretch", hide_index=True)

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
        f1, f2, f3 = st.columns([2, 1, 1])
        search_text = f1.text_input("Search merchant or description", "")
        all_budget_cats_present = [
            c for c in budget_categories if c in set(filtered_tx["budget_category"].unique())
        ] + [
            c for c in sorted(filtered_tx["budget_category"].unique().tolist())
            if c not in budget_categories
        ]
        selected_bcats = f2.multiselect(
            "Filter budget categories",
            all_budget_cats_present,
            default=all_budget_cats_present,
        )
        all_cats = sorted(filtered_tx["category"].unique().tolist())
        selected_cats = f3.multiselect("Filter Plaid categories", all_cats, default=all_cats)

        table_df = filtered_tx[
            filtered_tx["budget_category"].isin(selected_bcats)
            & filtered_tx["category"].isin(selected_cats)
        ].copy()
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
            "budget_category",
            "category",
            "subcategory",
            "amount",
            "pending",
        ]
        st.dataframe(
            table_df[display_cols].assign(date=table_df["date"].dt.strftime("%Y-%m-%d")),
            width="stretch",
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
            "Both Budget Category and Plaid/Transfer overrides are stored in SQLite and preserved across future Plaid syncs."
        )
        if not table_df.empty:
            tx_options = {
                f"{row['date'].strftime('%Y-%m-%d')} | {row['merchant']} | ${row['amount']:.2f} [{row['budget_category']} / {row['category']}]": row["transaction_id"]
                for _, row in table_df.head(150).iterrows()
            }
            chosen_label = st.selectbox("Select transaction", list(tx_options.keys()))
            chosen_tx_id = tx_options[chosen_label]

            ov_left, ov_right = st.columns(2)
            with ov_left:
                st.markdown("**Budget Category Override**")
                bcat_choice = st.selectbox(
                    "Assign to Budget Category",
                    budget_categories + ["Auto (Reset)"],
                    key="tx_tab_bcat_override",
                )
                if st.button("Save Budget Category Override", type="primary"):
                    db.set_transaction_budget_category(
                        chosen_tx_id,
                        None if bcat_choice == "Auto (Reset)" else bcat_choice,
                    )
                    clear_caches()
                    st.success("Budget category updated! Refreshing...")
                    st.rerun()

            with ov_right:
                st.markdown("**Plaid / Transfer Category Override**")
                new_cat = st.text_input(
                    "New Plaid category (e.g., TRANSFER_OUT, TRANSFER_IN, FOOD_AND_DRINK — leave blank to reset)"
                )
                if st.button("Save Plaid Category Override"):
                    db.set_custom_category(chosen_tx_id, new_cat)
                    clear_caches()
                    st.success("Plaid category updated! Refreshing...")
                    st.rerun()
