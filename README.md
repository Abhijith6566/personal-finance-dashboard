# Plaid Python Starter

A minimal local setup for connecting Python to your Plaid developer account and linking bank accounts via Plaid Link.

## Setup

1. Open PowerShell in this folder and install the Plaid SDK:
   ```powershell
   cd C:\Users\asibh\personal-finance-dashboard
   python -m pip install -r requirements.txt
   ```

2. Copy `.env.example` to `.env` and add your keys from [dashboard.plaid.com/developers/keys](https://dashboard.plaid.com/developers/keys):
   ```powershell
   Copy-Item .env.example .env
   ```
   - Start with `PLAID_ENV=sandbox` and your **Sandbox** secret to test with fake banks (`user_good` / `pass_good`).
   - Switch to `PLAID_ENV=production` and your **Production** secret when you're ready to link real personal banks (requires Limited Production or Production access).

3. Run the interactive helper:
   ```powershell
   python plaid_connect.py
   ```
   - Choose **1** to generate a `link_token` and open `link.html` in your browser.
   - Sign in to your bank in Plaid Link and copy the `public_token`.
   - Choose **2** to exchange the `public_token` for a reusable `access_token` (saved locally in `tokens.json`).
   - Choose **3** or **4** to check balances or recent transactions.

## Using from an Interactive Python Shell

You can also import the helper directly inside `python`:

```python
from plaid_connect import get_client, load_tokens, show_balances

client = get_client()
tokens = load_tokens()
show_balances(client, tokens["sandbox-bank"]["access_token"])
```
