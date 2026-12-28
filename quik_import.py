"""Импорт заявок QUIK из XLSX-экспорта.

XLSX читается стандартной библиотекой (zipfile + ElementTree), без pandas
и openpyxl. Исполненные заявки записываются в transactions; частично
исполненные (снятые с «Исполнено» > 0) импортируются по фактически
исполненному количеству с пропорциональной суммой. В режиме
update_portfolio дополнительно создаются/обновляются активы и меняется
баланс счёта (как при обычной покупке/продаже в приложении).

Ключ дедупликации — номер заявки, хранится в notes в формате:
    QUIK №83165064679 11:03:55

Диалоги предпросмотра заявок и выбора типа новых тикеров — PySide6
(QDialog); логика разбора XLSX и импорта в transactions не зависит от UI.
"""

import re
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime

from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox,
                               QDialog, QDialogButtonBox, QGridLayout,
                               QHBoxLayout, QHeaderView, QLabel, QMessageBox,
                               QVBoxLayout, QWidget)

import ui_kit
import ui_theme_qt
from database import (
    get_connection, add_transaction_internal, get_currency_id,
    get_currency_code, compute_amount_in_account_currency,
    _get_rates_from_db, round_price, _write_lock,
)

_NS = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'

# Коды валют QUIK → коды приложения
CURRENCY_MAP = {
    'SUR': 'RUB', 'RUB': 'RUB',
    'USD': 'USD', 'USDRUB_TOM': 'USD',
    'EUR': 'EUR', 'EURRUB_TOM': 'EUR',
    'CNY': 'CNY', 'CNYRUB_TOM': 'CNY',
}

# Операции QUIK → типы транзакций
OPERATION_MAP = {
    'купля': 'покупка', 'покупка': 'покупка',
    'продажа': 'продажа',
}

# Заголовки QUIK → ключи колонок (регистронезависимо)
_COLUMN_ALIASES = {
    'number': ('номер',),
    'isin': ('код инструмента',),
    'name': ('инструмент', 'наименование', 'название'),
    'operation': ('операция',),
    'price': ('цена',),
    'qty': ('кол-во', 'количество'),
    'filled': ('исполнено',),
    'volume': ('объем', 'объём', 'сумма'),
    'currency': ('валюта',),
    'status': ('состояние',),
    'time': ('выставлена (время)', 'время', 'выставлена'),
}

_EXECUTE_STATUS = 'исполнена'


def guess_asset_type(section, name=''):
    """Угадать тип инструмента по секции биржи в скобках.

    «БалтЛизП18 [МБ ФР: Т+: Облигации]» → 'облигация',
    «SBER [Т+: Акции]» → 'акция',
    «FXRL [Т+: Фонды]» → 'etf'. Неизвестное → ''.
    """
    s = f"{section} {name}".lower()
    if 'облигац' in s or 'офз' in s:
        return 'облигация'
    if 'фонд' in s or 'etf' in s or 'пиф' in s:
        return 'etf'
    if 'акци' in s:
        return 'акция'
    return ''


def _col_index(cell_ref):
    """Буквенная часть ссылки ячейки ('BC12') → индекс колонки (0-based)."""
    idx = 0
    for ch in cell_ref:
        if ch.isalpha():
            idx = idx * 26 + (ord(ch.upper()) - ord('A') + 1)
        else:
            break
    return idx - 1


