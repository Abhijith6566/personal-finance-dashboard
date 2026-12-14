# Personal Finance Dashboard (Plaid + SQLite + Streamlit)

A local, read-only personal finance tracker that syncs credit card spending, checking/savings cash inflows, and account balances from Plaid into a local SQLite database (`finance.db`) and visualizes them with Streamlit.

## Security & Read-Only Design
- Requests only Plaid's read-only **`transactions`** product (never `transfer` or `payment_initiation`).
- Secrets (`.env`, `tokens.json`) and local financial data (`finance.db`) are gitignored and never pushed to GitHub.
- Supports **Plaid Link Update Mode** so re-authenticating an expired bank connection never uses up another slot on Plaid's 10-Item Free Trial.

## Setup

1. Open PowerShell in this folder and install dependencies:
   ```powershell
   cd C:\Users\asibh\personal-finance-dashboard
   python -m pip install -r requirements.txt
   ```

2. Copy `.env.example` to `.env` and add your keys from [dashboard.plaid.com/developers/keys](https://dashboard.plaid.com/developers/keys):
   ```powershell
   Copy-Item .env.example .env
   ```
   - Start with `PLAID_ENV=sandbox` and your **Sandbox** secret (`user_good` / `pass_good`) to test without using any of your 10 live Trial slots.
   - Switch to `PLAID_ENV=production` and your **Production** secret when ready to link real banks.

3. Link a bank and sync to SQLite:
   ```powershell
   python plaid_connect.py
   ```
   - Choose **1** to open Plaid Link in your browser and sign in.
   - Choose **2** to paste the `public_token`, name the bank, and sync balances & transactions to `finance.db`.
   - For quick future syncs, run:
     ```powershell
     python plaid_connect.py --sync
     ```

4. Launch the Streamlit dashboard:
   ```powershell
   streamlit run dashboard.py
   ```
