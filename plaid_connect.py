"""
Plaid Starter CLI & Sync Module

Run interactively:
    python plaid_connect.py

Sync all saved banks to SQLite (non-interactive):
    python plaid_connect.py --sync

Or import into a Python shell:
    >>> from plaid_connect import get_client, sync_all_banks
    >>> client = get_client()
    >>> sync_all_banks(client)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse
import webbrowser
from pathlib import Path
from typing import Any

import db

BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / ".env"
TOKENS_FILE = BASE_DIR / "tokens.json"
LINK_HTML = BASE_DIR / "link.html"


def load_env_file(path: Path = ENV_FILE) -> None:
    """Load simple KEY=VALUE pairs from .env without requiring python-dotenv."""
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def get_plaid_env() -> str:
    load_env_file()
    return os.environ.get("PLAID_ENV", "sandbox").strip().lower()


def get_client():
    """Initialize and return a PlaidApi client using .env or environment variables."""
    load_env_file()

    try:
        from plaid import Plaid, PlaidEnvironment
    except ImportError as exc:
        print(f"Error importing plaid-python: {exc}")
        print("Run: python -m pip install -r requirements.txt")
        sys.exit(1)

    client_id = os.environ.get("PLAID_CLIENT_ID")
    env_name = get_plaid_env()
    secret = (
        os.environ.get("PLAID_PRODUCTION_SECRET")
        if env_name == "production"
        else os.environ.get("PLAID_SANDBOX_SECRET")
    ) or os.environ.get("PLAID_SECRET")

    if not client_id or not secret:
        print("Error: PLAID_CLIENT_ID and the secret for your active PLAID_ENV must be set.")
        print(f"Copy .env.example to {ENV_FILE.name} and add your Plaid keys.")
        sys.exit(1)

    env_map = {
        "sandbox": PlaidEnvironment.SANDBOX,
        "production": PlaidEnvironment.PRODUCTION,
    }
    if env_name not in env_map:
        print(f"Error: Unsupported PLAID_ENV '{env_name}'. Use 'sandbox' or 'production'.")
        sys.exit(1)

    return Plaid(
        environment=env_map[env_name],
        client_id=client_id,
        secret=secret,
    )


def load_tokens() -> dict[str, dict[str, str]]:
    """Load saved bank access tokens from tokens.json."""
    if not TOKENS_FILE.exists():
        return {}
    return json.loads(TOKENS_FILE.read_text(encoding="utf-8"))


def save_token(label: str, access_token: str, item_id: str) -> None:
    """Save a bank's access_token in tokens.json and register the Item in SQLite."""
    env_name = get_plaid_env()
    tokens = load_tokens()
    tokens[label] = {
        "access_token": access_token,
        "item_id": item_id,
        "env": env_name,
    }
    TOKENS_FILE.write_text(json.dumps(tokens, indent=2), encoding="utf-8")
    db.upsert_item(item_id=item_id, label=label, env=env_name)


def create_link_token(
    client,
    user_id: str = "personal-user-1",
    access_token: str | None = None,
    products: list[str] | None = None,
) -> str:
    """
    Create a read-only Plaid link_token.

    - New bank/credit card: products=["transactions"] (default)
    - New investment/brokerage account: products=["investments"]
    - Re-authenticate existing bank (Update Mode): pass the existing access_token.
      Update Mode preserves your existing Item slot on Plaid's 10-Item Free Trial.
    """
    kwargs: dict[str, Any] = {
        "client_name": "Personal Finance Dashboard",
        "country_codes": ["US"],
        "language": "en",
        "user": {"client_user_id": user_id},
    }

    if access_token:
        # Update Mode: re-authenticate existing Item without consuming a new Item slot
        kwargs["access_token"] = access_token
    else:
        # Strictly read-only products (never requests transfer/payment write access)
        kwargs["products"] = products or ["transactions"]

    response = client.link.create_token(**kwargs)
    return response.link_token


def exchange_public_token(client, public_token: str) -> tuple[str, str]:
    """Exchange a public_token from Plaid Link for a permanent access_token."""
    response = client.item.exchange_public_token(public_token=public_token)
    return response.access_token, response.item_id


