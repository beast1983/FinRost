"""Раздел «Срезы» (Qt / PySide6).

Перенос cuts_view.py (tkinter): список снимков портфеля слева, детали
выбранного среза справа, сохранение среза (прогресс-диалог и проверки
актуальности — внутри snapshot_guard) и удаление с подтверждением.
Тексты сообщений и правила — как в tk-версии.

Отличия от tk-версии:
- таблицы — QTableView + ui_kit.TableModel (зебра/выравнивание из темы);
  скрытая колонка cut_id не нужна: строка модели — сам dict среза;
- сортировка кликом по заголовку идёт по сырым значениям (key + отдельный
  fmt отображения), а не по отформатированной строке;
- числа — с русскими разделителями (ui_kit.format_number; в tk было .2f);
- в подтверждении удаления пустое имя счёта показывается как «Не указан»
  (в tk подставилось бы None);
- сохранение среза: save_snapshot_full(parent, set_status) — статус-колбэк
  вместо tk.StringVar (см. докстринг snapshot_guard).
"""

from PySide6.QtWidgets import (QHBoxLayout, QHeaderView, QLabel, QMessageBox,
                               QVBoxLayout, QWidget)

import ui_kit
from database import db_write, get_snapshot_assets, get_snapshots


def _fmt_money(value):
    """Сумма/цена: 2 знака с русскими разделителями; None -> 0,00 (tk: or 0)."""
    return ui_kit.format_number(value if value is not None else 0)


def _fmt_qty(value):
    """Количество: 4 знака с запятой-разделителем (tk показывал .4f)."""
    return ('%.4f' % float(value or 0)).replace('.', ',')


def _fmt_share(value):
    """Доля: '12,5%' (tk показывал .1f%)."""
    return ('%.1f' % float(value or 0)).replace('.', ',') + '%'


