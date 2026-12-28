"""Раздел «Счета» (Qt / PySide6).

Перенос accounts_view.py (tkinter): таблица счетов, кнопки управления,
диалоги добавления/редактирования (с калькулятором «±» и календарём),
удаление с подтверждением, переключение активности, пополнение/списание.
Тексты сообщений и валидация — один в один как в tkinter-версии.

Отличия от tk-версии:
- таблица — QTableView + ui_kit.TableModel (зебра/выравнивание из темы);
- контекстные меню «Копировать/Вставить/Вырезать» у полей не переносились —
  QLineEdit имеет их нативно;
- запятая в числовых полях не подменяется на точку при вводе, а принимается
  парсером (_parse_amount) — результат тот же;
- диалоги модальные через exec(); при ошибке валидации остаются открытыми;
- удаление счёта с транзакциями/срезами: предварительная проверка зависимых
  записей (иначе `delete_account` выбрасывает `IntegrityError`, а его коннект
  удерживает write-блокировку БД до циклического GC — в tk-версии то же
  исключение утекало из колбэка); показывается сообщение «Не удалось удалить
  счёт» из существующей ветки False;
"""

import sqlite3
from datetime import date

from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox,
                               QGridLayout, QHBoxLayout, QLabel, QLineEdit,
                               QMessageBox, QVBoxLayout, QWidget)

import ui_kit
from database import (add_account, delete_account, deposit, get_account,
                      get_all_accounts, get_all_assets, get_connection,
                      get_currencies, get_currency_id, toggle_account_active,
                      update_account, withdraw)

_TYPE_DISPLAY_TO_INTERNAL = {'Мос.Биржа': 'stock', 'Крипто биржа': 'crypto'}
_TYPE_INTERNAL_TO_DISPLAY = {'stock': 'Мос.Биржа', 'crypto': 'Крипто биржа'}


def _parse_amount(value):
    """Строка -> float с поддержкой запятой как разделителя."""
    return float(str(value).strip().replace(',', '.'))


def _currency_codes():
    """Список кодов валют из справочника (пустая БД -> ['RUB'])."""
    codes = [c['code'] for c in get_currencies()]
    return codes or ['RUB']