def sync_bank(
    client,
    label: str,
    access_token: str,
    item_id: str,
    full_resync: bool = False,
) -> dict[str, int]:
    """Sync balances and incremental transactions for one bank into SQLite."""
    db.init_db()
    db.upsert_item(item_id=item_id, label=label, env=get_plaid_env())

    # 1. Fetch latest balances and account metadata
    bal_res = client.accounts.get_balance(access_token=access_token)
    acct_count = db.upsert_accounts(item_id=item_id, accounts=bal_res.accounts)
    acct_types = {str(getattr(a, "type", "")).lower() for a in bal_res.accounts}
    has_investment_acct = "investment" in acct_types
    has_non_investment_acct = any(t != "investment" for t in acct_types)

    # 2. Incrementally sync bank/credit-card transactions (skip for investment-only brokerages)
    totals = {"accounts": acct_count, "added": 0, "modified": 0, "removed": 0, "holdings": 0}
    if has_non_investment_acct:
        if full_resync:
            db.reset_sync_cursors(item_id)
        cursor = db.get_sync_cursor(item_id) or ""
        has_more = True

        try:
            while has_more:
                req_kwargs: dict[str, Any] = {"access_token": access_token}
                if cursor:
                    req_kwargs["cursor"] = cursor
                sync_res = client.transactions.sync(**req_kwargs)

                batch_stats = db.apply_transaction_sync(
                    item_id=item_id,
                    added=sync_res.added,
                    modified=sync_res.modified,
                    removed=sync_res.removed,
                )
                totals["added"] += batch_stats["added"]
                totals["modified"] += batch_stats["modified"]
                totals["removed"] += batch_stats["removed"]

                cursor = sync_res.next_cursor
                has_more = bool(sync_res.has_more)

            if cursor:
                db.set_sync_cursor(item_id, cursor)
        except Exception as exc:
            if not has_investment_acct:
                raise
            print(f"  Note: transactions sync skipped for '{label}': {exc}")

    # 3. Sync investment holdings if this Item includes brokerage/retirement accounts
    if has_investment_acct:
        try:
            hold_res = client.investments.get_holdings(access_token=access_token)
            totals["holdings"] = db.replace_investment_holdings(
                item_id=item_id,
                holdings=hold_res.holdings,
                securities=hold_res.securities,
            )
        except Exception as exc:
            print(f"  Note: holdings sync skipped for '{label}': {exc}")

    return totals


def sync_all_banks(client=None, full_resync: bool = False) -> list[dict[str, Any]]:
    """Sync all saved banks that match the active PLAID_ENV."""
    if client is None:
        client = get_client()

    active_env = get_plaid_env()
    tokens = load_tokens()
    results: list[dict[str, Any]] = []

    for label, info in tokens.items():
        bank_env = info.get("env", "sandbox").lower()
        if bank_env != active_env:
            continue
        stats = sync_bank(
            client=client,
            label=label,
            access_token=info["access_token"],
            item_id=info["item_id"],
            full_resync=full_resync,
        )
        results.append({"bank": label, **stats})

    return results


def print_summary() -> None:
    """Print cash inflow, spending by category, and account balances from SQLite."""
    summary = db.get_category_and_inflow_summary()
    print("\n=== Cash Flow Summary (excluding internal transfers) ===")
    print(f"  Cash Inflow:    ${summary['total_inflow']:,.2f}")
    print(f"  Total Spending: ${summary['total_spend']:,.2f}")
    print(f"  Net Cash Flow:  ${summary['net_cash_flow']:,.2f}")

    print("\n=== Spending by Category ===")
    if not summary["categories"]:
        print("  No spending transactions synced yet.")
    else:
        for row in summary["categories"]:
            print(
                f"  - {row['category']:<28} "
                f"${row['total_spend']:>10,.2f}  ({row['tx_count']} txns)"
            )

    print("\n=== Account Balances ===")
    if not summary["accounts"]:
        print("  No accounts synced yet.")
    else:
        for acct in summary["accounts"]:
            curr = acct["current"] if acct["current"] is not None else 0.0
            avail = acct["available"]
            avail_str = f" (avail: ${avail:,.2f})" if avail is not None else ""
            print(
                f"  - [{acct['bank']}] {acct['name']} ({acct['subtype']}): "
                f"${curr:,.2f}{avail_str}"
            )


def pick_saved_bank() -> tuple[str, dict[str, str]] | None:
    """Prompt the user to pick one of the saved banks for the active environment."""
    active_env = get_plaid_env()
    tokens = {
        k: v for k, v in load_tokens().items() if v.get("env", "sandbox").lower() == active_env
    }
    if not tokens:
        print(f"No saved banks for '{active_env}' environment yet.")
        return None
    names = list(tokens.keys())
    print(f"\nSaved banks ({active_env}):")
    for idx, name in enumerate(names, start=1):
        print(f"  {idx}. {name}")
    choice = input("Select bank number: ").strip()
    if not choice.isdigit() or not (1 <= int(choice) <= len(names)):
        print("Invalid selection.")
        return None
    label = names[int(choice) - 1]
    return label, tokens[label]