class CutsView(QWidget):
    """Вкладка «Срезы» — список снимков и детали выбранного среза."""

    def __init__(self, parent=None, controller=None):
        super().__init__(parent)
        self.controller = controller
        self._create_ui()
        self.refresh()

    # -- получение ID счёта ---------------------------------------------------

    def _get_active_account_id(self):
        """Активный ID счёта из главного окна (None — показывать все)."""
        if self.controller is not None:
            aid = getattr(self.controller, 'selected_account_id', 0) or 0
            if aid > 0:
                return aid
        return None

    # -- создание интерфейса ----------------------------------------------------

    def _create_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        # Кнопки управления вынесены наверх, как в макете (справа).
        header = QHBoxLayout()
        header.setSpacing(6)
        header.addStretch(1)
        header.addWidget(ui_kit.make_button('Удалить срез', 'danger',
                                            self._delete_cut))
        header.addWidget(ui_kit.make_button('Сохранить срез', 'primary',
                                            self._save_cut))
        layout.addLayout(header)

        # Слева — список снимков, справа — детали выбранного снимка.
        content = QHBoxLayout()
        content.setSpacing(8)
        layout.addLayout(content, 1)

        # Панель «Снимки»
        snapshots_card = ui_kit.Card()
        snapshots_card.setMinimumWidth(360)  # minsize=360 в tk
        snapshots_layout = QVBoxLayout(snapshots_card)
        snapshots_layout.setContentsMargins(10, 10, 10, 10)
        snapshots_layout.setSpacing(6)
        self.snapshots_title = QLabel('Снимки (0)')
        self.snapshots_title.setObjectName('cardTitle')
        snapshots_layout.addWidget(self.snapshots_title)

        self.snapshots_model = ui_kit.TableModel(self._snapshot_columns(), [])
        self.snapshots_table = ui_kit.make_table(self.snapshots_model)
        header_view = self.snapshots_table.horizontalHeader()
        header_view.setStretchLastSection(False)
        header_view.resizeSection(0, 110)
        header_view.resizeSection(2, 120)
        header_view.setSectionResizeMode(1, QHeaderView.Stretch)
        snapshots_layout.addWidget(self.snapshots_table, 1)
        content.addWidget(snapshots_card)

        # Панель «Детали среза»
        details_card = ui_kit.Card()
        details_layout = QVBoxLayout(details_card)
        details_layout.setContentsMargins(10, 10, 10, 10)
        details_layout.setSpacing(6)
        details_title = QLabel('Детали среза')
        details_title.setObjectName('cardTitle')
        details_layout.addWidget(details_title)

        self.detail_model = ui_kit.TableModel(self._detail_columns(), [])
        self.detail_table = ui_kit.make_table(self.detail_model)
        detail_header = self.detail_table.horizontalHeader()
        detail_header.setStretchLastSection(False)
        detail_header.setSectionResizeMode(0, QHeaderView.Stretch)
        for i, width in ((1, 130), (2, 90), (3, 110), (4, 120), (5, 70)):
            detail_header.resizeSection(i, width)
        details_layout.addWidget(self.detail_table, 1)

        self.detail_summary = ui_kit.MutedLabel('Выберите срез')
        details_layout.addWidget(self.detail_summary)
        content.addWidget(details_card, 1)

        # Выбор строки слева — загрузка деталей (аналог <<TreeviewSelect>>).
        self.snapshots_table.selectionModel().currentRowChanged.connect(
            self._on_cut_row_changed)

        # Статус-бар
        self.status = ui_kit.MutedLabel('Готово')
        layout.addWidget(self.status)

    def _snapshot_columns(self):
        """Колонки списка срезов (скрытый cut_id в tk не нужен)."""
        return [
            {'header': 'Дата', 'key': 'date', 'align': 'center'},
            {'header': 'Счёт', 'key': 'account_name',
             'fmt': lambda v: v or 'Не указан'},
            {'header': 'Итого (₽)', 'key': 'portfolio_total_rub',
             'align': 'right', 'fmt': _fmt_money},
        ]

    def _detail_columns(self):
        """Колонки деталей среза."""
        return [
            {'header': 'Бумага', 'key': 'name_display'},
            {'header': 'Счёт', 'key': 'account_display'},
            {'header': 'Кол-во', 'key': 'quantity', 'align': 'center',
             'fmt': _fmt_qty},
            {'header': 'Цена на срез', 'key': 'current_price',
             'align': 'right', 'fmt': _fmt_money},
            {'header': 'Стоимость', 'key': 'value_rub', 'align': 'right',
             'fmt': _fmt_money},
            {'header': 'Доля', 'key': 'share', 'align': 'right',
             'fmt': _fmt_share},
        ]

    # -- обновление ---------------------------------------------------------------

    def refresh(self):
        """Обновить список срезов и детали выбранного среза."""
        cuts = [dict(cut) for cut in get_snapshots()]
        account_id = self._get_active_account_id()
        if account_id is not None:
            cuts = [c for c in cuts if c['account_id'] == account_id]

        self.snapshots_model.set_rows(cuts)
        count = len(cuts)
        self.snapshots_title.setText(f'Снимки ({count})')
        self.status.setText('Срезов нет' if not cuts else f'Срезов: {count}')

        # Сразу показываем детали первого среза, как в макете.
        if cuts:
            self.snapshots_table.selectRow(0)
        else:
            self._clear_details()

    def _on_cut_row_changed(self, current, _previous=None):
        """Выбор строки — показать детали соответствующего среза."""
        row = current.row() if current.isValid() else -1
        rows = self.snapshots_model.rows
        if 0 <= row < len(rows):
            self._load_details(rows[row])
        else:
            self._clear_details()

    def _load_details(self, cut):
        """Заполнить правую панель деталями среза."""
        assets = get_snapshot_assets(cut['id'])
        account_name = cut.get('account_name') or 'Не указан'
        portfolio_total = cut.get('portfolio_total_rub') or 0.0

        rows = []
        for asset in assets:
            row = dict(asset)
            row['name_display'] = asset['name'] or asset['ticker']
            row['account_display'] = account_name
            value = asset['value_rub'] or 0
            row['share'] = (value / portfolio_total * 100
                            if portfolio_total else 0.0)
            rows.append(row)
        self.detail_model.set_rows(rows)
        self.detail_summary.setText(
            f'Позиций: {len(assets)} · '
            f'Итого: {ui_kit.format_number(portfolio_total)} ₽')

    def _clear_details(self):
        """Очистить таблицу деталей."""
        self.detail_model.set_rows([])
        self.detail_summary.setText('Выберите срез')

    # -- сохранение среза ----------------------------------------------------------

    def _save_cut(self):
        """Сохранить срез портфеля (проверки и прогресс — в snapshot_guard)."""
        from snapshot_guard import save_snapshot_full
        result = save_snapshot_full(self, self._set_status)
        if result is None:
            return  # отменено
        self.refresh()

    def _set_status(self, text):
        """Статус-колбэк для snapshot_guard (аналог tk.StringVar.set)."""
        self.status.setText(text)

    # -- удаление среза ------------------------------------------------------------

    def _delete_cut(self):
        """Удалить выбранный срез."""
        indexes = self.snapshots_table.selectionModel().selectedRows()
        if not indexes:
            QMessageBox.warning(self, 'Внимание', 'Выберите срез для удаления')
            return

        cut = self.snapshots_model.rows[indexes[0].row()]
        snapshot_id = cut.get('id')
        if not snapshot_id:
            QMessageBox.critical(self, 'Ошибка',
                                 'Не удалось определить срез для удаления')
            return

        account_name = cut.get('account_name') or 'Не указан'
        if QMessageBox.question(
                self, 'Подтверждение',
                f'Удалить срез\n{account_name} от {cut["date"]}?') \
                != QMessageBox.Yes:
            return

        self._remove_cut_from_db(snapshot_id)
        QMessageBox.information(self, 'Успех', 'Срез удалён')
        self.refresh()

    def _remove_cut_from_db(self, snapshot_id):
        """Удалить срез и все его детали из БД (ON DELETE CASCADE)."""
        with db_write() as conn:
            conn.execute('DELETE FROM snapshots WHERE id = ?', (snapshot_id,))
