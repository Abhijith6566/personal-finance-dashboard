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

DEFAULT_MONTHLY_BUDGETS: list[tuple[str, float, float, int]] = [
    ("Rent", 0.0, 0.0, 1),
    ("Grocery", 0.0, 0.0, 2),
    ("Eating Out", 0.0, 0.0, 3),
    ("Shopping", 0.0, 0.0, 4),
    ("Personal Health", 0.0, 0.0, 5),
    ("Gasoline", 0.0, 0.0, 6),
    ("Travel & Transportation", 0.0, 0.0, 7),
    ("Misc", 0.0, 0.0, 99),
]

DEFAULT_BUDGET_CATEGORY_RULES: dict[str, str] = {
    # Rent & core housing utilities
    "RENT_AND_UTILITIES_RENT": "Rent",
    "RENT_AND_UTILITIES_GAS_AND_ELECTRICITY": "Rent",
    "RENT_AND_UTILITIES_WATER": "Rent",
    "RENT_AND_UTILITIES_SEWAGE_AND_WASTE_MANAGEMENT": "Rent",
    # Grocery
    "FOOD_AND_DRINK_GROCERIES": "Grocery",
    # Eating Out
    "FOOD_AND_DRINK_RESTAURANT": "Eating Out",
    "FOOD_AND_DRINK_FAST_FOOD": "Eating Out",
    "FOOD_AND_DRINK_COFFEE": "Eating Out",
    "FOOD_AND_DRINK_OTHER_FOOD_AND_DRINK": "Eating Out",
    "FOOD_AND_DRINK_BEER_WINE_AND_LIQUOR": "Eating Out",
    "FOOD_AND_DRINK_VENDING_MACHINES": "Eating Out",
    "FOOD_AND_DRINK": "Eating Out",
    # Shopping
    "GENERAL_MERCHANDISE_CLOTHING_AND_ACCESSORIES": "Shopping",
    "GENERAL_MERCHANDISE_DEPARTMENT_STORES": "Shopping",
    "GENERAL_MERCHANDISE_ELECTRONICS": "Shopping",
    "GENERAL_MERCHANDISE_ONLINE_MARKETPLACES": "Shopping",
    "GENERAL_MERCHANDISE_GIFTS_AND_NOVELTIES": "Shopping",
    "GENERAL_MERCHANDISE_SPORTING_GOODS": "Shopping",
    "GENERAL_MERCHANDISE_OFFICE_SUPPLIES": "Shopping",
    "GENERAL_MERCHANDISE_BOOKSTORES_AND_NEWSSTANDS": "Shopping",
    "GENERAL_MERCHANDISE_CONVENIENCE_STORES": "Shopping",
    "GENERAL_MERCHANDISE_DISCOUNT_STORES": "Shopping",
    "GENERAL_MERCHANDISE_SUPERSTORES": "Shopping",
    "GENERAL_MERCHANDISE": "Shopping",
    # Personal Health (Gym, fitness, medical, personal care)
    "PERSONAL_CARE_GYMS_AND_FITNESS_CENTERS": "Personal Health",
    "PERSONAL_CARE_HAIR_AND_BEAUTY": "Personal Health",
    "PERSONAL_CARE": "Personal Health",
    "MEDICAL_DENTAL_CARE": "Personal Health",
    "MEDICAL_PHARMACIES_AND_SUPPLEMENTS": "Personal Health",
    "MEDICAL_PRIMARY_CARE": "Personal Health",
    "MEDICAL_EYE_CARE": "Personal Health",
    "MEDICAL": "Personal Health",
    # Gasoline / Fuel
    "TRANSPORTATION_GAS": "Gasoline",
    # Travel & Transportation (non-gas)
    "TRAVEL": "Travel & Transportation",
    "TRAVEL_FLIGHTS": "Travel & Transportation",
    "TRAVEL_LODGING": "Travel & Transportation",
    "TRAVEL_RENTAL_CARS": "Travel & Transportation",
    "TRAVEL_OTHER_TRAVEL": "Travel & Transportation",
    "TRANSPORTATION": "Travel & Transportation",
    "TRANSPORTATION_TAXIS_AND_RIDE_SHARES": "Travel & Transportation",
    "TRANSPORTATION_PARKING": "Travel & Transportation",
    "TRANSPORTATION_PUBLIC_TRANSIT": "Travel & Transportation",
    "TRANSPORTATION_TOLLS": "Travel & Transportation",
    "TRANSPORTATION_BIKES_AND_SCOOTERS": "Travel & Transportation",
    "TRANSPORTATION_OTHER_TRANSPORTATION": "Travel & Transportation",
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
                owner TEXT DEFAULT 'Primary',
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
                budget_category TEXT,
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

            CREATE TABLE IF NOT EXISTS monthly_budgets (
                category TEXT PRIMARY KEY,
                min_amount REAL NOT NULL DEFAULT 0.0,
                max_amount REAL NOT NULL DEFAULT 0.0,
                sort_order INTEGER NOT NULL DEFAULT 50,
                updated_at TEXT
            );

            CREATE TABLE IF NOT EXISTS budget_category_rules (
                plaid_key TEXT PRIMARY KEY,
                budget_category TEXT NOT NULL,
                updated_at TEXT
            );

            CREATE TABLE IF NOT EXISTS merchant_budget_rules (
                merchant_key TEXT PRIMARY KEY,
                budget_category TEXT NOT NULL,
                updated_at TEXT
            );
            """
        )

        # Safe migration for existing finance.db files created before owner/profile support
        existing_item_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(items)").fetchall()
        }
        if "owner" not in existing_item_cols:
            conn.execute("ALTER TABLE items ADD COLUMN owner TEXT DEFAULT 'Primary'")
            conn.execute("UPDATE items SET owner = 'Primary' WHERE owner IS NULL OR owner = ''")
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

        if "budget_category" not in existing_cols:
            conn.execute("ALTER TABLE transactions ADD COLUMN budget_category TEXT")

        # Seed default monthly budget categories & Plaid mapping rules only on first setup
        budget_count = conn.execute("SELECT COUNT(*) FROM monthly_budgets").fetchone()[0]
        if budget_count == 0:
            now = utc_now_iso()
            conn.executemany(
                """
                INSERT INTO monthly_budgets (category, min_amount, max_amount, sort_order, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                [(cat, mn, mx, order, now) for cat, mn, mx, order in DEFAULT_MONTHLY_BUDGETS],
            )

        rules_count = conn.execute("SELECT COUNT(*) FROM budget_category_rules").fetchone()[0]
        if rules_count == 0:
            now = utc_now_iso()
            conn.executemany(
                """
                INSERT INTO budget_category_rules (plaid_key, budget_category, updated_at)
                VALUES (?, ?, ?)
                """,
                [(k, v, now) for k, v in DEFAULT_BUDGET_CATEGORY_RULES.items()],
            )


def upsert_item(
    item_id: str,
    label: str,
    env: str,
    owner: str = "Primary",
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


def set_transaction_budget_category(
    transaction_id: str, budget_category: str | None, db_path: Path = DB_PATH
) -> None:
    """Override a transaction's budget category (preserved across future Plaid syncs)."""
    init_db(db_path)
    value = budget_category.strip() if budget_category and budget_category.strip() else None
    with get_connection(db_path) as conn:
        conn.execute(
            "UPDATE transactions SET budget_category = ? WHERE transaction_id = ?",
            (value, transaction_id),
        )


def set_transactions_budget_categories_bulk(
    updates: dict[str, str | None], db_path: Path = DB_PATH
) -> int:
    """Batch-update transactions.budget_category; None/blank resets to automatic mapping."""
    init_db(db_path)
    if not updates:
        return 0
    rows = [
        (val.strip() if val and val.strip() else None, tx_id)
        for tx_id, val in updates.items()
    ]
    with get_connection(db_path) as conn:
        conn.executemany(
            "UPDATE transactions SET budget_category = ? WHERE transaction_id = ?",
            rows,
        )
    return len(rows)


def get_monthly_budgets(db_path: Path = DB_PATH) -> list[dict[str, Any]]:
    """Return all configured monthly budget categories ordered by sort_order, category."""
    init_db(db_path)
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT category, min_amount, max_amount, sort_order, updated_at
            FROM monthly_budgets
            ORDER BY sort_order ASC, category ASC
            """
        ).fetchall()
    return [dict(r) for r in rows]


def upsert_monthly_budget(
    category: str,
    min_amount: float,
    max_amount: float,
    sort_order: int | None = None,
    db_path: Path = DB_PATH,
) -> None:
    """Create or update a monthly budget category."""
    init_db(db_path)
    cat = category.strip()
    if not cat:
        raise ValueError("Budget category name cannot be empty.")
    now = utc_now_iso()
    with get_connection(db_path) as conn:
        if sort_order is None:
            row = conn.execute(
                "SELECT sort_order FROM monthly_budgets WHERE category = ?", (cat,)
            ).fetchone()
            if row is not None:
                sort_order = int(row["sort_order"])
            else:
                max_row = conn.execute(
                    "SELECT COALESCE(MAX(sort_order), 0) AS mx FROM monthly_budgets WHERE category != 'Misc'"
                ).fetchone()
                sort_order = int(max_row["mx"]) + 1 if cat != "Misc" else 99
        conn.execute(
            """
            INSERT INTO monthly_budgets (category, min_amount, max_amount, sort_order, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(category) DO UPDATE SET
                min_amount = excluded.min_amount,
                max_amount = excluded.max_amount,
                sort_order = excluded.sort_order,
                updated_at = excluded.updated_at
            """,
            (cat, float(min_amount), float(max_amount), int(sort_order), now),
        )


def save_monthly_budgets_bulk(
    rows: Iterable[dict[str, Any]], db_path: Path = DB_PATH
) -> int:
    """Persist edited min/max/sort_order values for existing or new budget categories."""
    init_db(db_path)
    now = utc_now_iso()
    count = 0
    with get_connection(db_path) as conn:
        for r in rows:
            cat = str(r.get("category") or "").strip()
            if not cat:
                continue
            min_amt = float(r.get("min_amount") or 0.0)
            max_amt = float(r.get("max_amount") or 0.0)
            sort_ord = int(r.get("sort_order") if r.get("sort_order") is not None else 50)
            conn.execute(
                """
                INSERT INTO monthly_budgets (category, min_amount, max_amount, sort_order, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(category) DO UPDATE SET
                    min_amount = excluded.min_amount,
                    max_amount = excluded.max_amount,
                    sort_order = excluded.sort_order,
                    updated_at = excluded.updated_at
                """,
                (cat, min_amt, max_amt, sort_ord, now),
            )
            count += 1
    return count


def rename_monthly_budget(
    old_name: str, new_name: str, db_path: Path = DB_PATH
) -> None:
    """Rename a budget category and cascade the new name across rules and transaction overrides."""
    init_db(db_path)
    old_clean = old_name.strip()
    new_clean = new_name.strip()
    if not old_clean or not new_clean:
        raise ValueError("Category names cannot be empty.")
    if old_clean == "Misc":
        raise ValueError("The fallback 'Misc' category cannot be renamed.")
    if old_clean == new_clean:
        return
    now = utc_now_iso()
    with get_connection(db_path) as conn:
        existing = conn.execute(
            "SELECT min_amount, max_amount, sort_order FROM monthly_budgets WHERE category = ?",
            (old_clean,),
        ).fetchone()
        if existing is None:
            raise ValueError(f"Budget category '{old_clean}' not found.")
        clash = conn.execute(
            "SELECT 1 FROM monthly_budgets WHERE category = ?", (new_clean,)
        ).fetchone()
        if clash is not None:
            raise ValueError(f"Budget category '{new_clean}' already exists.")
        conn.execute(
            """
            INSERT INTO monthly_budgets (category, min_amount, max_amount, sort_order, updated_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (new_clean, existing["min_amount"], existing["max_amount"], existing["sort_order"], now),
        )
        conn.execute(
            "UPDATE budget_category_rules SET budget_category = ?, updated_at = ? WHERE budget_category = ?",
            (new_clean, now, old_clean),
        )
        conn.execute(
            "UPDATE merchant_budget_rules SET budget_category = ?, updated_at = ? WHERE budget_category = ?",
            (new_clean, now, old_clean),
        )
        conn.execute(
            "UPDATE transactions SET budget_category = ? WHERE budget_category = ?",
            (new_clean, old_clean),
        )
        conn.execute("DELETE FROM monthly_budgets WHERE category = ?", (old_clean,))


def delete_monthly_budget(category: str, db_path: Path = DB_PATH) -> None:
    """Delete a budget category and fall back its rules/overrides to Misc."""
    init_db(db_path)
    cat = category.strip()
    if cat == "Misc":
        raise ValueError("The fallback 'Misc' category cannot be deleted.")
    now = utc_now_iso()
    with get_connection(db_path) as conn:
        conn.execute(
            "UPDATE budget_category_rules SET budget_category = 'Misc', updated_at = ? WHERE budget_category = ?",
            (now, cat),
        )
        conn.execute(
            "DELETE FROM merchant_budget_rules WHERE budget_category = ?",
            (cat,),
        )
        conn.execute(
            "UPDATE transactions SET budget_category = NULL WHERE budget_category = ?",
            (cat,),
        )
        conn.execute("DELETE FROM monthly_budgets WHERE category = ?", (cat,))


def get_budget_category_rules(db_path: Path = DB_PATH) -> dict[str, str]:
    """Return mapping of Plaid category/subcategory key -> budget category name."""
    init_db(db_path)
    with get_connection(db_path) as conn:
        rows = conn.execute(
            "SELECT plaid_key, budget_category FROM budget_category_rules ORDER BY plaid_key ASC"
        ).fetchall()
    return {r["plaid_key"]: r["budget_category"] for r in rows}


def save_budget_category_rules_bulk(
    rules: dict[str, str], db_path: Path = DB_PATH
) -> int:
    """Upsert Plaid key -> budget category mapping rules."""
    init_db(db_path)
    now = utc_now_iso()
    rows = [
        (k.strip().upper(), v.strip(), now)
        for k, v in rules.items()
        if k and k.strip() and v and v.strip()
    ]
    if not rows:
        return 0
    with get_connection(db_path) as conn:
        conn.executemany(
            """
            INSERT INTO budget_category_rules (plaid_key, budget_category, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(plaid_key) DO UPDATE SET
                budget_category = excluded.budget_category,
                updated_at = excluded.updated_at
            """,
            rows,
        )
    return len(rows)


def get_merchant_budget_rules(db_path: Path = DB_PATH) -> dict[str, str]:
    """Return mapping of lowercase merchant name -> budget category name."""
    init_db(db_path)
    with get_connection(db_path) as conn:
        rows = conn.execute(
            "SELECT merchant_key, budget_category FROM merchant_budget_rules ORDER BY merchant_key ASC"
        ).fetchall()
    return {r["merchant_key"]: r["budget_category"] for r in rows}


def set_merchant_budget_rule(
    merchant_name: str, budget_category: str | None, db_path: Path = DB_PATH
) -> None:
    """Save or delete a merchant -> budget category rule (case-insensitive on merchant name)."""
    init_db(db_path)
    key = merchant_name.strip().lower()
    if not key:
        return
    with get_connection(db_path) as conn:
        if not budget_category or not budget_category.strip():
            conn.execute("DELETE FROM merchant_budget_rules WHERE merchant_key = ?", (key,))
        else:
            conn.execute(
                """
                INSERT INTO merchant_budget_rules (merchant_key, budget_category, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(merchant_key) DO UPDATE SET
                    budget_category = excluded.budget_category,
                    updated_at = excluded.updated_at
                """,
                (key, budget_category.strip(), utc_now_iso()),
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
            WHERE (t.amount > 0 OR (t.amount < 0 AND LOWER(a.type) = 'credit'))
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
