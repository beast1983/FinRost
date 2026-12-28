"""Раздел «Транзакции» (Qt / PySide6).

Перенос transactions_view.py (tkinter): фильтры год/месяц/тип + «Сбросить»,
таблица истории операций, пагинация ◀/▶ с блокировкой на границах, удаление
с подтверждением (тексты и правила — как в tk-версии).

Цвет строк по типу операции — через ForegroundRole модели (палитра читается
на лету, переживает смену темы); зебра остаётся под цветным текстом.
"""

import math

from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QMessageBox,
                               QVBoxLayout, QWidget)

import ui_kit
import ui_theme_qt
from database import (delete_transaction, get_all_transactions,
                      get_transaction_years, get_transactions_count)

_TYPE_DISPLAY = {
    'пополнение': 'Пополнение',
    'списание': 'Списание',
    'покупка': 'Покупка',
    'продажа': 'Продажа',
    'купон': 'Купон',
    'дивиденд': 'Дивиденд',
}

_TYPE_TO_DB = {
    'Все': None,
    'Пополнение': 'пополнение',
    'Списание': 'списание',
    'Покупка': 'покупка',
    'Продажа': 'продажа',
    'Купон': 'купон',
    'Дивиденд': 'дивиденд',
}

_MONTH_DISPLAY = {
    'Все месяцы': None,
    'Январь': 1, 'Февраль': 2, 'Март': 3, 'Апрель': 4,
    'Май': 5, 'Июнь': 6, 'Июль': 7, 'Август': 8,
    'Сентябрь': 9, 'Октябрь': 10, 'Ноябрь': 11, 'Декабрь': 12,
}

# Тип операции -> токен палитры (ForegroundRole строк).
_TYPE_COLOR_TOKENS = {
    'пополнение': 'accent_strong',
    'списание': 'danger',
    'покупка': 'info',
    'продажа': 'accent_strong',
    'купон': 'purple',
    'дивиденд': 'purple',
}


def _row_colors(row, index):
    """Цвет текста по типу операции; None — оставить как есть (зебра)."""
    token = _TYPE_COLOR_TOKENS.get(row['tx_type'])
    if token is None:
        return None
    return None, ui_theme_qt.colors()[token]


