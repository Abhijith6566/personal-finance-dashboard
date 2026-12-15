"""
SQLite storage layer for Personal Finance Dashboard.

Stores non-secret financial metadata (items, accounts, daily balance snapshots,
and categorized transactions) in finance.db. Plaid access_tokens remain in
tokens.json so secrets are separated from analytics data.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "finance.db"

# Plaid personal_finance_category values that represent internal money movement
# rather than real income or spending (e.g., paying a credit card from checking).
TRANSFER_PRIMARY_CATEGORIES = {
    "TRANSFER_IN",
    "TRANSFER_OUT",
    "LOAN_PAYMENTS",
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def today_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def get_connection(db_path: Path = DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db(db_path: Path = DB_PATH) -> None:
    """Create tables and indexes if they do not exist."""
    with get_connection(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS items (
                item_id TEXT PRIMARY KEY,
                label TEXT UNIQUE NOT NULL,
                env TEXT NOT NULL,
                owner TEXT DEFAULT 'Abhijith',
                profile TEXT DEFAULT 'primary',
                sync_cursor TEXT,
                last_synced_at TEXT
            );

            CREATE TABLE IF NOT EXISTS accounts (
                account_id TEXT PRIMARY KEY,
                item_id TEXT NOT NULL,
                name TEXT,
                official_name TEXT,
                mask TEXT,
                type TEXT,
                subtype TEXT,
                available REAL,
                current REAL,
                credit_limit REAL,
                currency TEXT,
                is_excluded INTEGER DEFAULT 0,
                updated_at TEXT,
                FOREIGN KEY (item_id) REFERENCES items(item_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS balance_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id TEXT NOT NULL,
                recorded_date TEXT NOT NULL,
                available REAL,
                current REAL,
                UNIQUE(account_id, recorded_date),
                FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS transactions (
                transaction_id TEXT PRIMARY KEY,
                account_id TEXT NOT NULL,
                item_id TEXT NOT NULL,
                date TEXT NOT NULL,
                name TEXT,
                merchant_name TEXT,
                amount REAL NOT NULL,
                currency TEXT,
                pending INTEGER DEFAULT 0,
                category_primary TEXT,
                category_detailed TEXT,
                custom_category TEXT,
                payment_channel TEXT,
                location_address TEXT,
                location_city TEXT,
                location_region TEXT,
                location_postal_code TEXT,
                location_country TEXT,
                location_lat REAL,
                location_lon REAL,
                updated_at TEXT,
                FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE CASCADE,
                FOREIGN KEY (item_id) REFERENCES items(item_id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_tx_date ON transactions(date);
            CREATE INDEX IF NOT EXISTS idx_tx_account ON transactions(account_id);
            CREATE INDEX IF NOT EXISTS idx_tx_category ON transactions(category_primary);

            CREATE TABLE IF NOT EXISTS savings_goals (
                account_id TEXT PRIMARY KEY,
                goal_name TEXT,
                target_amount REAL DEFAULT 0.0,
                updated_at TEXT,
                FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS investment_holdings (
                account_id TEXT NOT NULL,
                security_id TEXT NOT NULL,
                item_id TEXT NOT NULL,
                ticker TEXT,
                security_name TEXT,
                security_type TEXT,
                quantity REAL,
                institution_price REAL,
                institution_value REAL,
                cost_basis REAL,
                currency TEXT,
                updated_at TEXT,
                PRIMARY KEY (account_id, security_id),
                FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE CASCADE,
                FOREIGN KEY (item_id) REFERENCES items(item_id) ON DELETE CASCADE
            );
            """
        )

        # Safe migration for existing finance.db files created before owner/profile support
        existing_item_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(items)").fetchall()
        }
        if "owner" not in existing_item_cols:
            conn.execute("ALTER TABLE items ADD COLUMN owner TEXT DEFAULT 'Abhijith'")
            conn.execute("UPDATE items SET owner = 'Abhijith' WHERE owner IS NULL OR owner = ''")
        if "profile" not in existing_item_cols:
            conn.execute("ALTER TABLE items ADD COLUMN profile TEXT DEFAULT 'primary'")
            conn.execute("UPDATE items SET profile = 'primary' WHERE profile IS NULL OR profile = ''")

        # Safe migration for accounts.is_excluded (for authorized-user / joint duplicate accounts)
        existing_acct_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(accounts)").fetchall()
        }
        if "is_excluded" not in existing_acct_cols:
            conn.execute("ALTER TABLE accounts ADD COLUMN is_excluded INTEGER DEFAULT 0")
            conn.execute("UPDATE accounts SET is_excluded = 0 WHERE is_excluded IS NULL")

        # Safe migration for existing finance.db files created before location support
        existing_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(transactions)").fetchall()
        }
        location_cols = [
            ("location_address", "TEXT"),
            ("location_city", "TEXT"),
            ("location_region", "TEXT"),
            ("location_postal_code", "TEXT"),
            ("location_country", "TEXT"),
            ("location_lat", "REAL"),
            ("location_lon", "REAL"),
        ]
        for col_name, col_type in location_cols:
            if col_name not in existing_cols:
                conn.execute(
                    f"ALTER TABLE transactions ADD COLUMN {col_name} {col_type}"
                )


