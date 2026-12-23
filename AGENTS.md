---
description: Project privacy and configuration rules for personal-finance-dashboard
---

# Project Rules: Personal Finance Dashboard

## Privacy & Public Repository Policy (Always Enforced)

This repository is **public** on GitHub. Never put personal or financial information into any tracked file, branch, or Git commit message.

1. **Always use gitignored local configuration & storage for personal data:**
   - **Secrets, owner display names, and employer/payroll keywords:** store only in `.env` (gitignored).
   - **Monthly budget min/max dollar amounts, personal merchant rules, category overrides, savings goals, excluded accounts, and financial data:** store only in `finance.db` (gitignored).
   - **Any other personal config:** store only in files matching `personal_*.json` or `*.local.*` (gitignored).
   - **Plaid access tokens:** store only in `tokens.json` (gitignored).

2. **Keep all tracked code and examples 100% generic:**
   - Default owner fallbacks in code and `.env.example` must remain generic (e.g., `Primary`, `Partner`).
   - Default budget amounts in `db.py` (`DEFAULT_MONTHLY_BUDGETS`) must remain `$0.0` placeholders.
   - Never hardcode personal names, partner names, employer names, account masks, bank nicknames, or personal merchant overrides into tracked Python files.
   - Do not use Git branches to hide personal data (branches in a public GitHub repo are also public).

3. **Pre-commit / Pre-push Check:**
   - Before every `git commit` and `git push`, confirm that staged diffs and commit messages contain no secrets, personal names, employer names, account numbers/masks, or personal dollar amounts.