def _parse_quik_number(value):
    """'85.65' / '85,65' / '5 738,55' → float | None."""
    if value is None:
        return None
    cleaned = str(value).strip().replace('\xa0', '').replace(' ', '')
    cleaned = cleaned.replace('\u2009', '').replace(',', '.')
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def parse_quik_xlsx(filepath):
    """Разобрать XLSX-экспорт таблицы заявок QUIK.

    Возвращает список dict с ключами:
        number, isin, name, operation ('покупка'/'продажа'),
        price, qty, filled (исполнено, None если столбца нет),
        volume, currency (код приложения, напр. RUB), status, time.

    Бросает ValueError с понятным сообщением, если файл не похож
    на экспорт заявок QUIK.
    """
    try:
        zf = zipfile.ZipFile(filepath)
    except (zipfile.BadZipFile, OSError) as e:
        raise ValueError(f"Не удалось открыть XLSX-файл:\n{e}")

    with zf:
        names = zf.namelist()
        sheet_path = None
        for cand in ('xl/worksheets/sheet1.xml', 'xl/worksheets/sheet2.xml'):
            if cand in names:
                sheet_path = cand
                break
        if sheet_path is None:
            raise ValueError(
                "Файл не похож на XLSX-экспорт QUIK: не найден лист данных."
            )

        shared = []
        if 'xl/sharedStrings.xml' in names:
            root = ET.fromstring(zf.read('xl/sharedStrings.xml'))
            for si in root.findall(f'{_NS}si'):
                shared.append(''.join(
                    t.text or '' for t in si.iter(f'{_NS}t')
                ))

        sheet = ET.fromstring(zf.read(sheet_path))

    # Строки → списки значений ячеек (по ссылкам, с учётом пропусков)
    table = []
    for row in sheet.iter(f'{_NS}row'):
        cells = {}
        for c in row.findall(f'{_NS}c'):
            ref = c.get('r', '')
            col = _col_index(ref) if ref else len(cells)
            v = c.find(f'{_NS}v')
            val = v.text if v is not None else ''
            if c.get('t') == 's' and val != '':
                val = shared[int(val)]
            elif c.get('t') == 'inlineStr':
                is_el = c.find(f'{_NS}is')
                val = ''.join(
                    t.text or '' for t in is_el.iter(f'{_NS}t')
                ) if is_el is not None else ''
            if val is None:
                val = ''
            cells[col] = val.strip()
        if not cells:
            continue
        width = max(cells) + 1
        table.append([cells.get(i, '') for i in range(width)])

    if not table:
        raise ValueError("Файл не содержит данных.")

    # Распознавание колонок по заголовку
    header = [str(x).strip().lower() for x in table[0]]
    col_map = {}
    for key, aliases in _COLUMN_ALIASES.items():
        for i, h in enumerate(header):
            if h in aliases:
                col_map[key] = i
                break
    if 'number' not in col_map or 'operation' not in col_map:
        raise ValueError(
            "Файл не похож на экспорт заявок QUIK:\n"
            "в первой строке не найдены колонки «Номер» и «Операция»."
        )

    def cell(parts, key):
        i = col_map.get(key)
        return parts[i] if i is not None and i < len(parts) else ''

    orders = []
    for parts in table[1:]:
        number = cell(parts, 'number')
        operation_raw = cell(parts, 'operation')
        if not number or not operation_raw:
            continue  # мусорная строка (итоги и т.п.)
        operation = OPERATION_MAP.get(operation_raw.strip().lower())
        if operation is None:
            continue

        instrument = cell(parts, 'isin')          # «Код инструмента»
        # «Инструмент» с секцией: «БалтЛизП18 [МБ ФР: Т+: Облигации]»
        display = cell(parts, 'name') if 'name' in col_map else ''
        if not display and instrument:
            display = instrument
        section = ''
        m = re.search(r'\[([^\]]*)\]\s*$', display)
        if m:
            section = m.group(1).strip()
        short_name = re.sub(r'\s*\[[^\]]*\]\s*$', '', display).strip()

        currency_raw = cell(parts, 'currency').strip().upper()
        currency = CURRENCY_MAP.get(currency_raw, 'RUB')

        time_val = cell(parts, 'time').strip()
        # QUIK иногда пишет полное время «01.01.2026 11:03:16» — оставить время
        m = re.search(r'(\d{1,2}:\d{2}(?::\d{2})?)', time_val)
        time_val = m.group(1) if m else time_val

        orders.append({
            'number': number.strip(),
            'isin': instrument.strip(),
            'name': short_name or display.strip(),
            'section': section,
            'guessed_type': guess_asset_type(section, short_name),
            'operation': operation,
            'price': _parse_quik_number(cell(parts, 'price')),
            'qty': _parse_quik_number(cell(parts, 'qty')),
            'filled': (_parse_quik_number(cell(parts, 'filled'))
                       if 'filled' in col_map else None),
            'volume': _parse_quik_number(cell(parts, 'volume')),
            'currency': currency,
            'status': cell(parts, 'status').strip(),
            'time': time_val,
        })

    return orders