def upsert_item(
    item_id: str,
    label: str,
    env: str,
    owner: str = "Abhijith",
    profile: str = "primary",
    db_path: Path = DB_PATH,
) -> None:
    init_db(db_path)
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO items (item_id, label, env, owner, profile)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(item_id) DO UPDATE SET
                label = excluded.label,
                env = excluded.env,
                owner = excluded.owner,
                profile = excluded.profile
            """,
            (item_id, label, env, owner, profile),
        )


def get_sync_cursor(item_id: str, db_path: Path = DB_PATH) -> str | None:
    init_db(db_path)
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT sync_cursor FROM items WHERE item_id = ?", (item_id,)
        ).fetchone()
        return row["sync_cursor"] if row else None


def set_sync_cursor(item_id: str, cursor: str, db_path: Path = DB_PATH) -> None:
    init_db(db_path)
    with get_connection(db_path) as conn:
        conn.execute(
            """
            UPDATE items
            SET sync_cursor = ?, last_synced_at = ?
            WHERE item_id = ?
            """,
            (cursor, utc_now_iso(), item_id),
        )


def reset_sync_cursors(item_id: str | None = None, db_path: Path = DB_PATH) -> None:
    """Clear saved sync cursor(s) to force a full backfill from Plaid."""
    init_db(db_path)
    with get_connection(db_path) as conn:
        if item_id:
            conn.execute("UPDATE items SET sync_cursor = NULL WHERE item_id = ?", (item_id,))
        else:
            conn.execute("UPDATE items SET sync_cursor = NULL")


def _get(obj: Any, key: str, default: Any = None) -> Any:
    """Safely read a key from either a dict or a Plaid SDK model object."""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    try:
        return obj[key]
    except (KeyError, TypeError):
        return getattr(obj, key, default)


def upsert_accounts(item_id: str, accounts: Iterable[Any], db_path: Path = DB_PATH) -> int:
    """Upsert account metadata and record today's balance snapshot."""
    init_db(db_path)
    now = utc_now_iso()
    today = today_iso()
    count = 0

    with get_connection(db_path) as conn:
        for acct in accounts:
            balances = _get(acct, "balances", {})
            account_id = _get(acct, "account_id")
            acct_type = str(_get(acct, "type", ""))
            subtype = str(_get(acct, "subtype", ""))
            available = _get(balances, "available")
            current = _get(balances, "current")
            credit_limit = _get(balances, "limit")
            currency = _get(balances, "iso_currency_code") or "USD"

            conn.execute(
                """
                INSERT INTO accounts (
                    account_id, item_id, name, official_name, mask,
                    type, subtype, available, current, credit_limit, currency, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(account_id) DO UPDATE SET
                    name = excluded.name,
                    official_name = excluded.official_name,
                    mask = excluded.mask,
                    type = excluded.type,
                    subtype = excluded.subtype,
                    available = excluded.available,
                    current = excluded.current,
                    credit_limit = excluded.credit_limit,
                    currency = excluded.currency,
                    updated_at = excluded.updated_at
                """,
                (
                    account_id,
                    item_id,
                    _get(acct, "name"),
                    _get(acct, "official_name"),
                    _get(acct, "mask"),
                    acct_type,
                    subtype,
                    available,
                    current,
                    credit_limit,
                    currency,
                    now,
                ),
            )

            conn.execute(
                """
                INSERT INTO balance_history (account_id, recorded_date, available, current)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(account_id, recorded_date) DO UPDATE SET
                    available = excluded.available,
                    current = excluded.current
                """,
                (account_id, today, available, current),
            )
            count += 1

    return count


