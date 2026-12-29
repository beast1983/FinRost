import os
import sqlite3
from datetime import datetime

from database import get_connection, get_db_path

# Текущая версия схемы базы данных
CURRENT_DB_VERSION = 9


def init_schema():
    """Инициализация и миграция схемы БД до CURRENT_DB_VERSION.

    Первый запуск (нет таблицы db_version): полное создание всех таблиц
    сразу на актуальной версии. Миграции не выполняются — они не нужны.

    Существующая БД с актуальной версией: ранний возврат, ничего не делается
    (обычный путь — база почти всегда уже есть и актуальна).

    Существующая БД со старой версией: перед миграциями гарантируется наличие
    всех таблиц (CREATE IF NOT EXISTS), затем применяются инкрементальные
    ALTER-миграции.
    """
    conn = get_connection()
    # WAL устанавливается один раз при старте приложения. В get_connection()
    # этот PRAGMA намеренно убран — повторная установка на каждом подключении
    # не подчиняется busy_timeout и вызывает "database is locked".
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.OperationalError:
        pass
    cursor = conn.cursor()

    # Наличие db_version — индикатор существующей БД
    cursor.execute("""
        SELECT name FROM sqlite_master
        WHERE type='table' AND name='db_version'
    """)
    if not cursor.fetchone():
        # ─── Первый запуск: полное создание схемы ───
        _create_all_tables(cursor)
        cursor.execute("CREATE TABLE db_version (version INTEGER)")
        cursor.execute("INSERT INTO db_version VALUES (?)", (CURRENT_DB_VERSION,))
        conn.commit()
        conn.close()
        print(f"[init_schema] БД создана на версии {CURRENT_DB_VERSION}")
        return

    # ─── Существующая БД ───
    cursor.execute("SELECT version FROM db_version LIMIT 1")
    row = cursor.fetchone()
    if row is None:
        # db_version пуста — инициализируем на текущей без миграций
        cursor.execute("INSERT INTO db_version VALUES (?)", (CURRENT_DB_VERSION,))
        conn.commit()
        conn.close()
        print(f"[init_schema] Версия БД инициализирована на {CURRENT_DB_VERSION}")
        return

    current = row["version"]
    if current >= CURRENT_DB_VERSION:
        conn.close()
        print(f"[init_schema] Версия БД актуальна: {current}")
        return

    print(f"[init_schema] Текущая версия БД: {current}, целевая: {CURRENT_DB_VERSION}")

    # Перед миграцией — автоматическая резервная копия файла БД (страховка
    # на случай ошибки миграции). Неудача копирования миграцию не блокирует:
    # в лог выводится предупреждение.
    backup_path = _backup_database()
    if backup_path:
        print(f"[init_schema] Резервная копия БД создана: {backup_path}")

    # Перед миграциями убедиться, что все таблицы существуют
    # (на пути обновления старой БД некоторые таблицы могли отсутствовать)
    _create_all_tables(cursor)
    conn.commit()

    _apply_migrations(cursor, current)
    conn.commit()
    conn.close()
    print(f"[init_schema] Миграции завершены. Версия: {CURRENT_DB_VERSION}")


def _backup_database():
    """Создать резервную копию файла БД перед миграцией (страховка на случай ошибки).

    Копия через sqlite3 backup (Connection.backup): надёжна и в WAL-режиме —
    в отличие от простого копирования файла, не теряет данные из -wal.
    Файл кладётся рядом с базой: <имя>.backup_ГГГГММДД_ЧЧММСС.
    Возвращает путь к копии либо None, если копия не удалась.
    """
    try:
        db_path = get_db_path()
        if not db_path or not os.path.exists(db_path):
            return None
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_path = f"{db_path}.backup_{ts}"
        src = sqlite3.connect(db_path)
        try:
            dst = sqlite3.connect(backup_path)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        return backup_path
    except Exception as exc:
        print(f"[init_schema] Внимание: резервную копию БД создать не удалось: {exc}")
        return None


