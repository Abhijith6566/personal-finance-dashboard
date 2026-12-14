"""
Plaid Starter CLI & Helper Module

Run interactively:
    python plaid_connect.py

Or import into a Python shell:
    >>> from plaid_connect import get_client, load_tokens
    >>> client = get_client()
"""

import json
import os
import sys
import urllib.parse
import webbrowser
from pathlib import Path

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
    secret = os.environ.get("PLAID_SECRET")
    env_name = os.environ.get("PLAID_ENV", "sandbox").strip().lower()

    if not client_id or not secret:
        print("Error: PLAID_CLIENT_ID and PLAID_SECRET must be set.")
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


def load_tokens() -> dict:
    """Load saved bank access tokens from tokens.json."""
    if not TOKENS_FILE.exists():
        return {}
    return json.loads(TOKENS_FILE.read_text(encoding="utf-8"))


def save_token(label: str, access_token: str, item_id: str) -> None:
    """Save a bank's access_token under a friendly label."""
    tokens = load_tokens()
    tokens[label] = {
        "access_token": access_token,
        "item_id": item_id,
        "env": os.environ.get("PLAID_ENV", "sandbox").strip().lower(),
    }
    TOKENS_FILE.write_text(json.dumps(tokens, indent=2), encoding="utf-8")


def create_link_token(client, user_id: str = "personal-user-1") -> str:
    """Create a Plaid link_token for connecting a bank account."""
    from plaid.model.country_code import CountryCode
    from plaid.model.link_token_create_request import LinkTokenCreateRequest
    from plaid.model.link_token_create_request_user import LinkTokenCreateRequestUser
    from plaid.model.products import Products

    request = LinkTokenCreateRequest(
        client_name="Personal Finance Python Script",
        country_codes=[CountryCode("US")],
        language="en",
        user=LinkTokenCreateRequestUser(client_user_id=user_id),
        products=[Products("transactions")],
    )
    response = client.link_token_create(request)
    return response["link_token"]


def exchange_public_token(client, public_token: str) -> tuple[str, str]:
    """Exchange a public_token from Plaid Link for a permanent access_token."""
    from plaid.model.item_public_token_exchange_request import (
        ItemPublicTokenExchangeRequest,
    )

    request = ItemPublicTokenExchangeRequest(public_token=public_token)
    response = client.item_public_token_exchange(request)
    return response["access_token"], response["item_id"]


def show_balances(client, access_token: str) -> None:
    """Fetch and print balances for all accounts under an access_token."""
    from plaid.model.accounts_balance_get_request import AccountsBalanceGetRequest

    response = client.accounts_balance_get(
        AccountsBalanceGetRequest(access_token=access_token)
    )
    for acct in response["accounts"]:
        bal = acct["balances"]
        avail = bal["available"]
        curr = bal["current"]
        currency = bal["iso_currency_code"] or "USD"
        print(
            f"  - {acct['name']} ({acct['subtype']}): "
            f"Available={avail} {currency} | Current={curr} {currency}"
        )


def show_recent_transactions(client, access_token: str, limit: int = 10) -> None:
    """Fetch and print recent transactions using transactions_sync."""
    from plaid.model.transactions_sync_request import TransactionsSyncRequest

    response = client.transactions_sync(
        TransactionsSyncRequest(access_token=access_token)
    )
    added = response["added"][:limit]
    if not added:
        print("  No transactions returned yet (Sandbox accounts can take a few seconds).")
        return
    for tx in added:
        print(f"  - {tx['date']} | {tx['name']} | {tx['amount']}")


def pick_saved_bank() -> tuple[str, str] | None:
    """Prompt the user to pick one of the saved banks."""
    tokens = load_tokens()
    if not tokens:
        print("No saved banks yet. Link a bank first (options 1 and 2).")
        return None
    names = list(tokens.keys())
    print("\nSaved banks:")
    for idx, name in enumerate(names, start=1):
        print(f"  {idx}. {name} ({tokens[name].get('env', 'unknown')})")
    choice = input("Select bank number: ").strip()
    if not choice.isdigit() or not (1 <= int(choice) <= len(names)):
        print("Invalid selection.")
        return None
    label = names[int(choice) - 1]
    return label, tokens[label]["access_token"]


def main() -> None:
    client = get_client()
    env_name = os.environ.get("PLAID_ENV", "sandbox").strip().lower()
    print(f"Connected to Plaid ({env_name} environment).")

    while True:
        print(
            "\nChoose an action:\n"
            "  1. Create link_token and open Plaid Link in browser\n"
            "  2. Exchange public_token and save bank\n"
            "  3. Check account balances\n"
            "  4. View recent transactions\n"
            "  5. List saved banks\n"
            "  6. Quit"
        )
        choice = input("> ").strip()

        try:
            if choice == "1":
                link_token = create_link_token(client)
                print(f"\nlink_token:\n{link_token}\n")
                url = LINK_HTML.as_uri() + "?" + urllib.parse.urlencode({"token": link_token})
                print(f"Opening {LINK_HTML.name} in your browser...")
                webbrowser.open(url)
            elif choice == "2":
                public_token = input("Paste public_token: ").strip()
                label = input("Give this bank a nickname (e.g., chase, sandbox-bank): ").strip()
                if not public_token or not label:
                    print("Both public_token and nickname are required.")
                    continue
                access_token, item_id = exchange_public_token(client, public_token)
                save_token(label, access_token, item_id)
                print(f"Saved '{label}' to {TOKENS_FILE.name}.")
            elif choice == "3":
                picked = pick_saved_bank()
                if picked:
                    label, access_token = picked
                    print(f"\nBalances for {label}:")
                    show_balances(client, access_token)
            elif choice == "4":
                picked = pick_saved_bank()
                if picked:
                    label, access_token = picked
                    print(f"\nRecent transactions for {label}:")
                    show_recent_transactions(client, access_token)
            elif choice == "5":
                tokens = load_tokens()
                if not tokens:
                    print("No saved banks yet.")
                else:
                    for name, info in tokens.items():
                        print(f"  - {name} (env: {info.get('env')}, item_id: {info.get('item_id')})")
            elif choice == "6":
                break
            else:
                print("Please enter a number from 1 to 6.")
        except Exception as exc:
            print(f"Plaid API error: {exc}")


if __name__ == "__main__":
    main()