class AccountsView(QWidget):
    """Раздел «Счета»: таблица + панель управления + статус."""

    def __init__(self, parent=None, controller=None):
        super().__init__(parent)
        self.controller = controller
        self._create_ui()
        self.refresh()

    # -- интерфейс -------------------------------------------------------------

    def _create_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        self.model = ui_kit.TableModel(self._columns(), [])
        self.table = ui_kit.make_table(self.model)
        widths = (50, 160, 120, 130, 70, 110, 80)
        for i, width in enumerate(widths):
            self.table.horizontalHeader().resizeSection(i, width)
        self.table.doubleClicked.connect(lambda index: self._edit_account())
        layout.addWidget(self.table, 1)

        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        buttons.addWidget(ui_kit.make_button('Добавить', 'success', self._add_account))
        buttons.addWidget(ui_kit.make_button('Редактировать', 'info', self._edit_account))
        buttons.addWidget(ui_kit.make_button('Удалить', 'danger', self._delete_account))
        buttons.addWidget(ui_kit.make_button('Активность', 'warning', self._toggle_active))
        buttons.addWidget(ui_kit.make_button('Пополнение', 'success', self._deposit))
        buttons.addWidget(ui_kit.make_button('Списание', 'danger', self._withdraw))
        buttons.addWidget(ui_kit.make_button('Обновить', 'info', self.refresh))
        buttons.addStretch(1)
        layout.addLayout(buttons)

        self.status = ui_kit.MutedLabel('Готово')
        layout.addWidget(self.status)

    def _columns(self):
        """Описания колонок таблицы (rf. раздел 4 плана)."""
        return [
            {'header': 'ID', 'key': 'id', 'align': 'center'},
            {'header': 'Название', 'key': 'name'},
            {'header': 'Счёт', 'key': 'account_number'},
            {'header': 'На счету', 'key': 'balance_display', 'align': 'right'},
            {'header': 'Валюта', 'key': 'currency_code', 'align': 'center'},
            {'header': 'Тип', 'key': 'type_display', 'align': 'center'},
            {'header': 'Активен', 'key': 'active_display', 'align': 'center'},
        ]

    def refresh(self):
        """Обновление таблицы."""
        accounts = get_all_accounts()
        rows = []
        for account in accounts:
            row = dict(account)
            row['currency_code'] = row.get('currency_code') or 'RUB'
            row['account_number'] = row.get('account_number') or ''
            row['balance_display'] = ui_kit.format_money(row.get('balance') or 0,
                                                         row['currency_code'])
            row['type_display'] = _TYPE_INTERNAL_TO_DISPLAY.get(
                row.get('broker_type'), row.get('broker_type') or '')
            row['active_display'] = 'Да' if row.get('active') == 1 else 'Нет'
            rows.append(row)
        self.model.set_rows(rows)
        self.status.setText('Нет счетов' if not accounts
                            else f'Всего счетов: {len(accounts)}')

    def _selected(self):
        """(id, имя) выбранной строки таблицы либо (None, None)."""
        indexes = self.table.selectionModel().selectedRows()
        if not indexes:
            return None, None
        row = self.model.rows[indexes[0].row()]
        return int(row['id']), row['name']

    # -- добавление / редактирование --------------------------------------------

    def _add_account(self):
        self._account_dialog()

    def _edit_account(self):
        account_id, _ = self._selected()
        if not account_id:
            QMessageBox.warning(self, 'Внимание',
                                'Выберите счёт для редактирования')
            return
        account = get_account(account_id)
        if not account:
            QMessageBox.critical(self, 'Ошибка', 'Счёт не найден')
            return
        self._account_dialog(dict(account))

    def _account_dialog(self, account=None):
        """Форма счёта: одна на добавление (account=None) и редактирование."""
        is_edit = account is not None
        dialog = QDialog(self)
        dialog.setWindowTitle(f'Редактировать: {account["name"]}' if is_edit
                              else 'Добавить счёт')

        grid = QGridLayout(dialog)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        row = 0

        name_edit = QLineEdit(account['name'] if is_edit else '')
        grid.addWidget(QLabel('Название'), row, 0)
        grid.addWidget(name_edit, row, 1)
        row += 1

        account_number_edit = QLineEdit(
            (account.get('account_number') or '') if is_edit else '')
        grid.addWidget(QLabel('Счёт'), row, 0)
        grid.addWidget(account_number_edit, row, 1)
        row += 1

        type_combo = QComboBox()
        type_combo.addItems(['Мос.Биржа', 'Крипто биржа'])
        type_display = (_TYPE_INTERNAL_TO_DISPLAY.get(account.get('broker_type'),
                                                      'Мос.Биржа') if is_edit
                        else 'Мос.Биржа')
        type_combo.setCurrentText(type_display)
        grid.addWidget(QLabel('Тип'), row, 0)
        grid.addWidget(type_combo, row, 1)
        row += 1

        currency_combo = QComboBox()
        currency_combo.addItems(_currency_codes())
        currency_combo.setCurrentText(
            (account.get('currency_code') or 'RUB') if is_edit else 'RUB')
        grid.addWidget(QLabel('Валюта'), row, 0)
        grid.addWidget(currency_combo, row, 1)
        row += 1

        balance_label = 'Баланс' if is_edit else 'Начальный баланс'
        balance_value = (account.get('balance') or 0) if is_edit else 0
        balance_edit = QLineEdit('%.2f' % balance_value)
        grid.addWidget(QLabel(balance_label), row, 0)
        grid.addWidget(balance_edit, row, 1)
        ui_kit.attach_calc_button(grid, balance_edit, row=row, column=2)
        row += 1

        active_combo = None
        if is_edit:
            active_combo = QComboBox()
            active_combo.addItems(['Да', 'Нет'])
            active_combo.setCurrentText('Да' if account.get('active') == 1 else 'Нет')
            grid.addWidget(QLabel('Активен'), row, 0)
            grid.addWidget(active_combo, row, 1)
            row += 1

        def on_save():
            name = name_edit.text().strip()
            if not name:
                QMessageBox.critical(dialog, 'Ошибка', 'Введите название счёта')
                return
            try:
                balance = _parse_amount(balance_edit.text())
            except ValueError:
                QMessageBox.critical(dialog, 'Ошибка', 'Некорректный баланс')
                return
            internal_type = _TYPE_DISPLAY_TO_INTERNAL.get(
                type_combo.currentText(), type_combo.currentText())
            currency = currency_combo.currentText()

            if is_edit:
                active = 1 if active_combo.currentText() == 'Да' else 0
                update_account(account['id'], name,
                               account_number_edit.text().strip(),
                               internal_type, currency, balance, active)
                QMessageBox.information(dialog, 'Успех',
                                        f"Счёт '{name}' обновлён")
            else:
                account_id = add_account(name, account_number_edit.text().strip(),
                                         internal_type, currency, balance)
                if not account_id:
                    QMessageBox.critical(dialog, 'Ошибка',
                                         'Счёт с таким названием уже существует')
                    return
                QMessageBox.information(dialog, 'Успех', f"Счёт '{name}' добавлен")
            dialog.accept()
            self.refresh()
            if self.controller:
                self.controller._update_account_combo()

        grid.addWidget(
            ui_kit.make_button_box([
                ('Сохранить', 'success', on_save,
                 QDialogButtonBox.AcceptRole),
                ('Отмена', 'secondary', dialog.reject,
                 QDialogButtonBox.RejectRole),
            ]), row, 0, 1, 3)

        grid.setColumnStretch(1, 1)
        dialog.resize(420, dialog.sizeHint().height())
        dialog.exec()

    # -- удаление / активность ----------------------------------------------------

    def _delete_account(self):
        account_id, account_name = self._selected()
        if not account_id:
            QMessageBox.warning(self, 'Внимание', 'Выберите счёт для удаления')
            return

        assets = get_all_assets(account_id)
        if assets:
            QMessageBox.warning(self, 'Невозможно удалить',
                                f"Нельзя удалить счёт '{account_name}', "
                                f'так как на нём {len(assets)} активов.\n'
                                f'Сначала перенесите или удалите активы.')
            return

        # Предпроверка зависимых записей (транзакции/срезы): без неё
        # delete_account выбросит IntegrityError, а его коннект удержит
        # write-блокировку БД до срабатывания циклического сборщика мусора
        # (в tk-версии то же исключение утекало из колбэка кнопки).
        # Сообщение — то же, что и в ветке False.
        conn = get_connection()
        try:
            deps = conn.execute(
                'SELECT (SELECT COUNT(*) FROM transactions WHERE account_id = ?),'
                '       (SELECT COUNT(*) FROM snapshots   WHERE account_id = ?)',
                (account_id, account_id)).fetchone()
        finally:
            conn.close()
        if deps[0] or deps[1]:
            QMessageBox.critical(self, 'Ошибка', 'Не удалось удалить счёт')
            return

        if QMessageBox.question(self, 'Подтверждение',
                                f"Удалить счёт '{account_name}'?") == QMessageBox.Yes:
            try:
                deleted = delete_account(account_id)
            except sqlite3.IntegrityError:
                # Гонка: зависимость появилась между проверкой и удалением
                deleted = False
            if deleted:
                QMessageBox.information(self, 'Успех',
                                        f"Счёт '{account_name}' удалён")
                self.refresh()
                if self.controller:
                    self.controller._update_account_combo()
            else:
                QMessageBox.critical(self, 'Ошибка', 'Не удалось удалить счёт')

    def _toggle_active(self):
        account_id, account_name = self._selected()
        if not account_id:
            QMessageBox.warning(self, 'Внимание', 'Выберите счёт')
            return
        new_active = toggle_account_active(account_id)
        if new_active is not None:
            status = 'активирован' if new_active == 1 else 'деактивирован'
            QMessageBox.information(self, 'Успех',
                                    f"Счёт '{account_name}' {status}")
            self.refresh()

    # -- пополнение / списание ------------------------------------------------------

    def _operation_dialog(self, account, withdraw_mode):
        """Диалог пополнения/списания: сумма (±), дата, примечание."""
        verb = 'Списание' if withdraw_mode else 'Пополнение'
        save_label = 'Списать' if withdraw_mode else 'Пополнить'
        save_variant = 'danger' if withdraw_mode else 'success'

        dialog = QDialog(self)
        dialog.setWindowTitle(f'{verb}: {account["name"]}')

        layout = QVBoxLayout(dialog)
        layout.setSpacing(8)
        layout.addWidget(QLabel(f'Счёт: {account["name"]}'))
        if withdraw_mode:
            layout.addWidget(QLabel('Доступно: ' + ui_kit.format_money(
                account.get('balance') or 0,
                account.get('currency_code') or 'RUB')))

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)

        amount_edit = QLineEdit()
        grid.addWidget(QLabel('Сумма'), 0, 0)
        grid.addWidget(amount_edit, 0, 1)
        ui_kit.attach_calc_button(grid, amount_edit, row=0, column=2)

        date_edit = ui_kit.make_date_edit(initial_date=date.today())
        grid.addWidget(QLabel('Дата'), 1, 0)
        grid.addWidget(date_edit, 1, 1)

        notes_edit = QLineEdit()
        grid.addWidget(QLabel('Примечание'), 2, 0)
        grid.addWidget(notes_edit, 2, 1)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)

        def on_save():
            try:
                amount = _parse_amount(amount_edit.text())
            except ValueError:
                QMessageBox.critical(dialog, 'Ошибка', 'Некорректная сумма')
                return
            if amount <= 0:
                QMessageBox.critical(dialog, 'Ошибка',
                                     'Сумма должна быть больше 0')
                return
            tx_date = date_edit.date().toString('yyyy-MM-dd')
            if withdraw_mode:
                success, msg = withdraw(account['id'], amount,
                                        notes_edit.text(), tx_date=tx_date)
            else:
                success, msg = deposit(account['id'], amount,
                                       notes_edit.text(), tx_date=tx_date)
            if success:
                QMessageBox.information(dialog, 'Успех', msg)
                dialog.accept()
                self.refresh()
            else:
                QMessageBox.critical(dialog, 'Ошибка', msg)

        layout.addWidget(
            ui_kit.make_button_box([
                (save_label, save_variant, on_save,
                 QDialogButtonBox.AcceptRole),
                ('Отмена', 'secondary', dialog.reject,
                 QDialogButtonBox.RejectRole),
            ]))

        dialog.resize(380, dialog.sizeHint().height())
        dialog.exec()

    def _deposit(self):
        account_id, _ = self._selected()
        if not account_id:
            QMessageBox.warning(self, 'Внимание', 'Выберите счёт для пополнения')
            return
        account = get_account(account_id)
        self._operation_dialog(dict(account), withdraw_mode=False)

    def _withdraw(self):
        account_id, _ = self._selected()
        if not account_id:
            QMessageBox.warning(self, 'Внимание', 'Выберите счёт для списания')
            return
        account = get_account(account_id)
        self._operation_dialog(dict(account), withdraw_mode=True)