def find_imported_numbers(numbers):
    """Вернуть set номеров заявок, уже импортированных в transactions.

    Совпадение ищется по префиксу notes: 'QUIK №<номер> '.
    """
    result = set()
    if not numbers:
        return result
    conn = get_connection()
    cursor = conn.cursor()
    for number in numbers:
        cursor.execute(
            "SELECT 1 FROM transactions WHERE notes LIKE ? LIMIT 1",
            (f"QUIK №{number} %",),
        )
        if cursor.fetchone():
            result.add(number)
    conn.close()
    return result


def import_orders_as_transactions(orders, account_id, tx_date, type_map=None,
                                  update_portfolio=True):
    """Записать отмеченные заявки в transactions (одной транзакцией БД).

    При update_portfolio=True покупки и продажи обрабатываются как в
    приложении: создаются/докупаются/продаются позиции во вкладке «Активы»,
    меняется баланс счёта, сумма записывается в валюте счёта. При False
    заявки пишутся только в журнал транзакций.

    Тикеры из заявок, отсутствующие в реестре ticker_names, добавляются
    туда с коротким именем (до квадратной скобки, напр. «Л-Старт 02»)
    и типом из type_map (тикер → 'акция'/'облигация'/'etf', '' — не задан).
    Существующие записи не перезаписываются (имя — только если было пустым).

    Возвращает (imported_count, skipped_count, new_tickers_count, stats),
    где stats — dict c ключами created, bought, sold (списки тикеров)
    и warnings (список строк).
    """
    type_map = type_map or {}
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    imported = 0
    skipped = 0
    new_tickers = 0
    stats = {'created': [], 'bought': [], 'sold': [], 'warnings': []}
    with _write_lock:
        conn = get_connection()
        cursor = conn.cursor()
        try:
            # Данные счёта и курсы (для конвертации в валюту счёта)
            acc_currency_id = 1
            if update_portfolio:
                cursor.execute(
                    "SELECT currency_id FROM accounts WHERE id = ?",
                    (account_id,),
                )
                acc_row = cursor.fetchone()
                if acc_row:
                    acc_currency_id = acc_row["currency_id"] or 1
            acc_code = get_currency_code(acc_currency_id)
            rates = _get_rates_from_db(cursor)

            for o in orders:
                cursor.execute(
                    "SELECT 1 FROM transactions WHERE notes LIKE ? LIMIT 1",
                    (f"QUIK №{o['number']} %",),
                )
                if cursor.fetchone():
                    skipped += 1
                    continue

                # Регистрация тикера в реестре, если его ещё нет
                ticker = (o.get('isin') or '').strip()
                if ticker and o.get('name'):
                    ticker_u = ticker.upper()
                    cursor.execute(
                        "SELECT name FROM ticker_names WHERE ticker = ?",
                        (ticker_u,),
                    )
                    row = cursor.fetchone()
                    if row is None:
                        new_tickers += 1
                        cursor.execute(
                            "INSERT INTO ticker_names (ticker, name, asset_type)"
                            " VALUES (?, ?, ?)",
                            (ticker_u, o['name'], type_map.get(ticker_u, '')),
                        )
                    elif not row['name'] and o['name']:
                        cursor.execute(
                            "UPDATE ticker_names SET name = ? WHERE ticker = ?",
                            (o['name'], ticker_u),
                        )

                # Частично исполненная заявка («Снята», но «Исполнено» > 0):
                # берём исполненное количество и пропорциональную сумму —
                # «Объем» в экспорте указан на всю заявку целиком
                full_qty = o['qty'] or 0
                qty = full_qty
                filled = o.get('filled')
                if filled is not None and 0 < filled < full_qty:
                    qty = filled

                amount = o['volume']
                if amount is None:
                    amount = (o['price'] or 0) * qty
                elif qty != full_qty and full_qty > 0:
                    amount = amount * qty / full_qty

                notes = f"QUIK №{o['number']} {o['time']}"
                if qty != full_qty:
                    notes += f" · исполнено {qty:g} из {full_qty:g}"

                if not update_portfolio:
                    add_transaction_internal(
                        cursor,
                        o['operation'],
                        account_id,
                        amount,
                        get_currency_id(o['currency']),
                        ticker=o['isin'],
                        notes=notes,
                        tx_date=tx_date,
                        qty=qty,
                        price=o['price'],
                        profit=None,
                    )
                    imported += 1
                    continue

                # ── Режим портфеля: сумма в валюте счёта ──
                asset_currency_id = get_currency_id(o['currency'])
                amount_acc = compute_amount_in_account_currency(
                    amount, o['currency'], acc_code, rates
                )

                # Позиция на этом счёте (первая по тикеру)
                asset_id = None
                asset = None
                if ticker:
                    cursor.execute(
                        """
                        SELECT a.*, c.code AS currency_code
                        FROM assets a
                        LEFT JOIN currencies c ON a.currency_id = c.id
                        WHERE UPPER(a.ticker) = ? AND a.broker_id = ?
                        ORDER BY a.id LIMIT 1
                        """,
                        (ticker.upper(), account_id),
                    )
                    asset = cursor.fetchone()

                price = o['price']
                profit = None

                if o['operation'] == 'покупка':
                    if asset is not None:
                        # Докупка: средняя цена, количество, запись в buys
                        ls = (asset["lot_size"]
                              if asset["lot_size"] and asset["lot_size"] > 0
                              else 1)
                        old_qty = asset["quantity"]
                        old_avg = asset["avg_price"]
                        new_qty = old_qty + qty
                        new_avg = ((old_avg * old_qty) +
                                   (price * qty)) / new_qty if new_qty else old_avg
                        cursor.execute(
                            "UPDATE assets SET quantity=?, avg_price=? WHERE id=?",
                            (new_qty, new_avg, asset["id"]),
                        )
                        cursor.execute("""
                            INSERT INTO buys
                                (asset_id, ticker, quantity, price, currency_id,
                                 broker_id, buy_date, created_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """, (asset["id"], asset["ticker"], qty, price,
                              asset["currency_id"], account_id, tx_date, now))
                        asset_id = asset["id"]
                        stats['bought'].append(asset["ticker"])
                    elif ticker:
                        asset_type = type_map.get(ticker.upper(), '')
                        # Для облигаций в реестре lot_size — номинал
                        tn_lot = None
                        cursor.execute(
                            "SELECT asset_type, lot_size FROM ticker_names "
                            "WHERE ticker = ?",
                            (ticker.upper(),),
                        )
                        tn_row = cursor.fetchone()
                        if not asset_type and tn_row and tn_row['asset_type']:
                            asset_type = tn_row['asset_type']
                        if tn_row and tn_row['lot_size']:
                            tn_lot = tn_row['lot_size']
                        if asset_type == 'облигация':
                            fv = tn_lot if (tn_lot and tn_lot > 0) else 1000
                        else:
                            fv = 1000
                        cursor.execute("""
                            INSERT INTO assets
                                (ticker, name, asset_type, quantity, avg_price,
                                 broker_id, purchase_date, created_at,
                                 currency_id, face_value, lot_size, lot_value,
                                 list_level)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, NULL)
                        """, (ticker, o['name'], asset_type, qty, price,
                              account_id, tx_date, now, asset_currency_id,
                              fv, fv))
                        asset_id = cursor.lastrowid
                        stats['created'].append(ticker)
                    # Списание с баланса (баланс может уйти в минус)
                    cursor.execute(
                        "SELECT balance FROM accounts WHERE id = ?",
                        (account_id,),
                    )
                    bal_row = cursor.fetchone()
                    if bal_row is not None:
                        new_bal = round_price(bal_row["balance"] - amount_acc)
                        cursor.execute(
                            "UPDATE accounts SET balance = ? WHERE id = ?",
                            (new_bal, account_id),
                        )
                        if new_bal < 0:
                            stats['warnings'].append(
                                f"Покупка {ticker or o['name']}: баланс счёта "
                                f"ушёл в минус ({new_bal:.2f} {acc_code})"
                            )
                else:
                    # ── Продажа ──
                    if asset is not None:
                        asset_qty = asset["quantity"]
                        sold_qty = qty if qty <= asset_qty else asset_qty
                        if qty > asset_qty:
                            stats['warnings'].append(
                                f"Продажа {asset['ticker']}: в позиции "
                                f"{asset_qty:g} шт., продано по факту "
                                f"{sold_qty:g} шт."
                            )
                        ls = (asset["lot_size"]
                              if asset["lot_size"] and asset["lot_size"] > 0
                              else 1)
                        if asset["asset_type"] == "облигация":
                            fv = asset["face_value"] or 1000
                            unit = fv / 100
                        else:
                            unit = ls
                        if amount and qty:
                            sell_sum = amount * sold_qty / qty
                        else:
                            sell_sum = (price or 0) * sold_qty * unit
                        profit = sell_sum - asset["avg_price"] * sold_qty * unit
                        amount_acc = compute_amount_in_account_currency(
                            sell_sum, o['currency'], acc_code, rates
                        )
                        remaining = asset_qty - sold_qty
                        if remaining <= 0.000001:
                            cursor.execute(
                                "UPDATE snapshot_assets SET asset_id = NULL "
                                "WHERE asset_id = ?", (asset["id"],))
                            cursor.execute(
                                "UPDATE buys SET asset_id = NULL WHERE asset_id = ?",
                                (asset["id"],))
                            cursor.execute(
                                "UPDATE transactions SET asset_id = NULL "
                                "WHERE asset_id = ?", (asset["id"],))
                            cursor.execute(
                                "DELETE FROM assets WHERE id = ?", (asset["id"],))
                        else:
                            cursor.execute(
                                "UPDATE assets SET quantity = quantity - ? "
                                "WHERE id = ?", (sold_qty, asset["id"]))
                            asset_id = asset["id"]
                        stats['sold'].append(asset["ticker"])
                    else:
                        stats['warnings'].append(
                            f"Продажа {ticker or o['name']}: позиция на счёте "
                            f"не найдена — записана только транзакция"
                        )
                    # Зачисление на баланс
                    cursor.execute(
                        "SELECT balance FROM accounts WHERE id = ?",
                        (account_id,),
                    )
                    bal_row = cursor.fetchone()
                    if bal_row is not None:
                        new_bal = round_price(bal_row["balance"] + amount_acc)
                        cursor.execute(
                            "UPDATE accounts SET balance = ? WHERE id = ?",
                            (new_bal, account_id),
                        )

                add_transaction_internal(
                    cursor,
                    o['operation'],
                    account_id,
                    amount_acc,
                    acc_currency_id,
                    ticker=o['isin'],
                    notes=notes,
                    tx_date=tx_date,
                    asset_id=asset_id,
                    qty=qty,
                    price=o['price'],
                    profit=profit,
                )
                imported += 1
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    return imported, skipped, new_tickers, stats