def apply_transaction_sync(
    item_id: str,
    added: Iterable[Any],
    modified: Iterable[Any],
    removed: Iterable[Any],
    db_path: Path = DB_PATH,
) -> dict[str, int]:
    """Apply Plaid /transactions/sync batches to SQLite, preserving custom_category."""
    init_db(db_path)
    now = utc_now_iso()
    stats = {"added": 0, "modified": 0, "removed": 0}

    def _upsert_tx(conn: sqlite3.Connection, tx: Any) -> None:
        pfc = _get(tx, "personal_finance_category") or {}
        primary = _get(pfc, "primary") or "UNCATEGORIZED"
        detailed = _get(pfc, "detailed") or ""
        loc = _get(tx, "location") or {}
        tx_date = _get(tx, "date")
        date_str = tx_date.isoformat() if hasattr(tx_date, "isoformat") else str(tx_date)

        conn.execute(
            """
            INSERT INTO transactions (
                transaction_id, account_id, item_id, date, name, merchant_name,
                amount, currency, pending, category_primary, category_detailed,
                payment_channel, location_address, location_city, location_region,
                location_postal_code, location_country, location_lat, location_lon,
                updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(transaction_id) DO UPDATE SET
                account_id = excluded.account_id,
                date = excluded.date,
                name = excluded.name,
                merchant_name = excluded.merchant_name,
                amount = excluded.amount,
                currency = excluded.currency,
                pending = excluded.pending,
                category_primary = excluded.category_primary,
                category_detailed = excluded.category_detailed,
                payment_channel = excluded.payment_channel,
                location_address = excluded.location_address,
                location_city = excluded.location_city,
                location_region = excluded.location_region,
                location_postal_code = excluded.location_postal_code,
                location_country = excluded.location_country,
                location_lat = excluded.location_lat,
                location_lon = excluded.location_lon,
                updated_at = excluded.updated_at
            """,
            (
                _get(tx, "transaction_id"),
                _get(tx, "account_id"),
                item_id,
                date_str,
                _get(tx, "name"),
                _get(tx, "merchant_name"),
                float(_get(tx, "amount", 0.0)),
                _get(tx, "iso_currency_code") or "USD",
                1 if _get(tx, "pending") else 0,
                primary,
                detailed,
                str(_get(tx, "payment_channel", "")),
                _get(loc, "address"),
                _get(loc, "city"),
                _get(loc, "region"),
                _get(loc, "postal_code"),
                _get(loc, "country"),
                _get(loc, "lat"),
                _get(loc, "lon"),
                now,
            ),
        )

    with get_connection(db_path) as conn:
        for tx in added:
            _upsert_tx(conn, tx)
            stats["added"] += 1
        for tx in modified:
            _upsert_tx(conn, tx)
            stats["modified"] += 1
        for rem in removed:
            tx_id = _get(rem, "transaction_id")
            if tx_id:
                conn.execute("DELETE FROM transactions WHERE transaction_id = ?", (tx_id,))
                stats["removed"] += 1

    return stats


def set_account_excluded(
    account_id: str, excluded: bool, db_path: Path = DB_PATH
) -> None:
    """Exclude or re-include an account (e.g., authorized-user duplicate) from totals & charts."""
    init_db(db_path)
    with get_connection(db_path) as conn:
        conn.execute(
            "UPDATE accounts SET is_excluded = ? WHERE account_id = ?",
            (1 if excluded else 0, account_id),
        )


def set_custom_category(
    transaction_id: str, custom_category: str | None, db_path: Path = DB_PATH
) -> None:
    """Override a transaction's category (preserved across future Plaid syncs)."""
    init_db(db_path)
    value = custom_category.strip().upper() if custom_category and custom_category.strip() else None
    with get_connection(db_path) as conn:
        conn.execute(
            "UPDATE transactions SET custom_category = ? WHERE transaction_id = ?",
            (value, transaction_id),
        )


