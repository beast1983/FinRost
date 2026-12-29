# AGENTS.md

FinRost (ФинРост) — a Russian-language desktop app for personal investment accounting (accounts, assets, transactions, monthly portfolio snapshots, analytics). Python 3.10+, PySide6 (Qt Widgets) GUI, SQLite storage, matplotlib charts. The tkinter→PySide6 migration (v0.3.0) is complete: do not write tkinter/ttkbootstrap code (tkinter is excluded from the PyInstaller build), but expect docstrings to reference tk analogies («как в tk», «winfo_exists») — that is historical context, not current code.

## Commands

- Run: `pip install -r requirements.txt`, then `python main.py` from the repo root — imports are flat top-level modules, so the working directory matters.
- There are no tests, linters, typecheckers, or CI. Verify changes with `python -m py_compile <file>.py` (or importing the module), then launch the app. For DB schema work, test on a copy of `investments.db`: point the app at it via «Настройки → Хранилище» or the `db_path` in `app_config.json` (the path is read at startup by `bootstrap_db()`). `init_schema()` also auto-creates `investments.db.backup_*` before applying migrations.
- Build the Windows executable: `pyinstaller FinRost.spec` (onedir, windowed) → `dist/FinRost/`. The spec is gitignored but lives in the working tree; any new runtime data files must be added to its `datas` (see `themes/`).

## Layout

- Flat single package: every module sits at the repo root. `main.py` is the entrypoint; `MainWindow` (in `main.py`) is the controller object passed to every view.
- Each `*_view.py` is one tab built as `ViewClass(content_frame, controller=app)`. Tabs are destroyed and recreated on every menu switch (`clear_content()`), so views must not assume they persist.
- `database.py` — all SQLite queries; `db_schema.py` — schema creation + migrations; `app_config.py` — reads/writes `app_config.json` (db path, theme, selected account).
- `performance.py` — pure-Python TWR/XIRR math; `api_client.py` — ЦБ РФ + MOEX ISS HTTP; `quik_import.py` — QUIK XLSX import.
- `snapshot_guard.py` — monthly snapshot save flow and the second «Обновить цены» path (progress dialog), used by «Обзор» and «Срезы». Price refresh therefore exists in TWO places: `_PriceFetchWorker` (assets_view, the button) and `_SnapshotPriceWorker` (snapshot_guard) — features added to the refresh cycle must usually go into both.
- `ui_kit.py` — shared widget kit (Card, make_button, read-only TableModel, make_table, MutedLabel); `ui_theme_qt.py` + `themes/` — QSS theming (light/dark), applied in `main()` before the window is created. Build views from ui_kit helpers, not raw Qt widgets.
- `www/` — local, gitignored planning docs: feature plans with «Прогресс» checklists live there (e.g. `www/OFZ.md`), progress is tracked in those files, not in commits.

## Qt conventions

- Network requests and long writes run in a QThread worker; results reach the UI only via signals; no direct UI calls from the worker thread. Keep a worker reference on the view (e.g. `self._refresh_worker`) so it isn't garbage-collected mid-run. Copy the `_PriceFetchWorker` pattern in `assets_view.py` (the code calls this «этап 4»).

## Database

- Schema changes require three steps: bump `CURRENT_DB_VERSION` in `db_schema.py`, add to `_create_all_tables`, and append an incremental `if current < N:` block in `_apply_migrations`. Never rewrite existing migration blocks. For brand-new tables, `_create_all_tables` (CREATE IF NOT EXISTS, runs before migrations) already creates them on old DBs — the `if current < N:` block then only bumps the version.
- WAL mode is set once at startup in `init_schema()`. Do NOT re-add `PRAGMA journal_mode=WAL` to `database.get_connection()` — it bypasses busy_timeout and causes "database is locked" when background threads write.
- Writes performed from background QThreads must serialize against the UI thread through the global `_write_lock` in `database.py`: use the `db_write()` context manager for multi-step writes, or acquire `_write_lock` directly for single writes (see `update_asset_price`, `upsert_rate_history`). Plain UI-thread writes don't need it.

## Conventions & gotchas

- Code comments, docstrings, UI strings, and git commit messages are in Russian. Match the existing language and style.
- `version.py` holds APP_NAME/APP_VERSION; release commits are typically `vX.Y.Z <описание>` (e.g. `v0.3.1 Добавлена вкладка Обзор…`).
- Gitignored on purpose: `app_config.json`, `*.db`, `investments.db.backup_*`, `*.spec`, `build/`, `dist/`, `www/` (personal data, build artifacts, local docs). The local `app_config.json` contains machine-specific absolute paths — don't commit it or rely on its values.
- `truststore` must stay in requirements.txt and as a `hiddenimport` in `FinRost.spec` — it fixes SSL for the MOEX API; `inject_into_ssl()` in `api_client.py` must run before `requests` is imported.
- CSV imports (assets/incomes/tickers) use `;` separators, comma as decimal point, UTF-8 (BOM preferred); formats and samples in `examples/README.md`.
