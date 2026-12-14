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
        import plaid
        from plaid.api import plaid_api
    except ImportError:
        print("Error: plaid-python is not installed.")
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
        "sandbox": plaid.Environment.Sandbox,
        "production": plaid.Environment.Production,
    }
    if env_name not in env_map:
        print(f"Error: Unsupported PLAID_ENV '{env_name}'. Use 'sandbox' or 'production'.")
        sys.exit(1)

    configuration = plaid.Configuration(
        host=env_map[env_name],
        api_key={"clientId": client_id, "secret": secret},
    )
    return plaid_api.PlaidApi(plaid.ApiClient(configuration))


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
) -> str:
    """
    Create a read-only Plaid link_token.

    - New bank: pass access_token=None (requests read-only 'transactions' product).
    - Re-authenticate existing bank (Update Mode): pass the existing access_token.
      Update Mode preserves your existing Item slot on Plaid's 10-Item Free Trial.
    """
    from plaid.model.country_code import CountryCode
    from plaid.model.link_token_create_request import LinkTokenCreateRequest
    from plaid.model.link_token_create_request_user import LinkTokenCreateRequestUser
    from plaid.model.products import Products

    kwargs: dict[str, Any] = {
        "client_name": "Personal Finance Dashboard",
        "country_codes": [CountryCode("US")],
        "language": "en",
        "user": LinkTokenCreateRequestUser(client_user_id=user_id),
    }

    if access_token:
        # Update Mode: re-authenticate existing Item without consuming a new Item slot
        kwargs["access_token"] = access_token
    else:
        # Read-only transactions product (never requests transfer/payment write access)
        kwargs["products"] = [Products("transactions")]

    response = client.link_token_create(LinkTokenCreateRequest(**kwargs))
    return response["link_token"]


def exchange_public_token(client, public_token: str) -> tuple[str, str]:
    """Exchange a public_token from Plaid Link for a permanent access_token."""
    from plaid.model.item_public_token_exchange_request import (
        ItemPublicTokenExchangeRequest,
    )

    request = ItemPublicTokenExchangeRequest(public_token=public_token)
    response = client.item_public_token_exchange(request)
    return response["access_token"], response["item_id"]


def sync_bank(
    client,
    label: str,
    access_token: str,
    item_id: str,
) -> dict[str, int]:
    """Sync balances and incremental transactions for one bank into SQLite."""
    from plaid.model.accounts_balance_get_request import AccountsBalanceGetRequest
    from plaid.model.transactions_sync_request import TransactionsSyncRequest

    db.init_db()
    db.upsert_item(item_id=item_id, label=label, env=get_plaid_env())

    # 1. Fetch latest balances and account metadata
    bal_res = client.accounts_balance_get(
        AccountsBalanceGetRequest(access_token=access_token)
    )
    acct_count = db.upsert_accounts(item_id=item_id, accounts=bal_res["accounts"])

    # 2. Incrementally sync transactions using saved cursor
    cursor = db.get_sync_cursor(item_id) or ""
    totals = {"accounts": acct_count, "added": 0, "modified": 0, "removed": 0}
    has_more = True

    while has_more:
        req_kwargs: dict[str, Any] = {"access_token": access_token}
        if cursor:
            req_kwargs["cursor"] = cursor
        sync_res = client.transactions_sync(TransactionsSyncRequest(**req_kwargs))

        batch_stats = db.apply_transaction_sync(
            item_id=item_id,
            added=sync_res["added"],
            modified=sync_res["modified"],
            removed=sync_res["removed"],
        )
        totals["added"] += batch_stats["added"]
        totals["modified"] += batch_stats["modified"]
        totals["removed"] += batch_stats["removed"]

        cursor = sync_res["next_cursor"]
        has_more = bool(sync_res["has_more"])

    if cursor:
        db.set_sync_cursor(item_id, cursor)

    return totals


def sync_all_banks(client=None) -> list[dict[str, Any]]:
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
    args = parser.parse_args()

    db.init_db()
    client = get_client()
    env_name = get_plaid_env()

    if args.sync:
        print(f"Syncing all '{env_name}' banks into {db.DB_PATH.name}...")
        results = sync_all_banks(client)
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
            "  1. Link a NEW bank (create link_token & open Plaid Link)\n"
            "  2. Exchange public_token and save bank\n"
            "  3. Re-authenticate existing bank (Update Mode - keeps Trial slot)\n"
            "  4. Sync ALL saved banks to SQLite\n"
            "  5. Sync ONE saved bank to SQLite\n"
            "  6. View Cash Inflow & Spending by Category summary\n"
            "  7. List saved banks\n"
            "  8. Quit"
        )
        choice = input("> ").strip()

        try:
            if choice == "1":
                link_token = create_link_token(client)
                open_link_in_browser(link_token)
            elif choice == "2":
                public_token = input("Paste public_token: ").strip()
                label = input("Give this bank a nickname (e.g., chase, sandbox-bank): ").strip()
                if not public_token or not label:
                    print("Both public_token and nickname are required.")
                    continue
                access_token, item_id = exchange_public_token(client, public_token)
                save_token(label, access_token, item_id)
                print(f"Saved '{label}' to {TOKENS_FILE.name} and registered in {db.DB_PATH.name}.")
                sync_now = input("Sync balances & transactions now? [Y/n]: ").strip().lower()
                if sync_now in ("", "y", "yes"):
                    stats = sync_bank(client, label, access_token, item_id)
                    print(
                        f"Synced '{label}': accounts={stats['accounts']} "
                        f"added={stats['added']} modified={stats['modified']} removed={stats['removed']}"
                    )
            elif choice == "3":
                picked = pick_saved_bank()
                if picked:
                    label, info = picked
                    link_token = create_link_token(client, access_token=info["access_token"])
                    print(f"Opening Update Mode for '{label}' (no new Trial slot used)...")
                    open_link_in_browser(link_token)
            elif choice == "4":
                results = sync_all_banks(client)
                if not results:
                    print(f"No saved banks for '{env_name}'.")
                for r in results:
                    print(
                        f"  [{r['bank']}] accounts={r['accounts']} "
                        f"added={r['added']} modified={r['modified']} removed={r['removed']}"
                    )
            elif choice == "5":
                picked = pick_saved_bank()
                if picked:
                    label, info = picked
                    stats = sync_bank(client, label, info["access_token"], info["item_id"])
                    print(
                        f"Synced '{label}': accounts={stats['accounts']} "
                        f"added={stats['added']} modified={stats['modified']} removed={stats['removed']}"
                    )
            elif choice == "6":
                print_summary()
            elif choice == "7":
                tokens = load_tokens()
                if not tokens:
                    print("No saved banks yet.")
                else:
                    for name, info in tokens.items():
                        print(f"  - {name} (env: {info.get('env')}, item_id: {info.get('item_id')})")
            elif choice == "8":
                break
            else:
                print("Please enter a number from 1 to 8.")
        except Exception as exc:
            print(f"Plaid API error: {exc}")


if __name__ == "__main__":
    main()