class NewTickerTypeDialog(QDialog):
    """Выбор типа инструмента для новых тикеров перед импортом.

    Параметры:
        parent: родительское окно.
        tickers: список dict (isin, name, guess) — тикеры, которых нет в реестре.

    Атрибуты после закрытия:
        cancelled: True — пользователь отменил выбор.
        choices: dict isin → тип ('акция'/'облигация'/'etf', '' — не задан).
    """

    _TYPES = ('акция', 'облигация', 'etf')
    _LATER = '(не задан)'

    def __init__(self, parent=None, tickers=None):
        super().__init__(parent)
        self.setWindowTitle("Новые инструменты — выбор типа")
        self.cancelled = True
        self.choices = {}
        self._combos = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        desc = ui_kit.MutedLabel(
            "Этих инструментов нет в реестре тикеров. Тип предугадан по секции "
            "биржи в названии — проверьте и при необходимости измените.\n"
            "Можно оставить «(не задан)» и заполнить позже: Настройки → Тикеры."
        )
        desc.setWordWrap(True)
        layout.addWidget(desc)

        frame = QWidget()
        grid = QGridLayout(frame)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)
        grid.addWidget(QLabel("Код"), 0, 0)
        grid.addWidget(QLabel("Инструмент"), 0, 1)
        grid.addWidget(QLabel("Тип"), 0, 2)

        values = list(self._TYPES) + [self._LATER]
        for i, t in enumerate(tickers or [], start=1):
            grid.addWidget(QLabel(t['isin']), i, 0)
            grid.addWidget(QLabel(t['name']), i, 1)
            guess = t.get('guess') or ''
            combo = QComboBox()
            combo.addItems(values)
            combo.setCurrentText(
                guess if guess in self._TYPES else self._LATER)
            combo.setMinimumWidth(110)  # width=12 в tk
            self._combos[t['isin']] = combo
            grid.addWidget(combo, i, 2)
        grid.setColumnStretch(1, 1)
        layout.addWidget(frame)

        layout.addWidget(
            ui_kit.make_button_box([
                ('Подтвердить', 'primary', self._ok,
                 QDialogButtonBox.AcceptRole),
                ('Отмена', 'secondary', self.reject,
                 QDialogButtonBox.RejectRole),
            ]))

    def _ok(self):
        self.cancelled = False
        for isin, combo in self._combos.items():
            t = combo.currentText()
            self.choices[isin] = '' if t == self._LATER else t
        self.accept()