def open_link_in_browser(link_token: str) -> None:
    url = LINK_HTML.as_uri() + "?" + urllib.parse.urlencode({"token": link_token})
    print(f"\nlink_token:\n{link_token}\n")
    print(f"Opening {LINK_HTML.name} in your browser...")
    webbrowser.open(url)


def main() -> None:
    parser = argparse.ArgumentParser(description="Plaid Personal Finance Sync CLI")
    parser.add_argument(
        "--sync",
        action="store_true",
        help="Sync all saved banks to finance.db and print a summary",
    )
    parser.add_argument(
        "--full-resync",
        action="store_true",
        help="Reset sync cursors and re-fetch all transactions (e.g. to backfill location)",
    )
    args = parser.parse_args()

    db.init_db()
    client = get_client()
    env_name = get_plaid_env()

    if args.sync or args.full_resync:
        mode = "Full re-sync" if args.full_resync else "Syncing"
        print(f"{mode} for all '{env_name}' banks into {db.DB_PATH.name}...")
        results = sync_all_banks(client, full_resync=args.full_resync)
        if not results:
            print(f"No saved banks found for '{env_name}'.")
            return
        for r in results:
            print(
                f"  [{r['bank']}] accounts={r['accounts']} "
                f"added={r['added']} modified={r['modified']} removed={r['removed']}"
            )
        print_summary()
        return

    print(f"Connected to Plaid ({env_name} environment). Database: {db.DB_PATH.name}")

    while True:
        print(
            "\nChoose an action:\n"
            "  1. Link a NEW bank / credit card (checking, savings, credit)\n"
            "  2. Link a NEW investment / brokerage account (read-only holdings)\n"
            "  3. Exchange public_token and save institution\n"
            "  4. Re-authenticate existing institution (Update Mode - keeps Trial slot)\n"
            "  5. Sync ALL saved institutions to SQLite\n"
            "  6. Sync ONE saved institution to SQLite\n"
            "  7. View Cash Inflow & Spending by Category summary\n"
            "  8. List saved institutions\n"
            "  9. Quit"
        )
        choice = input("> ").strip()

        try:
            if choice == "1":
                link_token = create_link_token(client, products=["transactions"])
                open_link_in_browser(link_token)
            elif choice == "2":
                link_token = create_link_token(client, products=["investments"])
                open_link_in_browser(link_token)
            elif choice == "3":
                public_token = input("Paste public_token: ").strip()
                label = input("Give this institution a nickname (e.g., chase, fidelity): ").strip()
                if not public_token or not label:
                    print("Both public_token and nickname are required.")
                    continue
                access_token, item_id = exchange_public_token(client, public_token)
                save_token(label, access_token, item_id)
                print(f"Saved '{label}' to {TOKENS_FILE.name} and registered in {db.DB_PATH.name}.")
                sync_now = input("Sync balances, transactions & holdings now? [Y/n]: ").strip().lower()
                if sync_now in ("", "y", "yes"):
                    stats = sync_bank(client, label, access_token, item_id)
                    print(
                        f"Synced '{label}': accounts={stats['accounts']} "
                        f"added={stats['added']} modified={stats['modified']} "
                        f"removed={stats['removed']} holdings={stats['holdings']}"
                    )
            elif choice == "4":
                picked = pick_saved_bank()
                if picked:
                    label, info = picked
                    link_token = create_link_token(client, access_token=info["access_token"])
                    print(f"Opening Update Mode for '{label}' (no new Trial slot used)...")
                    open_link_in_browser(link_token)
            elif choice == "5":
                results = sync_all_banks(client)
                if not results:
                    print(f"No saved institutions for '{env_name}'.")
                for r in results:
                    print(
                        f"  [{r['bank']}] accounts={r['accounts']} "
                        f"added={r['added']} modified={r['modified']} "
                        f"removed={r['removed']} holdings={r['holdings']}"
                    )
            elif choice == "6":
                picked = pick_saved_bank()
                if picked:
                    label, info = picked
                    stats = sync_bank(client, label, info["access_token"], info["item_id"])
                    print(
                        f"Synced '{label}': accounts={stats['accounts']} "
                        f"added={stats['added']} modified={stats['modified']} "
                        f"removed={stats['removed']} holdings={stats['holdings']}"
                    )
            elif choice == "7":
                print_summary()
            elif choice == "8":
                tokens = load_tokens()
                if not tokens:
                    print("No saved institutions yet.")
                else:
                    for name, info in tokens.items():
                        print(f"  - {name} (env: {info.get('env')}, item_id: {info.get('item_id')})")
            elif choice == "9":
                break
            else:
                print("Please enter a number from 1 to 9.")
        except Exception as exc:
            print(f"Plaid API error: {exc}")


if __name__ == "__main__":
    main()
