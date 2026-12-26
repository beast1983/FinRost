# AGENTS.md

FinRost (ФинРост) — a Russian-language desktop app for personal investment accounting (deposit accounts, assets, transactions, portfolio analytics). Python 3.10+, tkinter + ttkbootstrap GUI, SQLite storage, matplotlib charts.

## Commands

- Run: `pip install -r requirements.txt`, then `python main.py` from the repo root — imports are flat top-level modules, so the working directory matters.
- There are no tests, linters, typecheckers, or CI. Verify changes with `python -m py_compile <file>.py` (or importing the module), then launch the app.
- Build the Windows executable: `pyinstaller FinRost.spec` (onedir, windowed) → `dist/FinRost/`. The spec file is gitignored but lives in the working tree.

## Layout

- Flat single package: every module sits at the repo root. `main.py` is the entrypoint; `InvestmentApp` is the controller object passed to every view.
- `database.py` — all SQLite queries; `db_schema.py` — schema creation + migrations; `app_config.py` — reads/writes `app_config.json`.
- Each `*_view.py` is one tab class built as `ViewClass(content_frame, controller=app)`. Tabs are destroyed and recreated on every menu switch (`clear_content()`), so views must not assume they persist.
- `performance.py` — pure-Python TWR/XIRR math; `api_client.py` — ЦБ РФ + MOEX HTTP APIs; `quik_import.py` — QUIK XLSX import.

## Database

- Schema changes require three steps: bump `CURRENT_DB_VERSION` in `db_schema.py`, add to `_create_all_tables`, and append an incremental `if current < N:` ALTER block in `_apply_migrations`. Never rewrite existing migration blocks.
- WAL mode is set once at startup in `init_schema()`. Do NOT re-add `PRAGMA journal_mode=WAL` to `database.get_connection()` — it bypasses busy_timeout and causes "database is locked" when background threads write.
- All writes go through the `db_write()` context manager in `database.py` (global lock serializing the UI thread against background price-update threads).

## Conventions & gotchas

- Code comments, docstrings, UI strings, and git commit messages are in Russian. Match the existing language and style.
- `version.py` holds APP_NAME/APP_VERSION; release commits are typically `vX.Y.Z <описание>`.
- Gitignored on purpose: `app_config.json`, `*.db`, `*.spec`, `build/`, `dist/` (personal data and artifacts). The local `app_config.json` contains machine-specific absolute paths — don't commit it or rely on its values.
- `truststore` must stay in requirements.txt and as a `hiddenimport` in `FinRost.spec` — it fixes SSL for the MOEX API (added in v0.2.7).
- CSV imports (assets/incomes/tickers) use `;` separators, comma as decimal point, UTF-8 (BOM preferred); formats and samples in `examples/README.md`.