def _create_all_tables(cursor):
    """Создать все таблицы схемы (CREATE IF NOT EXISTS).

    Используется как при первом запуске, так и перед миграциями старой БД —
    гарантирует наличие всех таблиц. Идемпотентно.
    """
    # ─── 0. Таблица валют ───
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS currencies (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL
        )
    """)
    # Сидирование
    currencies = [
        (1, 'RUB', 'Российский рубль'),
        (2, 'USD', 'Доллар США'),
        (3, 'EUR', 'Евро'),
        (4, 'CNY', 'Китайский юань'),
    ]
    for c in currencies:
        cursor.execute(
            "INSERT OR IGNORE INTO currencies (id, code, name) VALUES (?, ?, ?)", c
        )

    # ─── 1. Таблица счетов ───
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            account_number TEXT DEFAULT '',
            broker_type TEXT NOT NULL DEFAULT 'stock',
            active INTEGER NOT NULL DEFAULT 1,
            currency_id INTEGER NOT NULL DEFAULT 1,
            balance REAL NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            FOREIGN KEY (currency_id) REFERENCES currencies(id)
        )
    """)

    # ─── 2. Таблица активов ───
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS assets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ticker TEXT NOT NULL,
            name TEXT DEFAULT '',
            asset_type TEXT NOT NULL,
            quantity REAL NOT NULL,
            avg_price REAL NOT NULL,
            current_price REAL DEFAULT 0,
            last_update TEXT,
            broker_id INTEGER,
            purchase_date TEXT NOT NULL,
            created_at TEXT NOT NULL,
            currency_id INTEGER NOT NULL DEFAULT 1,
            face_value REAL DEFAULT 1000,
            lot_size INTEGER DEFAULT 1,
            lot_value REAL DEFAULT 1000,
            coupon_percent REAL,
            aci_value REAL,
            current_ytm REAL,
            matdate TEXT,
            FOREIGN KEY (broker_id) REFERENCES accounts(id),
            FOREIGN KEY (currency_id) REFERENCES currencies(id)
        )
    """)

    # ─── 0b. Реестр тикеров ───
    # Колонки asset_type/lot_size/currency соответствуют состоянию после
    # миграции до версии 3 — на свежей базе они должны быть сразу
    # (существующие БД не затрагиваются: CREATE IF NOT EXISTS).
    # lot_size REAL: для облигаций здесь хранится номинал (может быть дробным)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS ticker_names (
            ticker TEXT PRIMARY KEY,
            name TEXT NOT NULL DEFAULT '',
            asset_type TEXT NOT NULL DEFAULT '',
            lot_size REAL NOT NULL DEFAULT 1,
            currency TEXT NOT NULL DEFAULT '',
            disabled INTEGER NOT NULL DEFAULT 0
        )
    """)
    # Миграция: заполнить из существующих активов
    try:
        cursor.execute("""
            INSERT OR IGNORE INTO ticker_names (ticker, name)
            SELECT ticker, name FROM assets
            WHERE ticker != '' AND name IS NOT NULL AND name != ''
        """)
    except Exception:
        pass

    # ─── 3. Таблица покупок (лог каждой докупки) ───
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS buys (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            asset_id INTEGER,
            ticker TEXT NOT NULL,
            quantity REAL NOT NULL,
            price REAL NOT NULL,
            currency_id INTEGER NOT NULL DEFAULT 1,
            broker_id INTEGER,
            buy_date TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (asset_id) REFERENCES assets(id),
            FOREIGN KEY (broker_id) REFERENCES accounts(id),
            FOREIGN KEY (currency_id) REFERENCES currencies(id)
        )
    """)

    # ─── 4. Таблица настроек ───
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            setting_key TEXT PRIMARY KEY,
            setting_value TEXT NOT NULL,
            updated_at TEXT
        )
    """)

    # ─── 5. Таблица истории портфеля (глобальный срез) ───
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS portfolio_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL,
            total_value REAL NOT NULL,
            created_at TEXT NOT NULL
        )
    """)

    # ─── 6. Таблица срезов портфеля (по счёту, 1 запись в счёт за месяц) ───
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL,
            account_id INTEGER NOT NULL,
            balance_rub REAL DEFAULT 0,
            assets_value_rub REAL DEFAULT 0,
            portfolio_total_rub REAL DEFAULT 0,
            deposits REAL DEFAULT 0,
            withdrawals REAL DEFAULT 0,
            dividends REAL DEFAULT 0,
            coupons REAL DEFAULT 0,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (account_id) REFERENCES accounts(id)
        )
    """)

    cursor.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_snapshots_month_account
        ON snapshots (strftime('%Y-%m', date), account_id)
    """)

    # ─── 7. Таблица транзакций ───
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL,
            tx_type TEXT NOT NULL,
            account_id INTEGER,
            ticker TEXT DEFAULT '',
            amount REAL NOT NULL,
            currency_id INTEGER NOT NULL DEFAULT 1,
            notes TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            asset_id INTEGER,
            qty REAL,
            price REAL,
            profit REAL,
            FOREIGN KEY (account_id) REFERENCES accounts(id),
            FOREIGN KEY (asset_id) REFERENCES assets(id),
            FOREIGN KEY (currency_id) REFERENCES currencies(id)
        )
    """)

    # ─── 8. Таблица деталей среза ───
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS snapshot_assets (
            snapshot_id INTEGER NOT NULL,
            asset_id INTEGER,
            ticker TEXT NOT NULL,
            name TEXT DEFAULT '',
            asset_type TEXT DEFAULT '',
            quantity REAL NOT NULL,
            avg_price REAL NOT NULL,
            current_price REAL NOT NULL,
            currency_id INTEGER NOT NULL DEFAULT 1,
            fx_rate REAL DEFAULT 1,
            value_rub REAL NOT NULL,
            FOREIGN KEY (snapshot_id) REFERENCES snapshots(id) ON DELETE CASCADE,
            FOREIGN KEY (asset_id) REFERENCES assets(id),
            FOREIGN KEY (currency_id) REFERENCES currencies(id)
        )
    """)

    # ─── 9. История курсов валют (1 запись на валюту и месяц) ───
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS currency_rate_history (
            currency TEXT NOT NULL,
            month TEXT NOT NULL,
            rate REAL NOT NULL,
            updated_at TEXT,
            PRIMARY KEY (currency, month)
        )
    """)

    # ─── 10. Эталонная корзина ОФЗ (корзина и история YTM) ───
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS ofz_basket (
            target_term INTEGER PRIMARY KEY,     -- целевой срок, лет: 1 / 3 / 5 / 10
            secid TEXT NOT NULL,                 -- тикер ОФЗ (SU…, доска TQOB)
            name TEXT NOT NULL DEFAULT '',       -- SHORTNAME («ОФЗ 26238») — для лога и части 2
            matdate TEXT NOT NULL,               -- дата погашения 'YYYY-MM-DD'
            current_ytm REAL,                    -- последний известный YTM, % (кэш)
            ytm_updated TEXT                     -- 'YYYY-MM-DD HH:MM' обновления YTM
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS ofz_ytm_history (
            target_term INTEGER NOT NULL,        -- целевой срок, лет
            month TEXT NOT NULL,                 -- 'YYYY-MM' — точка месяца, как у валют
            secid TEXT NOT NULL,                 -- бумага, давшая точку (корзина могла пересобраться)
            ytm REAL NOT NULL,
            updated_at TEXT,
            PRIMARY KEY (target_term, month)
        )
    """)


def _apply_migrations(cursor, current):
    """Применить инкрементальные миграции до CURRENT_DB_VERSION.

    current — текущая версия схемы в БД. Каждая ступень обновляет db_version.
    """
    if current < 2:
        cursor.execute("ALTER TABLE assets ADD COLUMN face_value REAL DEFAULT 1000")
        cursor.execute("ALTER TABLE assets ADD COLUMN lot_size INTEGER DEFAULT 1")
        cursor.execute("ALTER TABLE assets ADD COLUMN lot_value REAL DEFAULT 1000")
        cursor.execute("ALTER TABLE assets ADD COLUMN list_level INTEGER")
        cursor.execute("ALTER TABLE assets ADD COLUMN coupon_percent REAL")
        cursor.execute("UPDATE db_version SET version = 2")
        current = 2
        print("[init_schema] Применена миграция до версии 2")

    if current < 3:
        cursor.execute("ALTER TABLE ticker_names ADD COLUMN asset_type TEXT NOT NULL DEFAULT ''")
        cursor.execute("ALTER TABLE ticker_names ADD COLUMN lot_size INTEGER NOT NULL DEFAULT 1")
        cursor.execute("ALTER TABLE ticker_names ADD COLUMN currency TEXT NOT NULL DEFAULT ''")

        # Сидирование: тип и лотность из assets
        cursor.execute("""
            UPDATE ticker_names
            SET asset_type = (SELECT a.asset_type FROM assets a
                              WHERE a.ticker = ticker_names.ticker LIMIT 1)
            WHERE asset_type = ''
              AND EXISTS (SELECT 1 FROM assets a WHERE a.ticker = ticker_names.ticker)
        """)
        cursor.execute("""
            UPDATE ticker_names
            SET lot_size = (SELECT a.lot_size FROM assets a
                            WHERE a.ticker = ticker_names.ticker
                              AND a.lot_size IS NOT NULL AND a.lot_size > 0 LIMIT 1)
            WHERE lot_size = 1
              AND EXISTS (SELECT 1 FROM assets a WHERE a.ticker = ticker_names.ticker
                           AND a.lot_size IS NOT NULL AND a.lot_size > 0)
        """)

        # Сидирование: валюта из assets.currency_id → currencies.code
        cursor.execute("""
            UPDATE ticker_names
            SET currency = (SELECT c.code FROM assets a
                            JOIN currencies c ON a.currency_id = c.id
                            WHERE a.ticker = ticker_names.ticker LIMIT 1)
            WHERE currency = ''
              AND EXISTS (SELECT 1 FROM assets a WHERE a.ticker = ticker_names.ticker)
        """)

        cursor.execute("UPDATE db_version SET version = 3")
        current = 3
        print("[init_schema] Применена миграция до версии 3")

    if current < 4:
        # Таблица истории курсов валют уже создана в _create_all_tables.
        # Сидирование: перенести текущие курсы из settings как точку текущего месяца.
        try:
            cursor.execute("""
                INSERT OR IGNORE INTO currency_rate_history (currency, month, rate, updated_at)
                SELECT 'USD', strftime('%Y-%m', 'now'), CAST(setting_value AS REAL), strftime('%Y-%m-%d', 'now')
                FROM settings WHERE setting_key = 'usd_rub_rate'
            """)
            cursor.execute("""
                INSERT OR IGNORE INTO currency_rate_history (currency, month, rate, updated_at)
                SELECT 'EUR', strftime('%Y-%m', 'now'), CAST(setting_value AS REAL), strftime('%Y-%m-%d', 'now')
                FROM settings WHERE setting_key = 'eur_rub_rate'
            """)
            cursor.execute("""
                INSERT OR IGNORE INTO currency_rate_history (currency, month, rate, updated_at)
                SELECT 'CNY', strftime('%Y-%m', 'now'), CAST(setting_value AS REAL), strftime('%Y-%m-%d', 'now')
                FROM settings WHERE setting_key = 'cny_rub_rate'
            """)
        except sqlite3.OperationalError:
            pass
        cursor.execute("UPDATE db_version SET version = 4")
        current = 4
        print("[init_schema] Применена миграция до версии 4")

    if current < 5:
        cursor.execute("ALTER TABLE assets ADD COLUMN aci_value REAL")
        cursor.execute("UPDATE db_version SET version = 5")
        current = 5
        print("[init_schema] Применена миграция до версии 5")

    if current < 6:
        # Флаг «Выкл» — тикер исключён из автополучения цен (например,
        # облигация погашена и снята с торгов)
        try:
            cursor.execute("ALTER TABLE ticker_names ADD COLUMN disabled INTEGER NOT NULL DEFAULT 0")
        except sqlite3.OperationalError:
            pass  # колонка уже существует
        cursor.execute("UPDATE db_version SET version = 6")
        current = 6
        print("[init_schema] Применена миграция до версии 6")

    if current < 7:
        # Лимиты просадки: старый единый лимит drawdown_limit_pct →
        # в % падения для акций (dd_stock_pct). Для облигаций % падения
        # выключен (0), критическая цена номинала — из дефолта (80).
        try:
            cursor.execute("""
                INSERT OR IGNORE INTO settings (setting_key, setting_value, updated_at)
                SELECT 'dd_stock_pct', setting_value, updated_at
                FROM settings WHERE setting_key = 'drawdown_limit_pct'
            """)
            cursor.execute("DELETE FROM settings WHERE setting_key = 'drawdown_limit_pct'")
        except sqlite3.OperationalError:
            pass
        cursor.execute("UPDATE db_version SET version = 7")
        current = 7
        print("[init_schema] Применена миграция до версии 7")

    if current < 8:
        # Колонка «Уровень» (list_level) больше не используется: LISTLEVEL
        # из MOEX не парсится, в интерфейсе её заменила «Изм.%» (вычисляется
        # на лету при отрисовке, в БД не хранится). DROP COLUMN требует
        # SQLite >= 3.35 (встроенный sqlite3 в Python 3.10+ подходит).
        cursor.execute("ALTER TABLE assets DROP COLUMN list_level")
        cursor.execute("UPDATE db_version SET version = 8")
        current = 8
        print("[init_schema] Применена миграция до версии 8")

    if current < 9:
        # Эталонная корзина ОФЗ (ofz_basket, ofz_ytm_history) создаётся в
        # _create_all_tables (CREATE IF NOT EXISTS) до применения миграций.
        # Колонки YTM/погашения облигации для «Спреда к ОФЗ» (часть 2 плана,
        # образец ALTER — миграция v2): кэш последнего «Обновить цены».
        # Колонки nullable: quik_import.py и старые записи их не замечают,
        # заполняются после первого «Обновить цены» с новым кодом — до этого
        # колонка «Спред к ОФЗ» пустая.
        cursor.execute("ALTER TABLE assets ADD COLUMN current_ytm REAL")
        cursor.execute("ALTER TABLE assets ADD COLUMN matdate TEXT")
        cursor.execute("UPDATE db_version SET version = 9")
        current = 9
        print("[init_schema] Применена миграция до версии 9")