class TransactionsView(QWidget):
    """Вкладка «Транзакции» — история всех операций."""

    def __init__(self, parent=None, controller=None):
        super().__init__(parent)
        self.controller = controller
        self.current_page = 1
        self.page_size = 100
        self.total_records = 0
        self.total_pages = 1
        self._create_ui()
        self.refresh()

    # -- интерфейс -------------------------------------------------------------

    def _create_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        # Фильтры
        filters = QHBoxLayout()
        filters.setSpacing(6)
        filters.addWidget(QLabel('Год:'))
        self.year_combo = QComboBox()
        self.year_combo.setMinimumWidth(90)
        filters.addWidget(self.year_combo)

        filters.addWidget(QLabel('Месяц:'))
        self.month_combo = QComboBox()
        self.month_combo.addItems(list(_MONTH_DISPLAY.keys()))
        filters.addWidget(self.month_combo)

        filters.addWidget(QLabel('Тип:'))
        self.type_combo = QComboBox()
        self.type_combo.addItems(list(_TYPE_TO_DB.keys()))
        filters.addWidget(self.type_combo)

        filters.addWidget(ui_kit.make_button('Сбросить', 'secondary', self._on_reset))
        filters.addWidget(ui_kit.make_button('Удалить', 'danger',
                                             self._delete_transaction))
        filters.addStretch(1)
        layout.addLayout(filters)

        for combo in (self.year_combo, self.month_combo, self.type_combo):
            combo.currentIndexChanged.connect(self._on_filter_change)

        # Таблица
        self.model = ui_kit.TableModel(self._columns(), [], row_colors=_row_colors)
        self.table = ui_kit.make_table(self.model, multi_select=False)
        widths = (60, 100, 110, 140, 160, 120, 70, 220)
        for i, width in enumerate(widths):
            self.table.horizontalHeader().resizeSection(i, width)
        layout.addWidget(self.table, 1)

        # Без сигнала: refresh() вызовется в __init__ после построения всего UI
        self.year_combo.blockSignals(True)
        self._populate_years()
        self.year_combo.blockSignals(False)

        # Пагинация
        pagination = QHBoxLayout()
        pagination.setSpacing(8)
        self.prev_btn = ui_kit.make_button('◀ Назад', 'secondary', self._prev_page)
        pagination.addWidget(self.prev_btn)
        self.page_label = ui_kit.MutedLabel('Страница 1 из 1')
        pagination.addWidget(self.page_label)
        self.next_btn = ui_kit.make_button('Вперёд ▶', 'secondary', self._next_page)
        pagination.addWidget(self.next_btn)
        self.total_label = ui_kit.MutedLabel('Всего записей: 0')
        pagination.addWidget(self.total_label)
        pagination.addStretch(1)
        layout.addLayout(pagination)

    def _columns(self):
        return [
            {'header': '№', 'key': 'id', 'align': 'center'},
            {'header': 'Дата', 'key': 'date', 'align': 'center'},
            {'header': 'Тип', 'key': 'type_display', 'align': 'center'},
            {'header': 'Счёт', 'key': 'account_display'},
            {'header': 'Название бумаги', 'key': 'asset_display', 'align': 'center'},
            {'header': 'Сумма', 'key': 'amount_display', 'align': 'right'},
            {'header': 'Валюта', 'key': 'currency_code', 'align': 'center'},
            {'header': 'Примечание', 'key': 'notes'},
        ]

    def _populate_years(self):
        """Список лет из БД (текущий год уже внутри, по убыванию)."""
        years = get_transaction_years()
        self.year_combo.clear()
        self.year_combo.addItems(years)

    # -- обработчики -------------------------------------------------------------

    def _on_filter_change(self, _index=0):
        """Любой фильтр — сброс на 1-ю страницу + перезагрузка."""
        self.current_page = 1
        self.refresh()

    def _on_reset(self):
        """Сбросить фильтры на значения по умолчанию."""
        combos = (self.year_combo, self.month_combo, self.type_combo)
        for combo in combos:
            combo.blockSignals(True)
        self._populate_years()
        self.year_combo.setCurrentIndex(0)  # текущий год
        self.month_combo.setCurrentText('Все месяцы')
        self.type_combo.setCurrentText('Все')
        for combo in combos:
            combo.blockSignals(False)
        self.current_page = 1
        self.refresh()

    def _prev_page(self):
        if self.current_page > 1:
            self.current_page -= 1
            self.refresh()

    def _next_page(self):
        if self.current_page < self.total_pages:
            self.current_page += 1
            self.refresh()

    def _selected_row(self):
        indexes = self.table.selectionModel().selectedRows()
        if not indexes:
            return None
        return self.model.rows[indexes[0].row()]

    def _delete_transaction(self):
        """Удалить выбранную транзакцию с откатом баланса."""
        row = self._selected_row()
        if row is None:
            QMessageBox.warning(self, 'Внимание', 'Выберите транзакцию')
            return

        tx_type_display = row['type_display']
        question = (f"Удалить транзакцию?\n"
                    f"{tx_type_display} • {row['date']} • "
                    f"{row['amount_display']} • {row['account_display']}\n\n")
        if row['tx_type'] in ('покупка', 'продажа'):
            question += ('Баланс счёта и позиция во вкладке «Активы» будут '
                         'скорректированы.\n'
                         'Покупки и продажи можно удалять только за текущий месяц.')
        else:
            question += 'Баланс счёта будет скорректирован.'

        if QMessageBox.question(self, 'Подтверждение', question) != QMessageBox.Yes:
            return

        ok, message = delete_transaction(row['id'])
        if ok:
            self.refresh()
            QMessageBox.information(self, 'Удалено', message)
        else:
            QMessageBox.warning(self, 'Невозможно', message)

    # -- обновление ----------------------------------------------------------------

    def refresh(self):
        """Фильтрация + пагинация + перезагрузка таблицы."""
        account_id = None
        if self.controller is not None:
            aid = getattr(self.controller, 'selected_account_id', 0) or 0
            if aid > 0:
                account_id = aid

        tx_type = _TYPE_TO_DB.get(self.type_combo.currentText())
        year = self.year_combo.currentText() or None
        month = _MONTH_DISPLAY.get(self.month_combo.currentText())

        self.total_records = get_transactions_count(account_id, tx_type, year, month)
        self.total_pages = (max(1, math.ceil(self.total_records / self.page_size))
                            if self.total_records > 0 else 1)

        if self.current_page < 1:
            self.current_page = 1
        if self.current_page > self.total_pages:
            self.current_page = self.total_pages

        offset = (self.current_page - 1) * self.page_size
        transactions = get_all_transactions(account_id=account_id, tx_type=tx_type,
                                            year=year, month=month,
                                            limit=self.page_size, offset=offset)

        rows = []
        for tx in transactions:
            row = dict(tx)
            row['type_display'] = _TYPE_DISPLAY.get(tx['tx_type'], tx['tx_type'])
            row['account_display'] = tx['account_name'] or '—'
            row['asset_display'] = tx['asset_name'] or tx['ticker'] or '—'
            row['amount_display'] = ui_kit.format_number(tx['amount'])
            row['currency_code'] = tx['currency_code'] or 'RUB'
            row['notes'] = tx['notes'] or ''
            rows.append(row)
        self.model.set_rows(rows)

        if not transactions:
            self.total_label.setText('Всего записей: 0')
            self.page_label.setText('Страница 1 из 1')
            self.prev_btn.setEnabled(False)
            self.next_btn.setEnabled(False)
            return

        self.total_label.setText(f'Всего записей: {self.total_records}')
        self.page_label.setText(f'Страница {self.current_page} из {self.total_pages}')
        self.prev_btn.setEnabled(self.current_page > 1)
        self.next_btn.setEnabled(self.current_page < self.total_pages)