def set_savings_goal(
    account_id: str, goal_name: str, target_amount: float, db_path: Path = DB_PATH
) -> None:
    """Save or update a savings account's custom goal name and target dollar amount."""
    init_db(db_path)
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO savings_goals (account_id, goal_name, target_amount, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(account_id) DO UPDATE SET
                goal_name = excluded.goal_name,
                target_amount = excluded.target_amount,
                updated_at = excluded.updated_at
            """,
            (account_id, goal_name.strip(), float(target_amount), utc_now_iso()),
        )


def replace_investment_holdings(
    item_id: str,
    holdings: Iterable[Any],
    securities: Iterable[Any],
    db_path: Path = DB_PATH,
) -> int:
    """Replace an item's investment holdings with the latest Plaid snapshot."""
    init_db(db_path)
    now = utc_now_iso()
    sec_map = {_get(s, "security_id"): s for s in securities}
    count = 0

    with get_connection(db_path) as conn:
        conn.execute("DELETE FROM investment_holdings WHERE item_id = ?", (item_id,))
        for h in holdings:
            sec_id = _get(h, "security_id")
            sec = sec_map.get(sec_id, {})
            conn.execute(
                """
                INSERT INTO investment_holdings (
                    account_id, security_id, item_id, ticker, security_name,
                    security_type, quantity, institution_price, institution_value,
                    cost_basis, currency, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    _get(h, "account_id"),
                    sec_id,
                    item_id,
                    _get(sec, "ticker_symbol"),
                    _get(sec, "name"),
                    str(_get(sec, "type", "")),
                    _get(h, "quantity"),
                    _get(h, "institution_price"),
                    _get(h, "institution_value"),
                    _get(h, "cost_basis"),
                    _get(h, "iso_currency_code") or "USD",
                    now,
                ),
            )
            count += 1

    return count


def get_category_and_inflow_summary(db_path: Path = DB_PATH) -> dict[str, Any]:
    """Return high-level cash inflows, spending by category, and account balances."""
    init_db(db_path)
    with get_connection(db_path) as conn:
        placeholders = ",".join("?" for _ in TRANSFER_PRIMARY_CATEGORIES)
        transfer_params = tuple(TRANSFER_PRIMARY_CATEGORIES)

        # Plaid convention: positive amount = money leaving account (spending),
        # negative amount = money entering account (inflow / deposit / refund).
        inflow_row = conn.execute(
            f"""
            SELECT COALESCE(SUM(-t.amount), 0.0) AS total_inflow
            FROM transactions t
            JOIN accounts a ON a.account_id = t.account_id
            WHERE t.amount < 0
              AND a.type = 'depository'
              AND COALESCE(a.is_excluded, 0) = 0
              AND COALESCE(t.custom_category, t.category_primary) NOT IN ({placeholders})
            """,
            transfer_params,
        ).fetchone()

        category_rows = conn.execute(
            f"""
            SELECT
                COALESCE(t.custom_category, t.category_primary, 'UNCATEGORIZED') AS category,
                COUNT(*) AS tx_count,
                ROUND(SUM(t.amount), 2) AS total_spend
            FROM transactions t
            JOIN accounts a ON a.account_id = t.account_id
            WHERE t.amount > 0
              AND COALESCE(a.is_excluded, 0) = 0
              AND COALESCE(t.custom_category, t.category_primary) NOT IN ({placeholders})
            GROUP BY category
            ORDER BY total_spend DESC
            """,
            transfer_params,
        ).fetchall()

        balance_rows = conn.execute(
            """
            SELECT i.label AS bank, a.name, a.type, a.subtype, a.available, a.current, a.currency
            FROM accounts a
            JOIN items i ON i.item_id = a.item_id
            WHERE COALESCE(a.is_excluded, 0) = 0
            ORDER BY i.label, a.type, a.name
            """
        ).fetchall()

    total_spend = round(sum(r["total_spend"] for r in category_rows), 2)
    total_inflow = round(float(inflow_row["total_inflow"]), 2)
    return {
        "total_inflow": total_inflow,
        "total_spend": total_spend,
        "net_cash_flow": round(total_inflow - total_spend, 2),
        "categories": [dict(r) for r in category_rows],
        "accounts": [dict(r) for r in balance_rows],
    }