class QuikImportDialog(QDialog):
    """Окно предпросмотра заявок QUIK с выбором и импортом в transactions.

    Параметры:
        parent: родительское окно.
        orders: список dict от parse_quik_xlsx().
        accounts: список счетов (dict: id, name, account_number).
        default_account_id: ID счёта, предвыбранного в комбобоксе.
        on_done: callback(imported, skipped, new_tickers, stats)
                  после успешного импорта.
    """

    _CHECKED = '☑'
    _UNCHECKED = '☐'

    def __init__(self, parent=None, orders=None, accounts=None,
                 default_account_id=None, on_done=None):
        super().__init__(parent)
        self.setWindowTitle("Импорт заявок QUIK")
        self.resize(1160, 520)
        self.orders = orders or []
        self.accounts = accounts or []
        self.default_account_id = default_account_id
        self.on_done = on_done
        self._checked = {}   # индекс заявки → bool
        self._imported_numbers = find_imported_numbers(
            [o['number'] for o in self.orders]
        )

        self._create_ui()

    # ─── UI ────────────────────────────────────────────────────────

    def _create_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        # Верх: счёт и дата
        top = QWidget()
        grid = QGridLayout(top)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(6)

        grid.addWidget(QLabel("Счёт:"), 0, 0)
        self._account_map = {}
        values = []
        default_display = ''
        for acc in self.accounts:
            display = acc['name']
            if acc['account_number']:
                display += f" · {acc['account_number']}"
            values.append(display)
            self._account_map[display] = acc['id']
            if (self.default_account_id is not None
                    and acc['id'] == self.default_account_id):
                default_display = display
        if not default_display and values:
            default_display = values[0]
        self.account_combo = QComboBox()
        self.account_combo.setMinimumWidth(240)  # width=30 в tk
        self.account_combo.addItems(values)
        if default_display:
            self.account_combo.setCurrentText(default_display)
        grid.addWidget(self.account_combo, 0, 1)

        grid.addWidget(QLabel("Дата сделки:"), 0, 2)
        self.date_edit = ui_kit.make_date_edit(datetime.now())
        self.date_edit.setMinimumWidth(110)
        grid.addWidget(self.date_edit, 0, 3)

        self.apply_check = QCheckBox("Изменять активы и баланс счёта")
        self.apply_check.setChecked(True)
        grid.addWidget(self.apply_check, 1, 0, 1, 4)
        grid.setColumnStretch(1, 1)
        layout.addWidget(top)

        # Таблица заявок
        columns = [
            {'header': '', 'key': 'mark'},
            {'header': 'Номер', 'key': 'number'},
            {'header': 'Код', 'key': 'isin'},
            {'header': 'Инструмент', 'key': 'name'},
            {'header': 'Операция', 'key': 'operation'},
            {'header': 'Цена', 'key': 'price', 'align': 'right'},
            {'header': 'Кол-во', 'key': 'qty', 'align': 'right'},
            {'header': 'Исполнено', 'key': 'filled', 'align': 'right'},
            {'header': 'Объём', 'key': 'volume', 'align': 'right'},
            {'header': 'Время', 'key': 'time'},
            {'header': 'Состояние', 'key': 'status'},
        ]
        self.model = ui_kit.TableModel(columns, row_colors=self._row_colors)
        self.table = ui_kit.make_table(self.model)
        # Предпросмотр: без сортировки (порядок как в файле) и без выделения
        # (selectmode='none' в tk) — клик по строке переключает галочку.
        self.table.setSortingEnabled(False)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)

        widths = (36, 130, 120, 200, 80, 70, 65, 90, 90, 70, 90)
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        for i, width in enumerate(widths):
            self.table.setColumnWidth(i, width)
        # В tk тянулась колонка «Инструмент» (stretch=True только у name)
        header.setSectionResizeMode(3, QHeaderView.Stretch)

        # clicked(QModelIndex) — сигнал QAbstractItemView (у QTableView
        # нет cellClicked из QTableWidget).
        self.table.clicked.connect(self._on_cell_clicked)
        layout.addWidget(self.table, 1)

        rows = []
        for i, o in enumerate(self.orders):
            is_dup = o['number'] in self._imported_numbers
            default_on = (not is_dup and self._is_executed(o))
            self._checked[i] = default_on
            rows.append({
                'idx': i,
                'dup': is_dup,
                'mark': self._CHECKED if default_on else self._UNCHECKED,
                'number': o['number'],
                'isin': o['isin'],
                'name': o['name'],
                'operation': 'Покупка' if o['operation'] == 'покупка' else 'Продажа',
                'price': f"{o['price']:.2f}" if o['price'] is not None else '',
                'qty': f"{o['qty']:g}" if o['qty'] is not None else '',
                'filled': f"{o['filled']:g}" if o.get('filled') is not None else '',
                'volume': f"{o['volume']:.2f}" if o['volume'] is not None else '',
                'time': o['time'],
                'status': o['status'] + (' · уже импортирована' if is_dup else ''),
            })
        self.model.set_rows(rows)

        # Низ: вспомогательная кнопка слева, стандартный набор справа
        bottom = QHBoxLayout()
        bottom.addWidget(ui_kit.make_button(
            'Отметить все исполненные', 'secondary', self._check_all_executed))
        bottom.addStretch(1)
        bottom.addWidget(ui_kit.make_button_box([
            ('Импорт', 'primary', self._do_import,
             QDialogButtonBox.AcceptRole),
            ('Отмена', 'secondary', self.reject,
             QDialogButtonBox.RejectRole),
        ]))
        layout.addLayout(bottom)

    # ─── События таблицы ───────────────────────────────────────────

    def _row_colors(self, row, index):
        """Дубли ранее импортированных заявок — приглушённым (tag 'dup' в tk).

        Цвет читается в момент отрисовки: после смены темы repolish
        перерисует таблицу уже в палитре новой темы.
        """
        if row.get('dup'):
            return None, ui_theme_qt.TEXT_2
        return None

    def _on_cell_clicked(self, index):
        """Клик по строке — переключить галочку (дубли не переключаются)."""
        row = index.row()
        if row < 0 or row >= len(self.model.rows):
            return
        if self.model.rows[row].get('dup'):
            return
        self._toggle(row)

    def _toggle(self, row):
        data = self.model.rows[row]
        on = not self._checked.get(data['idx'], False)
        self._checked[data['idx']] = on
        data['mark'] = self._CHECKED if on else self._UNCHECKED
        self.model.dataChanged.emit(self.model.index(row, 0),
                                    self.model.index(row, 0))

    def _check_all_executed(self):
        for row, data in enumerate(self.model.rows):
            if data.get('dup'):
                continue
            on = self._is_executed(self.orders[data['idx']])
            self._checked[data['idx']] = on
            data['mark'] = self._CHECKED if on else self._UNCHECKED
        if self.model.rowCount():
            self.model.dataChanged.emit(
                self.model.index(0, 0),
                self.model.index(self.model.rowCount() - 1, 0))

    @staticmethod
    def _is_executed(o):
        """Заявка к импорту по умолчанию: «Исполнена» или есть исполненное
        количество (частично исполненная снятая заявка)."""
        if o['status'].strip().lower() == _EXECUTE_STATUS:
            return True
        filled = o.get('filled')
        return filled is not None and filled > 0

    # ─── Импорт ────────────────────────────────────────────────────

    def _do_import(self):
        account_id = self._account_map.get(self.account_combo.currentText())
        if not account_id:
            QMessageBox.warning(self, 'Счёт не выбран',
                                "Выберите счёт для импорта.")
            return

        selected = [self.orders[i] for i in sorted(self._checked)
                    if self._checked[i]]
        if not selected:
            QMessageBox.warning(
                self, 'Нет заявок', "Отметьте галочками заявки для импорта.",
            )
            return

        # Новые тикеры среди отмеченных → диалог выбора типа
        type_map = {}
        new_ticker_rows = []
        seen = set()
        conn = get_connection()
        cursor = conn.cursor()
        for o in selected:
            t = (o.get('isin') or '').strip().upper()
            if not t or t in seen:
                continue
            seen.add(t)
            cursor.execute(
                "SELECT 1 FROM ticker_names WHERE ticker = ?", (t,))
            if not cursor.fetchone():
                new_ticker_rows.append({
                    'isin': t,
                    'name': o.get('name') or '',
                    'guess': o.get('guessed_type') or '',
                })
        conn.close()

        if new_ticker_rows:
            dlg = NewTickerTypeDialog(self, new_ticker_rows)
            dlg.exec()
            if dlg.cancelled:
                return
            type_map = dlg.choices

        tx_date = self.date_edit.date().toString("yyyy-MM-dd")
        try:
            imported, skipped, new_tickers, stats = import_orders_as_transactions(
                selected, account_id, tx_date, type_map=type_map,
                update_portfolio=self.apply_check.isChecked(),
            )
        except Exception as e:
            QMessageBox.critical(
                self, 'Ошибка импорта', f"Не удалось импортировать заявки:\n{e}",
            )
            return

        self.accept()
        if self.on_done:
            self.on_done(imported, skipped, new_tickers, stats)