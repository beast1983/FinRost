"""Раздел «Активы» (Qt / PySide6).

Перенос assets_view.py (tkinter): таблица активов с группировкой по брокерам,
живой поиск набором прямо в таблице, мультивыделение, обновление цен в
фоновом потоке, диалоги Купить/Продать/Купон-Дивиденд/Редактировать,
сохранение среза (snapshot_guard уже перенесён на этапе 2.3).
Тексты сообщений и правила — как в tk-версии.

Отличия от tk-версии:
- таблица — QTableView + ui_kit.TableModel: 14 колонок, жёлтая строка при
  срабатывании лимита просадки (row_colors), цвет ячейки «Изм.%» по знаку
  (cell_colors); заголовки групп брокеров — строки модели kind='group':
  их рисует _GroupRowDelegate
  одной полосой на всю ширину таблицы (у QTableView нет объединения
  ячеек — setSpan есть только у QTableWidget): имя счёта слева,
  «Итого» (активы + кэш счёта, по числу group_total из модели) прижато к
  правому краю видимой области (при прокрутке не теряется), текст
  полужирный, фон BG темы (темнее фона строк в обеих темах); колонки
  «Стоимость», «НКД, ₽», «Лот», «Дата покупки» расширяются по содержимому,
  чтобы числа, лоты и даты не обрезались; несвежая цена отмечается ⚠ рядом
  с названием бумаги (подсказка содержит дату или причину отсутствия данных);
  групповые строки не участвуют в сортировке и остаются наверху групп;
- сортировка кликом по заголовку — по СЫРЫМ значениям (не по отформатированной
  строке) и внутри групп: заголовки брокеров остаются наверху своих групп,
  потому что % портфеля и «Итого» считаются по счёту;
- числа — с русскими разделителями (ui_kit.format_number); количество/лот —
  %g без хвостовых нулей;
- поиск: прикладной eventFilter на QApplication (как <Key> на окне в tk)
  + debounce QTimer 250 мс (в tk таблица перерисовывалась на каждое
  нажатие клавиши); Esc — сброс, Enter — первое совпадение, BackSpace —
  стереть символ, клик по строке при активном поиске — сброс и переход
  к активу; поля ввода и диалоги клавиши не перехватывают;
- обновление цен: QThread-воркер _PriceFetchWorker с сигналами (этап 4):
  статусы/направления/итоги доставляются в UI-поток queued-сигналами,
  прерывание — requestInterruption(); кнопка блокируется на время
  обновления, выделение восстанавливается по id (ui_kit.capture/restore_selection);
- диалоги — QDialog-классы (_BuyAssetDialog и др.); автоподсказки тикера —
  QCompleter (поиск по реестру с debounce 250 мс, как в tk);
- запятая в числовых полях вводится как точка (_NumEdit);
- кнопки операций — в один ряд двумя группами: сначала действия над
  активом, за ними (через визуальный отступ) операции над таблицей
  (при нехватке ширины вторая группа переносится целиком на следующую
  строку); «Изменить»/«Удалить» неактивны, пока не выделена строка
  актива; чекбокс сравнения со средней ценой — в строке статуса справа;
- дубликат тикера при покупке: «Да» переключает форму в режим докупки
  (в tk-версии после переключения некорректно падало в добавление нового
  актива — исправлено; «Нет» создаёт дубликат, «Отмена» закрывает диалог).
"""

import webbrowser
from datetime import datetime
from urllib.parse import quote

from PySide6.QtCore import (QEvent, QRect, QSize, Qt, QTimer, QThread, Signal,
                            QStringListModel)
from PySide6.QtGui import QColor, QFontMetrics, QPainter
from PySide6.QtWidgets import (QAbstractItemView, QAbstractSpinBox,
                               QApplication, QCheckBox, QComboBox, QCompleter,
                               QDialog, QDialogButtonBox, QFrame, QGridLayout,
                               QHBoxLayout, QLabel, QLineEdit, QMenu,
                               QMessageBox, QPlainTextEdit, QPushButton,
                               QStyle, QStyledItemDelegate, QTextEdit,
                               QVBoxLayout, QWidget)

import app_config
import ofz
import ui_kit
import ui_theme_qt
from snapshot_guard import get_assets_update_date
from api_client import (fetch_price, is_connected, _fetch_bond_static,
                        _fetch_share_static, fetch_ticker_static)
from database import (
    get_all_assets, add_asset, sell_asset, remove_asset, update_asset,
    update_asset_price, get_all_accounts, get_account, get_exchange_rates,
    get_asset, buy_more_asset, credit_coupon_or_dividend, get_currencies,
    get_ticker_info, search_ticker_names, update_ticker_name,
    update_ticker_from_moex, get_disabled_tickers, set_ticker_disabled,
    get_drawdown_settings, get_ofz_basket,
)

# Порядок типов внутри группы брокера (как в tk)
_TYPE_ORDER = {"etf": 0, "акция": 1, "облигация": 2}
# Типы, которые допускает реестр тикеров (asset_type в ticker_names)
_TYPE_UI_MAP = {'акция': 'акция', 'облигация': 'облигация', 'etf': 'etf'}

# Ширины колонок — как в tk-версии (под заголовки Segoe UI 9 bold).
# Нижняя база: колонки с суммами и датами (_CONTENT_FIT_HEADERS) после
# пересборки таблицы расширяются по содержимому (см. _fit_content_columns).
# Этап 0 (план PySide6): «Лот» 65→68, «НКД, ₽» 70→73 (+3 px),
# «Стоимость» 75→83 (замер по тексту «131 914,58»).
# Часть 2 «Спреда к ОФЗ»: «Спред к ОФЗ» — 90 px под заголовок.
# Точная настройка (30.12.2026): «Лот» 68→73 (+5), «Сред. цена» 92→87 (-5).
_COLUMN_WIDTHS = [120, 60, 80, 60, 60, 90, 60, 73, 87, 95, 83, 73, 90, 60]

# Колонки, минимальная ширина которых задаётся по содержимому: числа
# вида «131 914,58», лоты «1 000» и даты «2026-12-27» не должны
# обрезаться многоточием.
_CONTENT_FIT_HEADERS = ('Стоимость', 'НКД, ₽', 'Лот', 'Дата покупки')

# Панель операций: единая высота контролов и отступы между группами.
_TOOLBAR_H = 32      # высота кнопок и дропдауна ряда
_TOOLBAR_GAP = 24    # визуальный отступ между группами в одном ряду
_TOOLBAR_VGAP = 8    # вертикальный зазор при переносе второй группы

# Шестерёнка кнопки-меню в правом верхнем углу панели (Lucide «settings»:
# stroke-путь 24×24 в том же стиле, что SVG-иконки сайдбара).
_GEAR_SVG = (
    '<path d="M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25'
    'a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73'
    'l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73'
    'l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73'
    'V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25'
    'a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 2 0 0 0-.73-2.73'
    'l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73'
    'l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25'
    'a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z"/>'
    '<circle cx="12" cy="12" r="3"/>'
)


def _drawdown_alert(asset, avg, curr, currency, rates, dd):
    """Срабатывание любого включённого (>0) лимита просадки (кандидат на
    продажу).

    Акции/ETF: падение % от цены покупки ИЛИ падение ₽ за одну бумагу
    (в валюте цены, переведённой в рубли). Облигации: те же два ИЛИ
    критическая цена — текущая цена (% номинала) ≤ заданной. Цены в одном
    масштабе (валюта бумаги; облигации — % от номинала), поэтому
    сравниваются напрямую. Используется и «Активами» (жёлтая строка, А.5),
    и «Обзором» (карточка «Кандидаты на продажу»).
    """
    drop_pct = (avg - curr) / avg * 100.0
    fx = 1.0
    if currency == "USD":
        fx = rates.get("USD", 90.0)
    elif currency == "EUR":
        fx = rates.get("EUR", 100.0)
    elif currency == "CNY":
        fx = rates.get("CNY", 12.0)

    if asset["asset_type"] == "облигация":
        if dd['dd_bond_pct'] > 0 and drop_pct >= dd['dd_bond_pct']:
            return True
        if dd['dd_bond_money'] > 0:
            fv = asset["face_value"] or 1000
            if (avg - curr) / 100.0 * fv * fx >= dd['dd_bond_money']:
                return True
        if dd['dd_bond_critical'] > 0 and curr <= dd['dd_bond_critical']:
            return True
        return False

    # Акции и ETF
    if dd['dd_stock_pct'] > 0 and drop_pct >= dd['dd_stock_pct']:
        return True
    if dd['dd_stock_money'] > 0 and (avg - curr) * fx >= dd['dd_stock_money']:
        return True
    return False


def _fmt_dd(value):
    """Число лимита без лишних нулей: 20.0 → '20', 2.5 → '2.5'."""
    return f"{value:g}"


def _drawdown_label(dd):
    """Подпись чекбокса сравнения: активные (ненулевые) лимиты по типам."""
    stock_parts = []
    if dd['dd_stock_pct'] > 0:
        stock_parts.append(f"{_fmt_dd(dd['dd_stock_pct'])}%")
    if dd['dd_stock_money'] > 0:
        stock_parts.append(f"{_fmt_dd(dd['dd_stock_money'])}₽")
    bond_parts = []
    if dd['dd_bond_pct'] > 0:
        bond_parts.append(f"{_fmt_dd(dd['dd_bond_pct'])}%")
    if dd['dd_bond_money'] > 0:
        bond_parts.append(f"{_fmt_dd(dd['dd_bond_money'])}₽")
    if dd['dd_bond_critical'] > 0:
        bond_parts.append(f"≤{_fmt_dd(dd['dd_bond_critical'])} ном.")
    stock = " / ".join(stock_parts) or "—"
    bond = " / ".join(bond_parts) or "—"
    return f"Сравнение со средней (лимит: А {stock} / О {bond})"


def _fmt_qty(value):
    """Количество/лот: без хвостовых нулей (10.0 → '10', 2.5 → '2.5')."""
    return '%g' % float(value or 0)


def _fmt_rub_int(value):
    """Итого по счёту: целые рубли с разделителями ('1 234 567 ₽')."""
    return f'{value:,.0f}'.replace(',', ' ') + ' ₽'


def _parse_float(text):
    """float с запятой-разделителем (ValueError при мусоре)."""
    return float(str(text).strip().replace(',', '.'))


def _moex_url(asset):
    """Построить ссылку на страницу инструмента на сайте MOEX."""
    ticker = str(asset["ticker"] or "").strip()
    isin = asset["isin"] if "isin" in asset.keys() else None
    code = str(isin or ticker).strip()
    if not code:
        return None
    return "https://www.moex.com/ru/issue.aspx?code=" + quote(code, safe="")


def _asset_label(asset):
    """Подпись актива для списков результатов: «TICKER (Название)»."""
    ticker = asset["ticker"]
    name = asset["name"] if "name" in asset.keys() else None
    return f"{ticker} ({name})" if name else str(ticker)


class _NumEdit(QLineEdit):
    """Числовое поле: запятая вводится как точка (перенос _bind_comma_to_dot).

    Преобразование срабатывает и при вводе, и при вставке из буфера:
    в поле всегда число с точечным разделителем.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._fixing = False
        self.textChanged.connect(self._on_text_changed)

    def _on_text_changed(self, text):
        if self._fixing or ',' not in text:
            return
        self._fixing = True
        self.setText(text.replace(',', '.'))
        self.setCursorPosition(len(self.text()))
        self._fixing = False


class _AssetsTableModel(ui_kit.TableModel):
    """Модель таблицы активов: группы брокеров + сортировка внутри групп.

    Строки — dict с ключом 'kind': 'group' (заголовок брокера) или 'asset'.
    Клик по заголовку колонки сортирует строки ВНУТРИ каждой группы
    (заголовки групп остаются наверху), потому что % портфеля и «Итого»
    считаются по счёту и смешивать группы нельзя. Сортировка — по сырым
    значениям (числа и None упорядочены корректно, None всегда внизу);
    после set_rows() порядок текущей сортировки сохраняется.
    """

    def data(self, index, role=Qt.DisplayRole):
        # Колонки с display_key показывают заранее посчитанную строку
        # (стрелка направления, «нет данных»), а сортировка всё равно
        # идёт по ключу колонки (сырое значение). Подсказки (ToolTipRole,
        # В.3) обслуживает базовая TableModel по tooltip_key.
        if role == Qt.DisplayRole and index.isValid():
            col = self.columns[index.column()]
            display_key = col.get('display_key')
            if display_key:
                row = self.rows[index.row()]
                return ui_kit._cell(row, display_key)
        return super().data(index, role)

    def _apply_sort(self):
        """Отсортировать строки внутри групп; None — всегда внизу."""
        if self._sort_col is None:
            return
        col = self.columns[self._sort_col]
        keyfn = col.get('sort_key')

        def raw(row):
            value = ui_kit._cell(row, col['key'])
            if value is None:
                return None  # sort_key к None не применяем
            return keyfn(value) if keyfn is not None else value

        reverse = self._sort_order == Qt.DescendingOrder

        def sort_segment(segment):
            valued = [row for row in segment if raw(row) is not None]
            empty = [row for row in segment if raw(row) is None]
            valued.sort(key=lambda row: ui_kit._sort_wrap(raw(row)),
                        reverse=reverse)
            return valued + empty

        new_rows = []
        segment = []
        for row in self.rows:
            if row.get('kind') == 'group':
                if segment:
                    new_rows.extend(sort_segment(segment))
                    segment = []
                new_rows.append(row)
            else:
                segment.append(row)
        if segment:
            new_rows.extend(sort_segment(segment))
        self.rows = new_rows


class _GroupRowDelegate(QStyledItemDelegate):
    """Отрисовка групповых строк счетов: одна полоса на всю ширину таблицы.

    QTableView не поддерживает объединение ячеек (setSpan есть только у
    QTableWidget), поэтому «объединённую» строку рисует делегат: каждая
    видимая ячейка группы проводит полосу целиком — фон BG темы (темнее
    фона строк и в light, и в dark; при выделении — токен выбора, он же
    selection-background-color в QSS), имя счёта слева, «Итого» прижато к
    правому краю ВИДИМОЙ части таблицы (при прокрутке сумма не теряется и
    не обрезается краем окна), текст полужирный. Сумму делегат форматирует
    по сырому числу group_total из строки модели (не по ячейкам). Полоса
    перерисовывается на каждом paint-событии: обновление цен, сортировка
    и прокрутка не оставляют «залипших» состояний (аналог span'ов).
    """

    _MARGIN = 8  # отступ текста от края полосы (совпадает с padding QSS)
    _GAP = 16    # зазор между именем счёта и «Итого»

    def paint(self, painter, option, index):
        row = index.model().rows[index.row()]
        if row.get('kind') != 'group':
            super().paint(painter, option, index)
            return

        view = option.widget
        vp_width = view.viewport().width()
        # Полоса в координатах вьюпорта: от левого края контента (с учётом
        # прокрутки) на всю ширину — либо ширину контента, либо ширину
        # видимой области, чем больше (фон не оставляет разрывов).
        left = -view.horizontalScrollBar().value()
        width = max(sum(view.columnWidth(c)
                        for c in range(index.model().columnCount())),
                    vp_width)
        rect = QRect(left, option.rect.y(), width, option.rect.height())

        painter.save()
        painter.setRenderHint(QPainter.TextAntialiasing)
        if option.state & QStyle.State_Selected:
            bg = ui_theme_qt.ACCENT_SOFT
        else:
            bg = ui_theme_qt.BG
        painter.fillRect(rect, QColor(bg))

        font = option.font
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor(ui_theme_qt.TEXT_2))
        fm = QFontMetrics(font)

        # «Итого» прижато к правому краю видимой части: видно целиком
        # при любой прокрутке, за пределы таблицы не выходит.
        total = row.get('group_total') or 0.0
        total_text = f"Итого: {_fmt_rub_int(total)}" if total > 0 else ""
        tw = fm.horizontalAdvance(total_text) if total_text else 0
        if total_text:
            painter.drawText(
                QRect(vp_width - tw - self._MARGIN, rect.y(), tw,
                      rect.height()),
                Qt.AlignVCenter | Qt.AlignRight, total_text)

        # Имя счёта — слева (скроллится с контентом); правая граница
        # отодвинута от «Итого», чтобы текст не наезжал, а слишком
        # длинное имя укорачивается многоточием.
        name_x = left + self._MARGIN
        right_limit = vp_width - self._MARGIN
        if total_text:
            right_limit -= tw + self._GAP
        avail = right_limit - name_x
        if avail > 0:
            name = fm.elidedText(row.get('name') or "", Qt.ElideRight, avail)
            painter.drawText(QRect(name_x, rect.y(), avail, rect.height()),
                             Qt.AlignVCenter | Qt.AlignLeft, name)
        painter.restore()


class _TableFrame(QFrame):
    """Рамка вокруг таблицы + плавающая подсказка поиска (tk _search_hint)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.hint = QLabel(self)
        self.hint.setObjectName('searchHint')
        self.hint.hide()
        self._style_hint()

    def _style_hint(self):
        font = self.hint.font()
        font.setPointSize(int(ui_theme_qt.fonts().get('small', 9)))
        self.hint.setFont(font)
        self.hint.setStyleSheet(
            'QLabel#searchHint { background-color: %s; color: %s;'
            ' border: 1px solid %s; border-radius: 4px; padding: 3px 10px; }'
            % (ui_theme_qt.WARNING_SOFT, ui_theme_qt.TEXT, ui_theme_qt.BORDER))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place_hint()

    def _place_hint(self):
        self.hint.adjustSize()
        self.hint.move(max(0, self.width() - self.hint.width() - 12), 6)
        # Подсказка должна быть поверх таблицы: таблица создаётся позже и
        # закрыла бы её (в tk place() рисовал подсказку поверх).
        self.hint.raise_()


def _tool_button(text, variant, slot):
    """Кнопка панели операций — единая высота _TOOLBAR_H.

    У вариантов без рамки в QSS (primary/success) высота вышла бы на 2px
    меньше, чем у кнопок с рамкой; фикс выравнивает весь ряд.
    """
    btn = ui_kit.make_button(text, variant, slot)
    btn.setFixedHeight(_TOOLBAR_H)
    return btn


class _GearButton(QPushButton):
    """Квадратная кнопка-шестерёнка в правом верхнем углу панели операций.

    Клик открывает меню второстепенных операций («Перечитать» /
    «Изменить» / «Удалить» — перенесены сюда с панелей 01.01.2027).
    Шестерёнка рисуется в paintEvent, цвет обводки читается из темы в
    момент отрисовки (ui_kit.svg_renderer) — при смене темы не
    устаревает; рамка и hover — QSS (QPushButton#gearBtn в base.qss).
    """

    ICON_SIZE = 18

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('gearBtn')
        self.setFixedSize(_TOOLBAR_H, _TOOLBAR_H)
        self.setToolTip('Второстепенные операции: Перечитать / Изменить / '
                        'Удалить')

    def paintEvent(self, event):
        super().paintEvent(event)
        renderer = ui_kit.svg_renderer(_GEAR_SVG, ui_theme_qt.TEXT)
        size = self.ICON_SIZE
        x = (self.width() - size) // 2
        y = (self.height() - size) // 2
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        renderer.render(painter, QRect(x, y, size, size))


class _TwoGroupBar(QWidget):
    """Панель из двух групп контролов в один ряд.

    Первая группа прижата к левому краю, вторая идёт сразу за ней через
    визуальный отступ _TOOLBAR_GAP (правый край ряда остаётся свободным).
    Если ширины не хватает, вторая группа переносится ЦЕЛИКОМ на следующую
    строку — внутри групп переноса нет.

    Позиции расставляются вручную (в resizeEvent): у QHBoxLayout с двумя
    группами минимальная ширина — «группа + группа», окно не смогло бы
    сузиться и кнопки обрезались бы. minimumSizeHint панели — ширина
    самой широкой группы, поэтому окно свободно сужается до переноса.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._group_a = QWidget(self)
        row_a = QHBoxLayout(self._group_a)
        row_a.setContentsMargins(0, 0, 0, 0)
        row_a.setSpacing(6)
        self._group_b = QWidget(self)
        row_b = QHBoxLayout(self._group_b)
        row_b.setContentsMargins(0, 0, 0, 0)
        row_b.setSpacing(6)
        self._relayout()

    def add_a(self, widget):
        """Добавить контрол в первую (левую) группу."""
        self._group_a.layout().addWidget(widget)
        self._relayout()
        self.updateGeometry()

    def add_b(self, widget):
        """Добавить контрол во вторую группу (идёт за первой)."""
        self._group_b.layout().addWidget(widget)
        self._relayout()
        self.updateGeometry()

    def _group_sizes(self):
        """(ширина, высота) sizeHint каждой группы."""
        hint_a = self._group_a.sizeHint()
        hint_b = self._group_b.sizeHint()
        return hint_a.width(), hint_a.height(), hint_b.width(), hint_b.height()

    def _relayout(self):
        """Разложить группы: в один ряд либо переносом второй вниз."""
        wa, ha, wb, hb = self._group_sizes()
        one_row = wa + _TOOLBAR_GAP + wb <= self.width()
        if one_row:
            row_h = max(ha, hb)
            self._group_a.setGeometry(0, (row_h - ha) // 2, wa, ha)
            self._group_b.setGeometry(wa + _TOOLBAR_GAP, (row_h - hb) // 2,
                                      wb, hb)
            height = row_h
        else:
            self._group_a.setGeometry(0, 0, wa, ha)
            self._group_b.setGeometry(0, ha + _TOOLBAR_VGAP, wb, hb)
            height = ha + _TOOLBAR_VGAP + hb
        if self.height() != height:
            self.setFixedHeight(height)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._relayout()

    def sizeHint(self):
        wa, _ha, wb, _hb = self._group_sizes()
        return QSize(wa + _TOOLBAR_GAP + wb, self.height())

    def minimumSizeHint(self):
        wa, _ha, wb, _hb = self._group_sizes()
        return QSize(max(wa, wb), self.height())


class _PriceFetchWorker(QThread):
    """Фоновый поток обновления цен активов (этап 4).

    Сетевые запросы и запись цен — в потоке; UI не трогается: все
    результаты доставляются сигналами (queued-доставка в главный поток),
    прямых вызовов UI из потока нет. Прерывание — requestInterruption(),
    проверяется перед каждой сетевой попыткой.
    """

    status = Signal(str)              # «Обновление... i из N — ...»
    direction = Signal(int, object)   # (asset_id, направление ↑/↓/~/None)
    nointernet = Signal()             # нет сети — цены не обновлены
    done = Signal(object)             # (success, not_found, failed, skipped,
                                      #  auto_disabled, failed_names,
                                      #  not_found_names)
    failed_msg = Signal(str)          # необработанное исключение (страховка:
                                      # кнопка не должна залипнуть заблокированной)

    def __init__(self, assets, old_prices=None, parent=None):
        super().__init__(parent)
        self._assets = assets
        self._old_prices = old_prices or {}

    def run(self):
        try:
            self._run()
        except Exception as e:
            self.failed_msg.emit(str(e))

    def _run(self):
        assets = self._assets
        old_prices = self._old_prices
        total = len(assets)
        success = failed = not_found = skipped = auto_disabled = 0
        failed_names = []
        not_found_names = []
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        try:
            if not is_connected():
                self.nointernet.emit()
                return
        except Exception:
            self.nointernet.emit()
            return

        disabled_set = get_disabled_tickers()

        for i, asset in enumerate(assets, 1):
            if self.isInterruptionRequested():
                return

            asset_id = asset["id"]
            ticker = asset["ticker"]
            asset_type = asset["asset_type"]

            # Тикеры с флагом «Выкл» не запрашиваем (например, погашенные облигации)
            if ticker in disabled_set:
                skipped += 1
                self.status.emit(
                    f"Обновление... {i} из {total} — {ticker}: пропущен (выкл)")
                continue

            try:
                price, error = fetch_price(ticker, asset_type)

                if price is not None:
                    static_data = None
                    if asset_type == "облигация":
                        static_data = _fetch_bond_static(ticker)
                    elif asset_type == "акция":
                        static_data = _fetch_share_static(ticker, "TQBR")
                    elif asset_type == "etf":
                        static_data = _fetch_share_static(ticker, "TQTF")
                    if static_data:
                        fv = static_data.get("face_value") or (asset["face_value"] or 1000)
                        ls = static_data.get("lot_size") or 1
                        lv = fv * ls if fv and ls else fv
                        cp = static_data.get("coupon_percent")
                        aci = static_data.get("aci")
                        # ytm/matdate — для «Спреда к ОФЗ» (часть 2 плана):
                        # у облигации их возвращает _fetch_bond_static из того
                        # же ответа; у акций/ETF ключей нет → None → не пишем
                        update_asset_price(asset_id, price, now,
                                         face_value=fv, lot_size=ls, lot_value=lv,
                                         coupon_percent=cp, aci=aci,
                                         ytm=static_data.get("ytm"),
                                         matdate=static_data.get("matdate"))
                    else:
                        update_asset_price(asset_id, price, now)
                    success += 1
                    # Направление — только сигналом; общий словарь направлений
                    # трогает UI-поток в слоте _on_price_direction.
                    direction = AssetsView._calculate_price_direction(
                        old_prices.get(asset_id), price
                    )
                    self.direction.emit(asset_id, direction)
                    _msg = f"{ticker}: {price:.2f} ✓"
                elif error == "network":
                    failed += 1
                    failed_names.append(_asset_label(asset))
                    _msg = f"{ticker}: нет связи с биржей"
                elif error == "not_found":
                    not_found += 1
                    not_found_names.append(_asset_label(asset))
                    # Бумага снята с торгов — исключаем из дальнейших обновлений
                    set_ticker_disabled(ticker, True)
                    auto_disabled += 1
                    _msg = f"{ticker}: не найдено на бирже — выключен"
                else:
                    failed += 1
                    failed_names.append(_asset_label(asset))
                    _msg = f"{ticker}: ошибка - неизвестный тип актива"

            except Exception as e:
                failed += 1
                failed_names.append(_asset_label(asset))
                _msg = f"{ticker}: ошибка - {str(e)}"

            self.status.emit(
                f"Обновление... {i} из {total} — {_msg}")

        # Эталонные ОФЗ (часть 1 плана «Спред к ОФЗ»): тот же тихий цикл —
        # ошибки только в консоль, на сводку не влияют; работает и при
        # пустом списке активов (цикл нулевой длины, запрос всё равно уйдёт)
        ofz.update_ofz_data()

        self.done.emit((success, not_found, failed, skipped, auto_disabled,
                        failed_names, not_found_names))


class AssetsView(QWidget):
    """Вкладка управления активами."""

    def __init__(self, parent=None, controller=None):
        super().__init__(parent)
        self.controller = controller
        self.current_broker_id = None  # None = все брокеры
        # Начальный фильтр — выбранный счёт в сайдбаре (0/None → все),
        # как в tk: show_section вызывал set_broker(selected_account_id).
        if controller is not None:
            sel = getattr(controller, 'selected_account_id', 0) or 0
            self.current_broker_id = int(sel) if int(sel) > 0 else None
        self._search_text = ''         # запрос живого поиска
        self._dd = get_drawdown_settings()
        self._refresh_btn = None
        self._refresh_worker = None   # QThread-воркер обновления цен (или None)
        self._refresh_in_progress = False
        self._pending_selection = set()
        # Запасное состояние для использования вкладки без контроллера.
        self._local_price_directions = {}
        self._create_ui()
        # Уничтожение вкладки (clear_content при смене раздела) —
        # прерываем фоновое обновление (аналог <Destroy> в tk).
        self.destroyed.connect(lambda *_, **__: self._on_destroyed())
        self.refresh()

    def _on_destroyed(self):
        """Прервать фоновое обновление цен (аналог <Destroy> в tk).

        Воркер проверяет requestInterruption() между активами и завершается;
        сигналы в уничтоженный view уже не доставляются (соединения
        автоматически рвутся при уничтожении приёмника).
        """
        worker = getattr(self, '_refresh_worker', None)
        if worker is None:
            return
        try:
            if worker.isRunning():
                worker.requestInterruption()
        except RuntimeError:
            pass  # воркер уже удалён после finished (deleteLater)

    def set_broker(self, broker_id):
        """Установить текущего выбранного брокера."""
        self.current_broker_id = broker_id

    # -- создание интерфейса ---------------------------------------------------

    def _asset_columns(self):
        """Описание 14 колонок.

        key — сырое значение для сортировки; display_key — заранее
        посчитанная строка отображения (стрелка направления, «нет данных»,
        ⚠ у несвежей цены); tooltip_key — ключ строки с подсказкой ячейки
        (В.3: дата несвежей цены или причина отсутствия данных);
        fmt — формат числа при отсутствии display_key.
        «Изм.%» — изменение текущей цены относительно средней цены покупки:
        считается на лету при отрисовке, в БД не хранится (key — сырое
        число для сортировки, display_key — готовая строка для показа).
        «Спред к ОФЗ» — YTM облигации минус YTM эталонной кривой ОФЗ на её
        срок (часть 2 плана): тоже считается на лету; только рублёвые
        облигации, остальным — пустая ячейка (не «—»).
        """
        return [
            {'header': 'Бумага', 'key': 'name',
             'display_key': 'name_display', 'tooltip_key': 'fresh_tooltip'},
            {'header': 'Доля, %', 'key': 'pct_val',
             'display_key': 'pct_display', 'align': 'center'},
            {'header': 'Ставка %', 'key': 'coupon_val',
             'display_key': 'coupon_display', 'align': 'center'},
            {'header': 'Тип', 'key': 'asset_type', 'align': 'center'},
            {'header': 'Изм.%', 'key': 'chg_val',
             'display_key': 'chg_display', 'align': 'center'},
            {'header': 'Спред к ОФЗ', 'key': 'ofz_spread_val',
             'display_key': 'ofz_spread_display', 'align': 'center'},
            {'header': 'Кол-во', 'key': 'quantity', 'align': 'center',
             'fmt': _fmt_qty},
            {'header': 'Лот', 'key': 'lot_val',
             'display_key': 'lot_display', 'align': 'right'},
            {'header': 'Сред. цена', 'key': 'avg_price', 'align': 'right',
             'fmt': ui_kit.format_number},
            {'header': 'Текущая', 'key': 'current_price',
             'display_key': 'price_display', 'align': 'right'},
            {'header': 'Стоимость', 'key': 'total_value', 'align': 'right',
             'fmt': ui_kit.format_number},
            {'header': 'НКД, ₽', 'key': 'aci_val',
             'display_key': 'aci_display', 'align': 'right'},
            {'header': 'Дата покупки', 'key': 'purchase_date',
             'align': 'center'},
            {'header': 'Валюта', 'key': 'currency', 'align': 'center'},
        ]

    def _create_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        # Панель операций — один ряд из двух групп, разделённых визуальным
        # отступом: действия над активом, за ними операции над таблицей.
        # При нехватке ширины вторая группа переносится целиком на
        # следующую строку (_TwoGroupBar).
        self.toolbar = _TwoGroupBar()

        # Группа 1 — действия над активом.
        self.toolbar.add_a(_tool_button('Купить', 'success', self._buy_asset))
        self.toolbar.add_a(_tool_button('Продать', 'warning', self._sell_asset))
        self.toolbar.add_a(_tool_button('Купон/Дивиденд', 'success',
                                        self._credit))
        # «Изменить»/«Удалить» перенесены в меню шестерёнки справа вверху
        # (01.01.2027) — см. _gear_btn ниже.

        # Группа 2 — операции над таблицей (идёт за первой через отступ).
        self._refresh_btn = _tool_button('Обновить цены', 'info',
                                         self._refresh_prices)
        self.toolbar.add_b(self._refresh_btn)
        self._refresh_mode_combo = QComboBox()
        self._refresh_mode_combo.addItems(['Все цены', 'Выделенные'])
        self._refresh_mode_combo.setFixedHeight(_TOOLBAR_H)
        self.toolbar.add_b(self._refresh_mode_combo)
        self.toolbar.add_b(_tool_button('Сохранить срез', 'info',
                                        self._save_snapshot))

        # Шестерёнка в правом верхнем углу панели — второстепенные
        # операции, перенесённые сюда с панелей («Перечитать» из группы
        # таблиц и «Изменить»/«Удалить» из группы актива). «Изменить»/
        # «Удалить» активны только при выделенной строке актива
        # (selectionChanged → _update_row_actions).
        self._gear_btn = _GearButton()
        self._gear_menu = QMenu(self)
        self._gear_menu.addAction('Перечитать', self.refresh)
        self._gear_menu.addSeparator()
        self._gear_edit_action = self._gear_menu.addAction(
            'Изменить', self._edit_asset)
        self._gear_remove_action = self._gear_menu.addAction(
            'Удалить', self._remove_asset)
        self._gear_edit_action.setEnabled(False)
        self._gear_remove_action.setEnabled(False)
        self._gear_btn.clicked.connect(self._show_gear_menu)
        bar_row = QHBoxLayout()
        bar_row.setContentsMargins(0, 0, 0, 0)
        bar_row.setSpacing(8)
        bar_row.addWidget(self.toolbar, 1)
        bar_row.addWidget(self._gear_btn, 0, Qt.AlignTop)
        layout.addLayout(bar_row)

        # Таблица + плавающая подсказка поиска.
        self.model = _AssetsTableModel(self._asset_columns(), [],
                                       row_colors=self._row_colors,
                                       cell_colors=self._cell_colors)
        self.table = ui_kit.make_table(self.model, multi_select=True)
        # Групповые строки счетов рисует делегат одной полосой на всю
        # ширину таблицы (у QTableView нет setSpan — это метод QTableWidget).
        self.table.setItemDelegate(_GroupRowDelegate())
        # Выделение/снятие выделения включает и выключает «Изменить»/«Удалить».
        self.table.selectionModel().selectionChanged.connect(
            self._update_row_actions)
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        for i, width in enumerate(_COLUMN_WIDTHS):
            header.resizeSection(i, width)
        # Смена ширины → перераспределить излишек в «Бумагу»
        # (_sync_name_column_width). Отложенно на один проход цикла
        # событий: фильтр получает Resize раньше, чем QAbstractScrollArea
        # обновит вьюпорт; одиночный таймер заодно гасит пачку событий
        # в один вызов.
        self._name_sync_timer = QTimer(self)
        self._name_sync_timer.setSingleShot(True)
        self._name_sync_timer.timeout.connect(self._sync_name_column_width)
        # Сортировка при открытии вкладки — та, что пользователь выбрал
        # кликом по заголовку (сохраняется в app_config, см. _save_sort);
        # если не сохранялась — стандартная «Доля, %» по убыванию (А.6).
        # Индикатор на заголовке; строки модели сортируются внутри групп,
        # а set_rows при каждой пересборке сохраняет текущий порядок.
        # Сохраняем заголовок колонки, а не индекс: устойчиво к сдвигам
        # состава колонок; неизвестный заголовок — откат к стандартной.
        header.sortIndicatorChanged.connect(self._save_sort)
        saved = app_config.get_assets_sort()
        col_index = None
        if saved is not None:
            col_index = next((i for i, col in enumerate(self.model.columns)
                              if col['header'] == saved[0]), None)
        self._applying_sort = True  # программная установка — не сохранять
        if col_index is None:
            self.table.sortByColumn(1, Qt.DescendingOrder)
        else:
            self.table.sortByColumn(
                col_index,
                Qt.DescendingOrder if saved[1] else Qt.AscendingOrder)
        self._applying_sort = False
        self.table.doubleClicked.connect(lambda _=None: self._sell_asset())
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        # Поиск набором: клавиши перехватываем на уровне приложения (в tk
        # биндинг висел на окне — фильтр работает и когда фокус на кнопке),
        # клики — по viewport таблицы.
        self._app = QApplication.instance()
        if self._app is not None:
            self._app.installEventFilter(self)

        self.table_frame = _TableFrame()
        self.table_frame.body.addWidget(self.table, 1)
        layout.addWidget(self.table_frame, 1)

        # Debounce поиска: таблица перерисовывается не чаще раза
        # на 250 мс после последнего нажатия клавиши.
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(250)
        self._search_timer.timeout.connect(self.refresh)

        # Статус-бар: слева счётчик активов, справа переключатель сравнения
        # текущей цены со средней ценой покупки.
        status_row = QHBoxLayout()
        status_row.setSpacing(6)
        self.status = ui_kit.MutedLabel('Готово')
        status_row.addWidget(self.status)
        status_row.addStretch(1)
        self._compare_check = QCheckBox(_drawdown_label(get_drawdown_settings()))
        self._compare_check.setChecked(True)
        self._compare_check.toggled.connect(lambda _=False: self.refresh())
        status_row.addWidget(self._compare_check)
        layout.addLayout(status_row)

    def _row_colors(self, row, _index):
        """Цвета строк: заголовки групп и жёлтая строка просадки (А.5).

        Построчная покраска роста/падения (cmp_up/cmp_down) отменена —
        признак знака живёт в одной ячейке «Изм.%» (А.4, см. _cell_colors).
        """
        if row.get('kind') == 'group':
            return (ui_theme_qt.SURFACE_2, ui_theme_qt.TEXT_2)
        if row.get('cmp_tag') == 'drawdown_alert':
            return (ui_theme_qt.DRAWDOWN_ROW, ui_theme_qt.WARNING_TEXT)
        return None

    def _cell_colors(self, row, _index, col):
        """Цвета ячеек: «Изм.%» — по знаку (А.4, уточнение А.5),
        «Спред к ОФЗ» — по порогу спреда (часть 2 плана «Спред к ОФЗ»).

        «Изм.%»: положительное — зелёный оттенок, отрицательное — красный,
        ноль или пусто — без цвета. Красится только ячейка «Изм.%»,
        не строка.
        «Спред к ОФЗ»: пороги 3 / 8 / 20 п.п. — амбер / оранжевый / красный
        (решение Г: мягкие оттенки из палитры тем); отрицательный спред —
        без цвета: пороги ТЗ описывают риск-премию сверх кривой, а не
        доходность ниже кривой.
        На жёлтой строке просадки (А.5) цветного фона ячейки нет — фон
        тот же жёлтый, что и у строки, — но цвет текста сохраняется
        (по знаку у «Изм.%», по порогу у спреда).
        """
        if col.get('key') not in ('chg_val', 'ofz_spread_val'):
            return None
        if row.get('kind') != 'asset':
            return None
        if col.get('key') == 'ofz_spread_val':
            # Спред к ОФЗ: пороги 3 / 8 / 20 п.п. (этап 2.5 плана)
            s = row.get('ofz_spread_val')
            if s is None or s < 3:
                return None
            if s < 8:
                bg, fg = ui_theme_qt.WARNING_SOFT, ui_theme_qt.WARNING_TEXT
            elif s <= 20:
                bg, fg = (ui_theme_qt.SPREAD_HIGH_SOFT,
                          ui_theme_qt.SPREAD_HIGH_TEXT)
            else:
                bg, fg = ui_theme_qt.DANGER_SOFT, ui_theme_qt.DANGER
            if row.get('cmp_tag') == 'drawdown_alert':
                # А.5: жёлтый фон строки просадки главнее — фон ячейки
                # остаётся DRAWDOWN_ROW, цвет текста по порогу сохраняем
                return (ui_theme_qt.DRAWDOWN_ROW, fg)
            return (bg, fg)
        chg = row.get('chg_val')
        if chg is None or chg == 0:
            return None
        if row.get('cmp_tag') == 'drawdown_alert':
            # А.5: жёлтый фон строки сильнее — цветного фона ячейки нет,
            # цвет текста по знаку сохраняем.
            return (ui_theme_qt.DRAWDOWN_ROW,
                    ui_theme_qt.POSITIVE if chg > 0 else ui_theme_qt.DANGER)
        if chg > 0:
            return (ui_theme_qt.POSITIVE_SOFT, ui_theme_qt.POSITIVE)
        return (ui_theme_qt.DANGER_SOFT, ui_theme_qt.DANGER)

    def _set_status(self, text):
        self.status.setText(text)

    # -- вспомогательные --------------------------------------------------------

    def _get_account_name(self, account_id):
        """Получить имя счёта по ID."""
        if account_id is None:
            return "—"
        account = get_account(account_id)
        if not account:
            return "—"
        acct_num = account["account_number"] if "account_number" in account.keys() else ""
        if acct_num:
            return f'{account["name"]} · {acct_num}'
        return account["name"]

    def _get_currency_from_asset(self, asset):
        """Получить валюту актива (currency_code)."""
        if "currency_code" in asset.keys():
            return asset["currency_code"] or "RUB"
        return "RUB"

    @staticmethod
    def _calculate_price_direction(old_price, new_price):
        """Вернуть направление изменения цены: ↑, ↓ или ~."""
        try:
            old = float(old_price or 0)
            new = float(new_price)
        except (TypeError, ValueError):
            return None
        if old <= 0:
            return None

        change_pct = (new - old) / old * 100.0
        # Небольшой допуск исключает ошибки округления ровно на границе ±0,1%.
        epsilon = 1e-9
        if change_pct > 0.1 + epsilon:
            return "↑"
        if change_pct < -0.1 - epsilon:
            return "↓"
        return "~"

    def _get_price_directions(self):
        """Вернуть общий словарь направлений изменения цен."""
        if self.controller is None:
            return self._local_price_directions
        directions = getattr(self.controller, "price_directions", None)
        if directions is None:
            directions = {}
            self.controller.price_directions = directions
        return directions

    def _set_price_direction(self, asset_id, direction):
        """Сохранить направление после успешного обновления цены."""
        directions = self._get_price_directions()
        if direction is None:
            directions.pop(asset_id, None)
        else:
            directions[asset_id] = direction

    def _copy_text(self, text):
        """Скопировать текст в буфер обмена."""
        QApplication.clipboard().setText(str(text))

    def _open_on_moex(self, asset):
        """Открыть страницу актива на сайте MOEX."""
        url = _moex_url(asset)
        if not url:
            QMessageBox.warning(self, 'Внимание',
                                'Не удалось определить код инструмента')
            return
        webbrowser.open(url)

    def _is_price_stale(self, last_update_str):
        """Проверить, устарела ли цена (ей больше 1 дня или её нет)."""
        if not last_update_str:
            return True
        try:
            last_dt = datetime.strptime(last_update_str, "%Y-%m-%d %H:%M:%S")
            diff = datetime.now() - last_dt
            return diff.total_seconds() > 86400
        except (ValueError, TypeError):
            return True

    def _is_drawdown_alert(self, asset, avg, curr, currency, rates):
        """Обёртка над модульной функцией _drawdown_alert (лимиты из self._dd)."""
        return _drawdown_alert(asset, avg, curr, currency, rates, self._dd)

    # -- обновление таблицы ------------------------------------------------------

    def refresh(self):
        """Пересобрать таблицу: поиск, группировка по брокерам, подсветка."""
        self._dd = get_drawdown_settings()
        # Метка последнего цикла, в котором успешно записана хотя бы одна цена.
        cycle_ts = get_assets_update_date()

        # Загрузка данных.
        # При активном поиске — всегда по всем счетам (без учёта фильтра
        # слева), совпадение по вхождению подстроки в название или тикер.
        search_text = self._search_text.strip().lower()
        total_all = 0
        if search_text:
            assets = get_all_assets(None)
            total_all = len(assets)
            assets = [
                a for a in assets
                if search_text in (a["name"] or "").lower()
                or search_text in (a["ticker"] or "").lower()
            ]
        else:
            assets = get_all_assets(self.current_broker_id)

        rows = []
        if assets:
            # Получаем курсы валют и эталонную корзину ОФЗ (часть 2 плана
            # «Спред к ОФЗ»): один запрос корзины на всю перерисовку,
            # не на строку. Пустая корзина — колонка спреда пустая.
            rates = get_exchange_rates()
            basket = get_ofz_basket()
            price_directions = self._get_price_directions()

            # Группировка по брокерам
            grouped = {}
            for asset in assets:
                bid = asset["broker_id"]
                if bid not in grouped:
                    grouped[bid] = []
                grouped[bid].append(asset)

            # Отображение с группировкой (сортировка: None/0 в начало,
            # потом по ID)
            def sort_key(x):
                if x is None or x == 0:
                    return ""
                return str(x)

            for broker_id in sorted(grouped.keys(), key=sort_key):
                broker_assets = sorted(
                    grouped[broker_id],
                    key=lambda a: (
                        _TYPE_ORDER.get(a["asset_type"], 99),
                        (a["name"] or a["ticker"] or "").lower()
                    )
                )
                broker_name = self._get_account_name(broker_id)

                # Баланс счёта в рублях — для расчёта % портфеля
                # (активы + кэш по счёту)
                balance_rub = 0.0
                if broker_id:
                    acc = get_account(broker_id)
                    if acc:
                        bal = acc["balance"] or 0.0
                        acc_code = acc["currency_code"] or "RUB"
                        if acc_code == "USD":
                            bal *= rates.get("USD", 90.0)
                        elif acc_code == "EUR":
                            bal *= rates.get("EUR", 100.0)
                        elif acc_code == "CNY":
                            bal *= rates.get("CNY", 12.0)
                        balance_rub = bal

                # Первый проход: считаем total_rub каждого актива и собираем
                # поля отображения
                rendered = []
                group_assets_total = 0.0
                for asset in broker_assets:
                    row = self._render_asset_row(asset, rates,
                                                 price_directions,
                                                 basket=basket,
                                                 cycle_ts=cycle_ts)
                    rendered.append(row)
                    group_assets_total += row["total_value"]

                # Итого по портфелю счёта = стоимость активов + кэш на счёте
                portfolio_total = group_assets_total + balance_rub

                # Групповую строку рисрует _GroupRowDelegate одной полосой:
                # имя счёта слева, «Итого» (активы + кэш счёта) справа —
                # сумму делегат форматирует по числу group_total из модели.
                group_name = broker_name if broker_name != "—" else "Не указан"
                rows.append({'kind': 'group', 'id': None,
                             'name': group_name,
                             'name_display': group_name,
                             'group_total': portfolio_total})

                # Второй проход: % портфеля (доля стоимости в итоге счёта)
                for r in rendered:
                    if portfolio_total > 0:
                        pct = r["total_value"] / portfolio_total * 100.0
                        r["pct_display"] = f"{pct:.1f}%".replace('.', ',')
                        r["pct_val"] = pct
                    else:
                        r["pct_display"] = "—"
                        r["pct_val"] = None
                    rows.append(r)

        if not assets:
            self._set_status("Ничего не найдено" if search_text else "Нет активов")
        elif search_text:
            self._set_status(f"Найдено: {len(assets)} из {total_all} (поиск по всем счетам)")
        else:
            self._set_status(f"Всего активов: {len(assets)}")
        self.model.set_rows(rows)
        self._fit_content_columns()

    def _save_sort(self, column, order):
        """Запомнить сортировку в app_config — живёт между пересозданиями
        вкладки (переключение разделов) и между запусками приложения.

        sortIndicatorChanged срабатывает и на программный sortByColumn при
        создании вкладки — его глушит флаг _applying_sort: сохраняем только
        выбор пользователя, стандартная сортировка в конфиг не пишется.
        Недействительная колонка (сброс индикатора) — игнорируем.
        """
        if getattr(self, '_applying_sort', False):
            return
        if not 0 <= column < len(self.model.columns):
            return
        col = self.model.columns[column]
        app_config.set_assets_sort(col['header'], order == Qt.DescendingOrder)

    def _fit_content_columns(self):
        """Минимальная ширина колонок с суммами и датами — по содержимому.

        Числа вида «131 914,58», лоты «1 000» и даты «2026-12-27» не должны
        обрезаться многоточием: после пересборки таблицы каждая колонка из
        _CONTENT_FIT_HEADERS получает ширину самой широкой ячейки (замер
        шрифтом таблицы) + отступ ячейки. Только расширение: вручную
        расширенную пользователем колонку не сжимаем, _COLUMN_WIDTHS
        остаются нижней базой.
        """
        if not self.model.rows:
            return
        fm = QFontMetrics(self.table.font())
        header = self.table.horizontalHeader()
        # 16 px — обязательный горизонтальный padding ячейки (QSS
        # QTableView::item: 4px 8px); меньший запас обрезал бы текст.
        pad = 20  # + 4 px запаса на начертание шрифта
        for col_index, col in enumerate(self.model.columns):
            if col['header'] not in _CONTENT_FIT_HEADERS:
                continue
            need = 0
            for row_index in range(len(self.model.rows)):
                text = self.model.data(self.model.index(row_index, col_index))
                if text:
                    need = max(need, fm.horizontalAdvance(str(text)))
            if need + pad > header.sectionSize(col_index):
                header.resizeSection(col_index, need + pad)

    def _sync_name_column_width(self):
        """Гибкая колонка «Бумага»: забирает свободную ширину вьюпорта.

        Остальные колонки фиксированы (_COLUMN_WIDTHS + _fit_content_columns,
        stretchLastSection отключён), поэтому при расширении вьюпорта
        (свёрнутый сайдбар, разворот окна) справа от «Валюты» оставалась
        бы пустая полоса. Весь излишек уходит в первую колонку «Бумага»
        (предложение пользователя, 01.01.2027); при сужении она первой
        сжимается, но не ниже _COLUMN_WIDTHS[0] — дальше остаётся
        горизонтальный скроллбар, как и раньше.
        """
        header = self.table.horizontalHeader()
        total = sum(header.sectionSize(i) for i in range(header.count()))
        extra = self.table.viewport().width() - total
        if extra > 0:
            header.resizeSection(0, header.sectionSize(0) + extra)
        elif extra < 0:
            room = header.sectionSize(0) - _COLUMN_WIDTHS[0]
            if room > 0:
                header.resizeSection(0,
                                     header.sectionSize(0) - min(room, -extra))

    def _render_asset_row(self, asset, rates, price_directions, basket=None,
                          cycle_ts=None):
        """Посчитать строку отображения одного актива (первый проход refresh).

        basket — строки эталонной корзины ОФЗ (get_ofz_basket) для Spread
        «Спреда к ОФЗ»; None/пусто — колонка пустая у всех.
        cycle_ts — метка последнего успешного цикла обновления цен; используется
        для индикатора свежести вместо отдельной колонки с датой.
        """
        currency = self._get_currency_from_asset(asset)

        # Рассчитываем общую стоимость в рублях (по текущей цене)
        price_for_total = asset["current_price"] or asset["avg_price"]
        if asset["asset_type"] == "облигация":
            fv = asset["face_value"] or 1000
            total_rub = asset["quantity"] * price_for_total * fv / 100
        else:
            lot = asset["lot_size"] or 1
            total_rub = asset["quantity"] * lot * price_for_total
        if currency == "USD":
            total_rub *= rates.get("USD", 90.0)
        elif currency == "EUR":
            total_rub *= rates.get("EUR", 100.0)
        elif currency == "CNY":
            total_rub *= rates.get("CNY", 12.0)

        type_map = {"акция": "Акция", "облигация": "Облигация", "etf": "ETF"}
        display_type = type_map.get(asset["asset_type"], asset["asset_type"])

        # Название бумаги и индикатор свежести (В.3). ⚠ живёт только в
        # display_key, поэтому сортировка остаётся по сырому названию.
        name = asset["name"] or "—"
        current_price = asset["current_price"] or 0
        last_update = asset["last_update"]

        fresh_flag = current_price <= 0 or not last_update
        fresh_tooltip = "Нет данных по цене" if fresh_flag else None
        if not fresh_flag:
            price_date = last_update[:10].replace('-', '.')
            # Не обновлялась в последнем успешном цикле ИЛИ старше суток.
            if last_update != cycle_ts or self._is_price_stale(last_update):
                fresh_flag = True
                fresh_tooltip = f"Цена от {price_date}"
        name_display = f"⚠ {name}" if fresh_flag else name

        if current_price > 0:
            price_str = ui_kit.format_number(current_price)
        else:
            price_str = "нет данных"

        # Стрелка показывается только рядом с реальной текущей ценой.
        direction = price_directions.get(asset["id"])
        if current_price > 0 and direction:
            price_str = f"{price_str} {direction}"

        # Изм.% — изменение текущей цены относительно средней цены покупки:
        # (текущая − средняя) / средняя × 100. Считается на лету при
        # отрисовке, в БД не хранится; отрицательные — со знаком минус.
        # Нет средней или текущей цены — «—» (без цвета, см. А.4).
        avg_price = asset["avg_price"] or 0
        if avg_price > 0 and current_price > 0:
            chg_val = (current_price - avg_price) / avg_price * 100.0
            chg_display = f"{chg_val:.1f}".replace('.', ',')
        else:
            chg_val = None
            chg_display = "—"

        # Спред к ОФЗ (часть 2 плана): YTM облигации минус YTM эталонной
        # кривой ОФЗ на её срок до погашения (ofz.bond_spread — clamp и
        # линейная интерполяция). Считается на лету при отрисовке, в БД
        # не хранится. Только рублёвые облигации (решение В): у бумаг с
        # номиналом USD/EUR/CNY разность YTM смешивает валютную премию
        # с кредитной. Нет YTM/погашения/корзины — пустая ячейка (не «—»,
        # ТЗ п. 4); сортировка — по сырому числу, None внизу (модель).
        ofz_spread_val = None
        ofz_spread_display = None
        if asset["asset_type"] == "облигация" and currency == "RUB":
            ofz_spread_val = ofz.bond_spread(asset["current_ytm"],
                                             asset["matdate"], basket)
            if ofz_spread_val is not None:
                # Формат: «+2,1» / «-0,4» / «0,0» — 1 знак, запятая,
                # «+» у положительных; ноль — без знака (округление
                # −0,04 → «0,0», а не «-0,0»)
                rounded = round(ofz_spread_val, 1)
                if rounded > 0:
                    ofz_spread_display = f"+{rounded:.1f}".replace('.', ',')
                elif rounded < 0:
                    ofz_spread_display = f"{rounded:.1f}".replace('.', ',')
                else:
                    ofz_spread_display = "0,0"

        # Лот: для облигаций — стоимость (номинал × размер),
        # для акций/ETF — размер лота (штук)
        if asset["asset_type"] == "облигация":
            lot_value = asset["lot_value"] or 1000
            lot_display = ui_kit.format_number(lot_value) if lot_value > 0 else "—"
            lot_val = lot_value if lot_value > 0 else None
        else:
            lot_size = asset["lot_size"]
            lot_display = _fmt_qty(lot_size) if lot_size is not None else "—"
            lot_val = float(lot_size) if lot_size is not None else None

        # Купонная ставка
        cp = asset["coupon_percent"]
        coupon_display = ui_kit.format_number(cp) if cp is not None else "—"

        # НКД: сумма = НКД на одну бумагу × количество.
        # MOEX ISS отдаёт НКД в рублях (валюта торгов рынка облигаций)
        # даже для облигаций с долларовым/евро номиналом — без конвертации.
        aci = asset["aci_value"] if "aci_value" in asset.keys() else None
        if asset["asset_type"] == "облигация" and aci:
            aci_str = ui_kit.format_number(aci * asset["quantity"])
            aci_val = aci * asset["quantity"]
        else:
            aci_str = "—"
            aci_val = None

        # Кандидат на продажу — срабатывание любого включённого лимита
        # просадки: вся строка красится жёлтым (А.5). Цены в одном масштабе
        # (валюта бумаги; облигации — % от номинала), поэтому сравниваем
        # напрямую. Знак изменения цены живёт в ячейке «Изм.%» (А.4) —
        # построчная покраска роста/падения отменена.
        cmp_tag = None
        if self._compare_check.isChecked():
            avg = asset["avg_price"] or 0
            curr = asset["current_price"] or 0
            if avg > 0 and curr > 0:
                if self._is_drawdown_alert(asset, avg, curr, currency, rates):
                    cmp_tag = 'drawdown_alert'

        return {
            'kind': 'asset',
            'id': asset["id"],
            'name': name,
            'name_display': name_display,
            'fresh_tooltip': fresh_tooltip,
            'pct_display': None,
            'pct_val': None,
            'coupon_display': coupon_display,
            'coupon_val': cp,
            'asset_type': display_type,
            'chg_display': chg_display,
            'chg_val': chg_val,
            'ofz_spread_display': ofz_spread_display,
            'ofz_spread_val': ofz_spread_val,
            'quantity': asset["quantity"],
            'lot_display': lot_display,
            'lot_val': lot_val,
            'avg_price': asset["avg_price"],
            'current_price': asset["current_price"],
            'price_display': price_str,
            'total_value': total_rub,
            'aci_display': aci_str,
            'aci_val': aci_val,
            'purchase_date': asset["purchase_date"],
            'currency': currency,
            'cmp_tag': cmp_tag,
        }

    # -- поиск набором ------------------------------------------------------------

    # Виджеты, где клавиатура нужна для ввода, — там не перехватываем
    # (аналог _EDITABLE_CLASSES в tk; комбобоксы навигируются клавишами
    # и в tk, и здесь пропускаются целиком).
    _EDITABLE_WIDGETS = (QLineEdit, QComboBox, QAbstractSpinBox,
                         QPlainTextEdit, QTextEdit)

    def eventFilter(self, obj, event):
        """Прикладной фильтр: живой поиск набором + клики по таблице.

        Клавиши перехватываем только внутри главного окна и не в полях
        ввода: в tk биндинг <Key> висел на окне приложения, а диалоги —
        отдельные Toplevel'ы; здесь то же самое даёт w.window() !=
        self.window() для диалогов и попапов.
        """
        etype = event.type()
        if etype == QEvent.Type.KeyPress:
            if self._on_app_key(obj, event):
                return True
        elif etype == QEvent.Type.MouseButtonRelease:
            if (obj is self.table.viewport()
                    and event.button() == Qt.LeftButton
                    and self._on_table_click(event)):
                return True
        elif etype == QEvent.Type.Resize and obj is self.table:
            # Смена ширины (свёрнутый/развёрнутый сайдбар, разворот окна) —
            # свободное место уходит в колонку «Бумага», чтобы справа от
            # последней колонки не оставалось пустой полосы. Вызов отложим:
            # на этом моменте вьюпорт таблицы ещё старой ширины.
            self._name_sync_timer.start(0)
        return super().eventFilter(obj, event)

    def _on_app_key(self, w, event):
        """Набор текста: живой фильтр; BackSpace — стереть; Esc — сброс.

        Enter выделяет первое совпадение. Стрелки, PgUp/PgDn и Ctrl-комбинации
        не перехватываются — обычная навигация сохраняется.

        w — виджет-получатель события (аргумент eventFilter): у QKeyEvent
        в PySide6 нет widget(), а фокусный виджет — это получатель события.
        """
        if not isinstance(w, QWidget):
            return False
        if w.window() is not self.window():
            return False  # диалог/попап — не наше окно
        if isinstance(w, self._EDITABLE_WIDGETS):
            return False  # клавиатура нужна для ввода
        return self._on_table_key(event)

    def _on_table_key(self, event):
        """Набор текста: живой фильтр; BackSpace — стереть; Esc — сброс.

        Enter выделяет первое совпадение. Стрелки, PgUp/PgDn и Ctrl-комбинации
        не перехватываются — обычная навигация сохраняется.
        """
        if event.modifiers() & Qt.ControlModifier:
            return False  # только Ctrl не перехватываем (Alt может «залипать»)
        key = event.key()
        if key == Qt.Key_Escape:
            if self._search_text:
                self._set_search('')
                return True
            return False
        if key in (Qt.Key_Return, Qt.Key_Enter):
            if self._search_text:
                self._focus_first_match()
                return True
            return False
        if key == Qt.Key_Backspace:
            if self._search_text:
                self._set_search(self._search_text[:-1])
                return True
            return False
        text = event.text()
        if len(text) == 1 and text.isprintable():
            self._set_search(self._search_text + text)
            return True
        return False

    def _on_table_click(self, event):
        """Клик по активу при включённом поиске: сбросить фильтр и перейти
        к активу. True — событие обработано (не давать таблице выделить
        строку в устаревшей модели)."""
        if not self._search_text:
            return False
        index = self.table.indexAt(event.pos())
        if not index.isValid():
            return False
        row = self.model.rows[index.row()]
        if row.get('kind') != 'asset':
            return False  # заголовок группы или пустое место
        asset_id = row['id']
        self._search_timer.stop()
        self._set_search('')
        self.refresh()
        self._focus_asset_row(asset_id)
        return True

    def _set_search(self, text):
        """Изменение запроса: подсказка сразу, таблица — с задержкой 250 мс."""
        self._search_text = text
        if text:
            self.table_frame.hint.setText(f"Поиск: {text}   Esc — сброс")
            self.table_frame.hint.show()
            self.table_frame._place_hint()
        else:
            self.table_frame.hint.hide()
        self._search_timer.start()

    def _focus_asset_row(self, asset_id):
        """Выделить строку актива и прокрутить таблицу к ней."""
        for row, item in enumerate(self.model.rows):
            if item.get('id') == asset_id:
                self.table.selectRow(row)
                self.table.scrollTo(self.model.index(row, 0),
                                    QAbstractItemView.PositionAtCenter)
                return

    def _focus_first_match(self):
        """Enter в поиске — выделить первое совпадение в таблице."""
        for row, item in enumerate(self.model.rows):
            if item.get('kind') == 'asset':
                self.table.selectRow(row)
                self.table.scrollTo(self.model.index(row, 0),
                                    QAbstractItemView.PositionAtCenter)
                return

    # -- контекстное меню ----------------------------------------------------------

    def _show_context_menu(self, pos):
        """Контекстное меню строки под курсором (только строки активов)."""
        index = self.table.indexAt(pos)
        if not index.isValid():
            return
        row = self.model.rows[index.row()]
        if row.get('kind') != 'asset':
            return  # заголовок группы или служебная строка

        # Правый клик должен работать с строкой под курсором,
        # даже если раньше была выбрана другая строка.
        self.table.selectRow(index.row())
        asset = get_asset(row['id'])
        if not asset:
            return

        menu = QMenu(self.table)
        menu.addAction('Копировать название',
                       lambda: self._copy_text(asset["name"] or ""))
        menu.addAction('Копировать тикер',
                       lambda: self._copy_text(asset["ticker"]))
        menu.addAction('Открыть на MOEX',
                       lambda: self._open_on_moex(asset))
        menu.exec(self.table.viewport().mapToGlobal(pos))

    # -- выбор строк -----------------------------------------------------------------

    def _update_row_actions(self, *_):
        """Включить пункты меню шестерёнки «Изменить»/«Удалить», только
        если среди выделенных строк есть актив (заголовок группы брокера
        активом не считается)."""
        has_asset = False
        for index in self.table.selectionModel().selectedRows():
            if (0 <= index.row() < len(self.model.rows)
                    and self.model.rows[index.row()].get('kind') == 'asset'):
                has_asset = True
                break
        self._gear_edit_action.setEnabled(has_asset)
        self._gear_remove_action.setEnabled(has_asset)

    def _show_gear_menu(self):
        """Меню второстепенных операций под кнопкой-шестерёнкой."""
        self._gear_menu.exec(
            self._gear_btn.mapToGlobal(self._gear_btn.rect().bottomLeft()))

    def _require_asset(self, warn_text, err_text):
        """Первый выделенный актив как sqlite3.Row; иначе None + сообщение.

        Перенос проверок «выбрана строка / распознан актив» из кнопочных
        обработчиков tk: заголовок группы активом не является, удалённый
        из БД — «Актив не найден».
        """
        indexes = self.table.selectionModel().selectedRows()
        if not indexes:
            QMessageBox.warning(self, 'Внимание', warn_text)
            return None
        row = self.model.rows[indexes[0].row()]
        asset_id = row.get('id') if row.get('kind') == 'asset' else None
        if not asset_id:
            QMessageBox.critical(self, 'Ошибка', err_text)
            return None
        asset = get_asset(asset_id)
        if not asset:
            QMessageBox.critical(self, 'Ошибка', 'Актив не найден')
        return asset

    # -- обновление цен (фоновый поток) ----------------------------------------------

    def _refresh_prices(self):
        """Асинхронное обновление цен в фоновом потоке."""
        if self._refresh_in_progress:
            return

        if self._refresh_mode_combo.currentText() == "Выделенные":
            assets = []
            for index in self.table.selectionModel().selectedRows():
                row = self.model.rows[index.row()]
                if row.get('kind') != 'asset':
                    continue
                asset = get_asset(row['id'])
                if asset:
                    assets.append(asset)
            if not assets:
                QMessageBox.warning(self, 'Внимание',
                                    "Выберите актив(ы) для обновления цен")
                return
        else:
            assets = get_all_assets(self.current_broker_id)
            if not assets:
                QMessageBox.information(self, 'Информация',
                                        "Нет активов для обновления цен")
                return

        # Запоминаем выделение — восстановим после пересборки таблицы.
        self._pending_selection = ui_kit.capture_selection(self.table)

        # Сохраняем старые цены для сравнения после записи нового значения.
        old_prices = {
            asset["id"]: asset["current_price"] or 0.0
            for asset in assets
        }

        self._refresh_in_progress = True

        self._refresh_btn.setEnabled(False)
        self._set_status("Подготовка обновления...")

        # QThread-воркер (этап 4): результаты — только через сигналы
        # (queued-доставка в главный поток), прямых вызовов UI из потока нет.
        worker = _PriceFetchWorker(assets, old_prices)
        worker.status.connect(self._set_status)
        worker.direction.connect(self._on_price_direction)
        worker.nointernet.connect(self._on_refresh_nointernet)
        worker.done.connect(self._on_refresh_done)
        worker.failed_msg.connect(self._on_refresh_failed)
        worker.finished.connect(worker.deleteLater)
        self._refresh_worker = worker
        worker.start()

    def _on_price_direction(self, asset_id, direction):
        """Применить направление изменения цены (сигнал воркера, UI-поток)."""
        self._set_price_direction(asset_id, direction)

    def _on_refresh_nointernet(self):
        """Сигнал «нет сети»: статус + предупреждение, цены не тронуты."""
        self._finish_refresh()
        self._set_status("Нет интернета. Используются сохранённые цены.")
        self.refresh()
        ui_kit.restore_selection(self.table, self._pending_selection)
        QMessageBox.warning(
            self, 'Нет интернета',
            "Подключение к интернету отсутствует. "
            "Будут показаны последние сохранённые цены.")

    def _on_refresh_done(self, result):
        """Сигнал «готово»: перерисовать таблицу и показать итог."""
        (success, not_found, failed, skipped, auto_disabled,
         failed_names, not_found_names) = result
        self._finish_refresh()
        self.refresh()
        ui_kit.restore_selection(self.table, self._pending_selection)
        result_msg = f"Успешно: {success}"
        if not_found > 0:
            result_msg += f", не найдено: {not_found}"
            if auto_disabled > 0:
                result_msg += f" (выключено: {auto_disabled})"
        if skipped > 0:
            result_msg += f", пропущено (выкл): {skipped}"
        if failed > 0:
            result_msg += f", ошибок: {failed}"
        not_updated = not_found_names + failed_names
        if not_updated:
            result_msg += "\n\nНе обновились:\n" + "\n".join(not_updated)
        QMessageBox.information(self, 'Результат', result_msg)

    def _on_refresh_failed(self, msg):
        """Страховка: необработанное исключение в воркере — снять блокировку."""
        self._finish_refresh()
        self._set_status("Ошибка обновления цен")
        QMessageBox.critical(self, 'Ошибка',
                             f"Не удалось обновить цены:\n{msg}")

    def _finish_refresh(self):
        """Снять блокировку кнопки обновления."""
        self._refresh_in_progress = False
        self._refresh_btn.setEnabled(True)

    # -- кнопки операций ----------------------------------------------------------------

    def _save_snapshot(self):
        """Сохранить срез портфеля."""
        from snapshot_guard import save_snapshot_full
        result = save_snapshot_full(self, self._set_status)
        if result is None:
            return  # отменено
        self.refresh()

    def _remove_asset(self):
        """Удаление актива."""
        asset = self._require_asset('Выберите актив для удаления',
                                    'Не удалось определить актив для удаления')
        if asset is None:
            return
        ticker = asset["ticker"]

        if QMessageBox.question(
                self, 'Подтверждение',
                f"Удалить актив {ticker}?") != QMessageBox.Yes:
            return
        remove_asset(asset["id"])
        QMessageBox.information(self, 'Успех', f"Актив {ticker} удалён")
        self.refresh()

    def _edit_asset(self):
        """Открытие формы редактирования актива."""
        asset = self._require_asset('Выберите актив для редактирования',
                                    'Не удалось определить актив')
        if asset is None:
            return
        dialog = _EditAssetDialog(asset, self)
        if dialog.exec():
            self.refresh()

    def _sell_asset(self):
        """Открытие формы продажи актива."""
        indexes = self.table.selectionModel().selectedRows()
        asset = self._require_asset('Выберите актив для продажи',
                                    'Не удалось определить актив для продажи')
        if asset is None:
            return
        # Название из таблицы (в tk бралось из первой колонки выделенной строки)
        name_display = asset["name"] or "—"
        if indexes:
            row = self.model.rows[indexes[0].row()]
            if row.get('kind') == 'asset':
                name_display = row.get('name') or name_display
        account_name = (self._get_account_name(asset["broker_id"])
                        if asset["broker_id"] else "—")
        dialog = _SellAssetDialog(asset, name_display, account_name, self)
        if dialog.exec():
            self.refresh()

    def _credit(self):
        """Зачисление купона или дивиденда по активу."""
        asset = self._require_asset('Выберите актив',
                                    'Не удалось определить актив')
        if asset is None:
            return
        if not asset["broker_id"]:
            QMessageBox.warning(
                self, 'Внимание',
                "Сначала привяжите актив к счёту через форму редактирования")
            return
        account_name = self._get_account_name(asset["broker_id"])
        dialog = _CreditDialog(asset, account_name, self)
        if dialog.exec():
            self.refresh()

    def _buy_asset(self):
        """Открытие формы покупки нового или докупки существующего актива."""
        # Если строка выделена — предложим этот актив для докупки.
        preselect_id = None
        for index in self.table.selectionModel().selectedRows():
            row = self.model.rows[index.row()]
            if row.get('kind') == 'asset':
                preselect_id = row['id']
                break
        dialog = _BuyAssetDialog(preselect_id, self)
        if dialog.exec():
            self.refresh()


# ---------------------------------------------------------------------------
# Диалоги операций над активами
# ---------------------------------------------------------------------------

def _asset_currency(asset):
    """Валюта актива (currency_code); RUB по умолчанию."""
    if "currency_code" in asset.keys():
        return asset["currency_code"] or "RUB"
    return "RUB"


def _account_choice():
    """Список счетов для комбобокса: «Не указан» + варианты и словарь отображение."""
    options = {}
    for a in get_all_accounts():
        acct_num = a["account_number"] if "account_number" in a.keys() else ""
        display = f'{a["name"]} · {acct_num}' if acct_num else a["name"]
        options[display] = a["id"]
    return ["Не указан"] + list(options.keys()), options


def _parse_purchase_date(value):
    """Дата из строки даты покупки (несколько форматов); сегодня, если не распознана."""
    if value:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                return datetime.strptime(value, fmt).date()
            except (ValueError, TypeError):
                continue
        try:
            return datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
        except (ValueError, TypeError):
            pass
    return datetime.now().date()


class _EditAssetDialog(QDialog):
    """Форма редактирования актива (tk _edit_asset)."""

    def __init__(self, asset, parent=None):
        super().__init__(parent)
        self.asset_id = asset["id"]
        self.setWindowTitle(f"Редактировать {asset['ticker']}")

        grid = QGridLayout(self)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        row = 0

        self.name_edit = QLineEdit(
            (asset["name"] if "name" in asset.keys() else "") or "")
        grid.addWidget(QLabel('Название'), row, 0)
        grid.addWidget(self.name_edit, row, 1)
        row += 1

        self.ticker_edit = QLineEdit(asset["ticker"])
        grid.addWidget(QLabel('Код ценной бумаги'), row, 0)
        grid.addWidget(self.ticker_edit, row, 1)
        row += 1

        self.type_combo = QComboBox()
        self.type_combo.addItems(['акция', 'облигация', 'etf'])
        self.type_combo.setCurrentText(asset["asset_type"])
        grid.addWidget(QLabel('Тип'), row, 0)
        grid.addWidget(self.type_combo, row, 1)
        row += 1

        self.currency_combo = QComboBox()
        self.currency_combo.addItems([c["code"] for c in get_currencies()])
        self.currency_combo.setCurrentText(_asset_currency(asset))
        grid.addWidget(QLabel('Валюта'), row, 0)
        grid.addWidget(self.currency_combo, row, 1)
        row += 1

        self._account_choices, self._account_options = _account_choice()
        self.account_combo = QComboBox()
        self.account_combo.addItems(self._account_choices)
        account_id_val = (asset["broker_id"]
                          if "broker_id" in asset.keys() else None)
        if account_id_val:
            for display, aid in self._account_options.items():
                if aid == account_id_val:
                    self.account_combo.setCurrentText(display)
                    break
        grid.addWidget(QLabel('Счёт'), row, 0)
        grid.addWidget(self.account_combo, row, 1)
        row += 1

        self.qty_edit = _NumEdit(str(asset["quantity"]))
        grid.addWidget(QLabel('Количество'), row, 0)
        grid.addWidget(self.qty_edit, row, 1)
        row += 1

        self.price_edit = _NumEdit(str(asset["avg_price"]))
        grid.addWidget(QLabel('Цена покупки'), row, 0)
        grid.addWidget(self.price_edit, row, 1)
        row += 1

        self.date_edit = ui_kit.make_date_edit(
            _parse_purchase_date(asset["purchase_date"]))
        grid.addWidget(QLabel('Дата покупки'), row, 0)
        grid.addWidget(self.date_edit, row, 1)
        row += 1

        grid.addWidget(
            ui_kit.make_button_box([
                ('Сохранить', 'success', self._on_save,
                 QDialogButtonBox.AcceptRole),
                ('Отмена', 'secondary', self.reject,
                 QDialogButtonBox.RejectRole),
            ]), row, 0, 1, 2)

        grid.setColumnStretch(1, 1)
        self.resize(420, self.sizeHint().height())

    def _on_save(self):
        try:
            quantity = _parse_float(self.qty_edit.text())
            price = _parse_float(self.price_edit.text())
        except ValueError:
            QMessageBox.critical(self, 'Ошибка', 'Некорректный ввод чисел')
            return

        ticker_new = self.ticker_edit.text().strip()
        name = self.name_edit.text().strip()
        asset_type = self.type_combo.currentText()
        currency = self.currency_combo.currentText()

        if not ticker_new or not name or quantity <= 0 or price <= 0:
            QMessageBox.critical(self, 'Ошибка',
                                 'Заполните все поля корректно (название обязательно)')
            return

        account_name = self.account_combo.currentText()
        account_id = (None if account_name == "Не указан"
                      else self._account_options.get(account_name))
        purchase_date = self.date_edit.date().toString('yyyy-MM-dd')

        update_asset(self.asset_id, ticker_new, asset_type, quantity, price,
                     purchase_date, broker_id=account_id, name=name,
                     currency_code=currency)
        QMessageBox.information(self, 'Успех', f'Актив {ticker_new} обновлён')
        self.accept()


class _SellAssetDialog(QDialog):
    """Форма продажи актива (tk _sell_asset).

    info-блок как в tk: код, название, количество, счёт, валюта, средняя
    цена и стоимость в рублях (по текущей цене, с пересчётом по курсам).
    """

    def __init__(self, asset, name_display, account_name, parent=None):
        super().__init__(parent)
        self.asset = asset
        self.setWindowTitle(f"Продать {asset['ticker']}")

        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        # Информация об активе + стоимость в рублях
        currency = _asset_currency(asset)
        quantity = asset["quantity"]
        avg_price = asset["avg_price"] or 0
        rates = get_exchange_rates()
        current_price = asset["current_price"] or avg_price
        ls = asset["lot_size"] if asset["lot_size"] and asset["lot_size"] > 0 else 1
        if asset["asset_type"] == "облигация":
            fv = asset["face_value"] or 1000
            total_rub = quantity * current_price * fv / 100
        else:
            total_rub = quantity * ls * current_price
        if currency == "USD":
            total_rub *= rates.get("USD", 90.0)
        elif currency == "EUR":
            total_rub *= rates.get("EUR", 100.0)
        elif currency == "CNY":
            total_rub *= rates.get("CNY", 12.0)

        info = QLabel(
            f"Код: {asset['ticker']}\n"
            f"Название: {name_display}\n"
            f"Количество: {_fmt_qty(quantity)}\n"
            f"Счёт: {account_name}\n"
            f"Валюта: {currency}\n"
            f"Средняя цена: {avg_price:.2f}\n"
            f"Стоимость: {total_rub:.2f} ₽")
        layout.addWidget(info)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        grid.addWidget(QLabel('Цена продажи'), 0, 0)
        self.price_edit = _NumEdit()
        grid.addWidget(self.price_edit, 0, 1)
        grid.addWidget(QLabel('Дата продажи'), 1, 0)
        self.date_edit = ui_kit.make_date_edit(datetime.now().date())
        grid.addWidget(self.date_edit, 1, 1)
        grid.addWidget(QLabel('Количество'), 2, 0)
        qty_row = QHBoxLayout()
        self.qty_edit = _NumEdit()
        qty_row.addWidget(self.qty_edit, 1)
        qty_row.addWidget(ui_kit.make_button('Все', 'secondary', self._sell_all))
        grid.addLayout(qty_row, 2, 1)
        layout.addLayout(grid)

        layout.addWidget(
            ui_kit.make_button_box([
                ('Продать', 'warning', self._on_sell,
                 QDialogButtonBox.AcceptRole),
                ('Отмена', 'secondary', self.reject,
                 QDialogButtonBox.RejectRole),
            ]))

        grid.setColumnStretch(1, 1)
        self.resize(420, self.sizeHint().height())

    def _sell_all(self):
        self.qty_edit.setText(str(self.asset["quantity"]))

    def _on_sell(self):
        quantity = self.asset["quantity"]
        try:
            sell_price = _parse_float(self.price_edit.text())
        except ValueError:
            QMessageBox.critical(self, 'Ошибка', 'Некорректный ввод')
            return

        qty_text = self.qty_edit.text().strip()
        if not qty_text:
            QMessageBox.critical(self, 'Ошибка', 'Введите количество для продажи')
            return
        try:
            sold_qty = _parse_float(qty_text)
        except ValueError:
            QMessageBox.critical(self, 'Ошибка', 'Некорректный ввод')
            return
        if sold_qty <= 0:
            QMessageBox.critical(self, 'Ошибка', 'Количество должно быть больше 0')
            return
        if sold_qty > quantity + 0.0001:
            QMessageBox.critical(self, 'Ошибка',
                                 f'Недостаточно: доступно {_fmt_qty(quantity)}')
            return

        sell_date = self.date_edit.date().toString('yyyy-MM-dd')
        result, success, msg = sell_asset(self.asset["id"], sell_price,
                                          sell_date, quantity=sold_qty)
        if success:
            QMessageBox.information(self, 'Успех', str(msg))
            self.accept()
        else:
            # В tk ошибка продажи молча игнорировалась; показываем причину.
            QMessageBox.critical(self, 'Ошибка', str(msg))


class _CreditDialog(QDialog):
    """Форма зачисления купона или дивиденда (tk _credit).

    Тип по умолчанию зависит от типа актива: облигация → «купон»,
    остальное → «дивиденд». Актив уже привязан к счёту (проверка в
    AssetsView._credit до открытия диалога).
    """

    def __init__(self, asset, account_name, parent=None):
        super().__init__(parent)
        self.asset = asset
        ticker = asset["ticker"]
        self.setWindowTitle(f"Купон/Дивиденд: {ticker}")

        account = get_account(asset["broker_id"])

        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        # Информация об активе и счёте
        name = asset["name"] if "name" in asset.keys() else ticker
        curr = asset["currency_code"]
        if not curr:
            if account is not None and account["currency_code"]:
                curr = account["currency_code"]
            else:
                curr = "RUB"
        info = QLabel(f"Актив: {ticker}\n"
                      f"Название: {name}\n"
                      f"Счёт: {account_name}\n"
                      f"Валюта: {curr}")
        layout.addWidget(info)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        grid.addWidget(QLabel('Тип'), 0, 0)
        self.kind_combo = QComboBox()
        self.kind_combo.addItems(['купон', 'дивиденд'])
        self.kind_combo.setCurrentText(
            'купон' if asset["asset_type"] == "облигация" else 'дивиденд')
        grid.addWidget(self.kind_combo, 0, 1)
        grid.addWidget(QLabel('Сумма'), 1, 0)
        self.amount_edit = _NumEdit()
        grid.addWidget(self.amount_edit, 1, 1)
        grid.addWidget(QLabel('Дата'), 2, 0)
        self.date_edit = ui_kit.make_date_edit(datetime.now().date())
        grid.addWidget(self.date_edit, 2, 1)
        grid.addWidget(QLabel('Примечание'), 3, 0)
        self.notes_edit = QLineEdit()
        grid.addWidget(self.notes_edit, 3, 1)
        layout.addLayout(grid)

        layout.addWidget(
            ui_kit.make_button_box([
                ('Зачислить', 'primary', self._on_save,
                 QDialogButtonBox.AcceptRole),
                ('Отмена', 'secondary', self.reject,
                 QDialogButtonBox.RejectRole),
            ]))

        grid.setColumnStretch(1, 1)
        self.resize(400, self.sizeHint().height())
        # Фокус на главное поле ввода (этап 5): первый виджет формы —
        # комбобокс типа, а вводят обычно сумму.
        self.amount_edit.setFocus()

    def _on_save(self):
        try:
            amount = _parse_float(self.amount_edit.text())
        except ValueError:
            QMessageBox.critical(self, 'Ошибка', 'Некорректная сумма')
            return
        if amount <= 0:
            QMessageBox.critical(self, 'Ошибка', 'Сумма должна быть больше 0')
            return

        tx_date = self.date_edit.date().toString('yyyy-MM-dd')
        notes = self.notes_edit.text().strip()
        try:
            success, msg = credit_coupon_or_dividend(
                self.asset["broker_id"], amount, self.kind_combo.currentText(),
                notes, ticker=self.asset["ticker"], tx_date=tx_date)
        except Exception as e:
            QMessageBox.critical(self, 'Ошибка базы данных',
                                 f'Не удалось сохранить:\n{e}')
            return
        if success:
            QMessageBox.information(self, 'Успех', str(msg))
            self.accept()
        else:
            QMessageBox.critical(self, 'Ошибка', str(msg))


class _SuggestionModel(QStringListModel):
    """Модель попапа подсказок тикера в форме покупки.

    DisplayRole — «TICKER · Название» (что видит пользователь),
    EditRole — чистый тикер (что QCompleter вставляет в поле «Код»
    при выборе подсказки; см. completer.setModelRole(Qt.EditRole)).
    """

    def set_results(self, results):
        self._results = list(results)
        self.setStringList([f"{ticker} · {name}" if name else ticker
                            for ticker, name, *_rest in results])

    def data(self, index, role=Qt.DisplayRole):
        if (role == Qt.EditRole and index.isValid()
                and getattr(self, '_results', None)):
            return self._results[index.row()][0]
        return super().data(index, role)


class _SuggestEdit(QLineEdit):
    """Поле «Код» с клавишами при открытом попапе подсказок (этап 5).

    QCompleter в Qt 6.12 НЕ перехватывает Enter/стрелки, когда фокус на
    поле, а попап открыт (проверено зондом 5E на реальной платформе):
    Enter доходил до кнопки диалога по умолчанию и форма отправлялась
    прямо во время выбора подсказки. Здесь:
    - Enter — выбрать подсказку под курсором (сигнал activated — тот же,
      что при клике мышью);
    - Up/Down — перемещать курсор попапа;
    - Esc — скрыть попап (второй Esc уже закрывает диалог штатно).
    Остальные клавиши — стандартная обработка QLineEdit/QCompleter.
    """

    def keyPressEvent(self, event):
        comp = self.completer()
        popup = comp.popup() if comp is not None else None
        if popup is not None and popup.isVisible():
            key = event.key()
            if key in (Qt.Key_Return, Qt.Key_Enter):
                index = popup.currentIndex()
                if index.isValid():
                    # completionRole=EditRole → чистый тикер
                    comp.activated[str].emit(index.data(comp.completionRole()))
                popup.hide()
                event.accept()
                return
            if key in (Qt.Key_Up, Qt.Key_Down):
                model = popup.model()
                row = popup.currentIndex().row()
                delta = -1 if key == Qt.Key_Up else 1
                row = max(0, min(model.rowCount() - 1, row + delta))
                popup.setCurrentIndex(model.index(row, 0))
                event.accept()
                return
            if key == Qt.Key_Escape:
                popup.hide()
                event.accept()
                return
        super().keyPressEvent(event)


class _BuyAssetDialog(QDialog):
    """Форма покупки: новый актив или докупка существующего (tk _buy_asset).

    Отличия от tk:
    - подсказки тикера — QCompleter с попапом (поиск по реестру
      search_ticker_names, debounce 250 мс, как inline Listbox в tk);
    - при дубликате тикера ответ «Да» переключает форму в режим докупки
      и ждёт повторного нажатия «Купить» — в tk-версии после переключения
      некорректно падало в добавление нового актива с тем же тикером.
    """

    def __init__(self, preselect_id=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Купить актив')
        self._asset_id = None        # id существующего актива (докупка)
        self._last_suggestions = []  # результаты search_ticker_names
        self._filling = False        # защита от реентранции при автоподстановках

        self._account_choices, self._account_options = _account_choice()

        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        # Счёт
        top = QHBoxLayout()
        top.addWidget(QLabel('Счёт'))
        self.account_combo = QComboBox()
        self.account_combo.addItems(self._account_choices)
        top.addWidget(self.account_combo, 1)
        layout.addLayout(top)

        # Выбор актива: «Новый» или существующий (докупка)
        picker = QHBoxLayout()
        picker.addWidget(QLabel('Актив'))
        self.asset_combo = QComboBox()
        picker.addWidget(self.asset_combo, 1)
        layout.addLayout(picker)

        # Информация об активе: код / название / тип / валюта
        info = QGridLayout()
        info.setHorizontalSpacing(10)
        info.setVerticalSpacing(8)
        info.addWidget(QLabel('Код'), 0, 0)
        self.ticker_edit = _SuggestEdit()   # клавиши при открытом попапе — см. класс
        info.addWidget(self.ticker_edit, 0, 1)
        info.addWidget(QLabel('Название'), 0, 2)
        self.name_edit = QLineEdit()
        info.addWidget(self.name_edit, 0, 3)
        info.addWidget(QLabel('Тип'), 1, 0)
        self.type_combo = QComboBox()
        self.type_combo.addItems(['акция', 'облигация', 'etf'])
        self.type_combo.setCurrentText('акция')
        info.addWidget(self.type_combo, 1, 1)
        info.addWidget(QLabel('Валюта'), 1, 2)
        self.currency_combo = QComboBox()
        self.currency_combo.addItems([c["code"] for c in get_currencies()])
        if self.currency_combo.count():
            self.currency_combo.setCurrentIndex(0)
        info.addWidget(self.currency_combo, 1, 3)
        info.setColumnStretch(1, 1)
        info.setColumnStretch(3, 1)
        layout.addLayout(info)

        # Подсказки тикера из реестра: QCompleter + debounce 250 мс.
        # Модель заполняется поиском по БД (search_ticker_names), поэтому
        # попап должен показывать всё, что в модели, как есть:
        # UnfilteredPopupCompletion не фильтрует по префиксу
        # (Qt.MatchNoFilter в PySide6/Qt нет — фильтрация и так отключена).
        # completionRole=EditRole: в поле «Код» вставляется чистый тикер,
        # а не строка попапа «TICKER · Название».
        self._suggest_model = _SuggestionModel(self)
        self._completer = QCompleter(self._suggest_model, self.ticker_edit)
        self._completer.setCaseSensitivity(Qt.CaseInsensitive)
        self._completer.setCompletionMode(QCompleter.UnfilteredPopupCompletion)
        self._completer.setCompletionRole(Qt.EditRole)
        self._completer.setMaxVisibleItems(3)
        self.ticker_edit.setCompleter(self._completer)
        # Явная перегрузка activated[str]: без неё PySide6 может передать QModelIndex.
        self._completer.activated[str].connect(self._on_suggestion_activated)

        self._suggest_timer = QTimer(self)
        self._suggest_timer.setSingleShot(True)
        self._suggest_timer.setInterval(250)
        self._suggest_timer.timeout.connect(self._do_ticker_search)

        # Баланс счёта
        self.balance_label = QLabel('Доступно: —')
        layout.addWidget(self.balance_label)

        # Поля ввода: количество / цена / лотность + дата покупки
        inputs = QGridLayout()
        inputs.setHorizontalSpacing(10)
        inputs.setVerticalSpacing(8)
        inputs.addWidget(QLabel('Количество'), 0, 0)
        self.qty_edit = _NumEdit()
        inputs.addWidget(self.qty_edit, 0, 1)
        inputs.addWidget(QLabel('Цена'), 0, 2)
        self.price_edit = _NumEdit()
        inputs.addWidget(self.price_edit, 0, 3)
        inputs.addWidget(QLabel('Лотность'), 1, 0)
        self.lot_edit = _NumEdit()
        inputs.addWidget(self.lot_edit, 1, 1)
        inputs.addWidget(ui_kit.make_button('Обновить', 'info',
                                            self._on_refresh_moex), 1, 3)
        inputs.addWidget(QLabel('Дата покупки'), 2, 0)
        self.date_edit = ui_kit.make_date_edit(datetime.now().date())
        inputs.addWidget(self.date_edit, 2, 1, 1, 3)
        inputs.setColumnStretch(1, 1)
        inputs.setColumnStretch(3, 1)
        layout.addLayout(inputs)

        layout.addWidget(
            ui_kit.make_button_box([
                ('Купить', 'success', self._on_buy,
                 QDialogButtonBox.AcceptRole),
                ('Отмена', 'secondary', self.reject,
                 QDialogButtonBox.RejectRole),
            ]))
        # Фокус на код ценной бумаги (этап 5): по вводу сразу работают
        # подсказки QCompleter; счёт/актив предзаполнены.
        self.ticker_edit.setFocus()

        # Сигналы
        self.account_combo.currentTextChanged.connect(self._on_account_changed)
        self.asset_combo.currentTextChanged.connect(self._on_asset_selected)
        self.ticker_edit.textChanged.connect(self._on_ticker_changed)

        # Начальное состояние: счёт «Не указан», актив «Новый»
        self._refresh_asset_list()
        self._update_balance()

        # Предвыбор актива, если строка была выделена в таблице
        if preselect_id:
            asset = get_asset(preselect_id)
            if asset:
                if asset["broker_id"]:
                    for display, aid in self._account_options.items():
                        if aid == asset["broker_id"]:
                            self.account_combo.setCurrentText(display)
                            break
                display = f'{asset["name"] or ""} · {asset["ticker"]}'
                idx = self.asset_combo.findText(display)
                if idx >= 0:
                    self.asset_combo.setCurrentIndex(idx)  # → _on_asset_selected

    # -- счёт и актив -------------------------------------------------------------

    def _on_account_changed(self, _text=''):
        self._refresh_asset_list()
        self._update_balance()

    def _refresh_asset_list(self):
        """Обновить список активов для выбранного счёта. Первый элемент — «Новый»."""
        acct_name = self.account_combo.currentText()
        if acct_name == "Не указан":
            all_assets = get_all_assets()
        else:
            acct_id = self._account_options.get(acct_name)
            all_assets = get_all_assets(broker_id=acct_id) if acct_id else []
        # Сигналы заблокированы: состояние «Новый» применяем вручную один раз.
        self.asset_combo.blockSignals(True)
        self.asset_combo.clear()
        self.asset_combo.addItem('Новый')
        for a in all_assets:
            self.asset_combo.addItem(f'{a["name"] or ""} · {a["ticker"]}')
        self.asset_combo.setCurrentIndex(0)
        self.asset_combo.blockSignals(False)
        self._on_asset_selected()

    def _update_balance(self):
        """Баланс выбранного счёта: «Доступно: X CURR» (русский формат)."""
        name = self.account_combo.currentText()
        if name == "Не указан":
            self.balance_label.setText('Доступно: —')
            return
        acct_id = self._account_options.get(name)
        if acct_id:
            acc = get_account(acct_id)
            if acc:
                bal = acc["balance"] if "balance" in acc.keys() else 0
                curr = acc["currency_code"] if "currency_code" in acc.keys() else "RUB"
                text = f'{bal:,.2f} {curr}'.replace(',', ' ').replace('.', ',')
                self.balance_label.setText(f'Доступно: {text}')

    def _on_asset_selected(self, _text=''):
        """Выбор в комбобоксе активов: «Новый» — очистить, иначе — заполнить."""
        sel = self.asset_combo.currentText()
        if sel == "Новый":
            self._asset_id = None
            self._reset_to_new_asset()
            return
        broker = None
        acct_name = self.account_combo.currentText()
        if acct_name != "Не указан":
            broker = self._account_options.get(acct_name)
        for a in get_all_assets(broker_id=broker):
            display = f'{a["name"] or ""} · {a["ticker"]}'
            if display == sel:
                self._asset_id = a["id"]
                self._filling = True
                self.ticker_edit.setText(a["ticker"])
                self.name_edit.setText(a["name"] or "")
                self.type_combo.setCurrentText(a["asset_type"])
                self.currency_combo.setCurrentText(a["currency_code"] or "RUB")
                self._filling = False
                # Лотность из реестра тикеров
                info = get_ticker_info(a["ticker"])
                self.lot_edit.setText(
                    str(info["lot_size"]) if info and info.get("lot_size") else "")
                self._set_fields_editable(False)
                return
        # Списки разошлись (счёт сменился) — выбор устарел
        self._asset_id = None

    def _reset_to_new_asset(self):
        """Состояние «Новый»: поля редактируемы и пусты (tk _on_asset_select)."""
        self._set_fields_editable(True)
        self._filling = True
        self.ticker_edit.clear()
        self.name_edit.clear()
        self.type_combo.setCurrentText('акция')
        self.currency_combo.setCurrentText('RUB')
        self.lot_edit.clear()
        self._completer.popup().hide()
        self._suggest_timer.stop()
        self._last_suggestions = []
        self._filling = False

    def _set_fields_editable(self, edit):
        """Включить/отключить поля ввода информации об активе."""
        self.ticker_edit.setEnabled(edit)
        self.name_edit.setEnabled(edit)
        self.type_combo.setEnabled(edit)
        self.currency_combo.setEnabled(edit)

    # -- тикер: автоподсказки и автозаполнение ---------------------------------------

    def _on_ticker_changed(self, _text=''):
        if self._filling:
            return
        self._suggest_timer.start()          # подсказки — с задержкой 250 мс
        self._autofill_from_registry()       # name/лот — сразу, как trace в tk

    def _autofill_from_registry(self):
        """Автоподстановка name и лотности из реестра тикеров.

        Тип и валюта в tk подставлялись «только если ещё не выбраны», но
        комбобоксы всегда имеют значение по умолчанию — условие никогда не
        срабатывало, поэтому не переносим.
        """
        ticker = self.ticker_edit.text().strip()
        if not ticker:
            return
        info = get_ticker_info(ticker)
        if not info:
            return
        if not self.name_edit.text().strip() and info.get("name"):
            self.name_edit.setText(info["name"])
        lot_size = info.get("lot_size")
        if lot_size:
            self.lot_edit.setText(str(lot_size))

    def _do_ticker_search(self):
        """Поиск по реестру тикеров (search_ticker_names, limit 3) в попап."""
        query = self.ticker_edit.text().strip()
        if not query:
            self._hide_suggestions()
            return
        results = search_ticker_names(query, limit=3)
        if not results:
            self._hide_suggestions()
            return
        self._last_suggestions = list(results)
        self._suggest_model.set_results(results)
        self._completer.complete()
        # Как в tk: первая подсказка подсвечена заранее (Enter — выбрать её).
        # У попапа QListView нет setCurrentRow — выделяем через currentIndex.
        self._completer.popup().setCurrentIndex(
            self._completer.completionModel().index(0, 0))

    def _hide_suggestions(self):
        self._suggest_timer.stop()
        self._completer.popup().hide()

    def _on_suggestion_activated(self, ticker):
        """Выбор подсказки: заполнить поля из результата реестра.

        При modelRole=EditRole сигнал приносит чистый тикер, и QCompleter
        сам вставляет его в поле «Код». Отложенное снятие защиты _filling
        гасит возможный textChanged от вставки комплитером (порядок
        сигналов Qt не гарантирован).
        """
        self._hide_suggestions()
        info = next((i for i in self._last_suggestions if i[0] == ticker), None)
        if info is None:
            return
        _t, name, asset_type, lot_size, currency = info
        self._filling = True
        self.ticker_edit.setText(ticker)
        if name:
            self.name_edit.setText(name)
        if asset_type and asset_type in _TYPE_UI_MAP:
            self.type_combo.setCurrentText(asset_type)
        if lot_size:
            self.lot_edit.setText(str(lot_size))
        if currency:
            self.currency_combo.setCurrentText(currency)
        QTimer.singleShot(0, self._release_filling)

    def _release_filling(self):
        self._filling = False

    # -- сохранение и покупка ----------------------------------------------------------

    def _persist_ticker_registry(self, lot_size):
        """Сохранить актуальные поля тикера в реестр (ticker_names)."""
        ticker = self.ticker_edit.text().strip()
        if not ticker:
            return
        name = self.name_edit.text().strip()
        try:
            update_ticker_name(ticker, name, lot_size=lot_size,
                               currency=self.currency_combo.currentText(),
                               asset_type=self.type_combo.currentText())
        except Exception:
            pass

    def _switch_to_buy_more(self, asset):
        """Переключить форму на докупку существующего актива (ответ «Да»
        на дубликат тикера).

        В tk-версии после переключения выполнение падало в добавление
        нового актива с тем же тикером — здесь форма переключается на
        существующий актив и ждёт повторного нажатия «Купить».
        """
        broker_id = asset["broker_id"] if "broker_id" in asset.keys() else None
        if broker_id:
            for display, aid in self._account_options.items():
                if aid == broker_id:
                    self.account_combo.setCurrentText(display)  # → _refresh_asset_list
                    break
        else:
            self._refresh_asset_list()
        display = f'{asset["name"] or ""} · {asset["ticker"]}'
        idx = self.asset_combo.findText(display)
        if idx >= 0:
            self.asset_combo.setCurrentIndex(idx)  # → _on_asset_selected: поля+блокировка

    def _on_refresh_moex(self):
        """Загрузить данные тикера с Мосбиржи: название, лотность, валюта, цена."""
        ticker = self.ticker_edit.text().strip()
        asset_type = self.type_combo.currentText()
        if not ticker or not asset_type:
            QMessageBox.warning(self, 'Не выбрано', 'Код и тип не выбраны')
            return
        if not is_connected():
            QMessageBox.warning(self, 'Нет интернета', 'Нет подключения к интернету')
            return
        try:
            static = fetch_ticker_static(ticker)
            price, _ = fetch_price(ticker, asset_type)
        except Exception as e:
            QMessageBox.critical(self, 'Ошибка', f'Не удалось получить данные:\n{e}')
            return
        if not static and price is None:
            QMessageBox.warning(self, 'Не найдено',
                                f'Данные для {ticker} не найдены на бирже')
            return
        if static:
            shortname = static.get("shortname") or ""
            if shortname:
                self.name_edit.setText(shortname)
            lot_size = static.get("lot_size")
            if lot_size:
                self.lot_edit.setText(str(lot_size))
            cur = static.get("currency")
            if cur:
                self.currency_combo.setCurrentText(cur)
            at = static.get("asset_type")
            if at and at in _TYPE_UI_MAP:
                self.type_combo.setCurrentText(at)
            try:
                update_ticker_from_moex(ticker, shortname, cur or '',
                                        lot_size or 1, at or '')
            except Exception:
                pass
        if price is not None:
            self.price_edit.setText(str(price))
        QMessageBox.information(self, 'Обновлено',
                                f'Данные для {ticker} загружены с биржи')

    def _on_buy(self):
        try:
            qty = _parse_float(self.qty_edit.text())
            price = _parse_float(self.price_edit.text())
        except ValueError:
            QMessageBox.critical(self, 'Ошибка', 'Некорректный ввод чисел')
            return

        lot_text = self.lot_edit.text().strip()
        try:
            lot_size = _parse_float(lot_text) if lot_text else 1
        except (ValueError, TypeError):
            lot_size = 1

        acct_name = self.account_combo.currentText()
        if not acct_name or acct_name == "Не указан":
            QMessageBox.critical(self, 'Ошибка', 'Выберите счёт')
            return
        if qty <= 0:
            QMessageBox.critical(self, 'Ошибка', 'Количество должно быть больше 0')
            return
        if price <= 0:
            QMessageBox.critical(self, 'Ошибка', 'Цена должна быть больше 0')
            return

        account_id = self._account_options.get(acct_name)
        buy_date = self.date_edit.date().toString('yyyy-MM-dd')

        if self._asset_id:
            # Существующий актив — докупка
            result, success, msg = buy_more_asset(self._asset_id, qty, price,
                                                  buy_date,
                                                  account_id=account_id,
                                                  lot_size=lot_size)
            if success:
                self._persist_ticker_registry(lot_size)
                QMessageBox.information(
                    self, 'Успех',
                    f"{result['ticker']}: докуплено.\n"
                    f"Новое количество: {result['new_qty']:.2f}\n"
                    f"Новая средняя цена: {result['new_avg_price']:.2f}\n"
                    f"{msg}")
                self.accept()
            else:
                QMessageBox.critical(self, 'Ошибка', str(msg))
            return

        # Новый актив
        ticker = self.ticker_edit.text().strip()
        name = self.name_edit.text().strip()
        asset_type = self.type_combo.currentText()
        currency = self.currency_combo.currentText()

        if not name:
            QMessageBox.critical(self, 'Ошибка', 'Введите название')
            return

        # Проверка дубликата тикера
        for a in get_all_assets():
            a = dict(a)
            if a["ticker"] != ticker:
                continue
            answer = QMessageBox.question(
                self, 'Дубликат тикера',
                f'Актив с тикером {ticker} уже существует.\n'
                'Переключиться на докупку?',
                QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel)
            if answer == QMessageBox.Cancel:
                return  # отмена — не покупаем
            if answer == QMessageBox.Yes:
                self._switch_to_buy_more(a)
                return  # ждём повторного нажатия «Купить» уже в режиме докупки
            break  # «Нет» — создать дубликат

        # Для облигаций поле «Лотность» содержит номинал
        fv = lot_size if asset_type == "облигация" else None
        result, success, msg = add_asset(ticker, asset_type, qty, price,
                                         buy_date, account_id=account_id,
                                         name=name, currency_code=currency,
                                         lot_size=lot_size, face_value=fv)
        if not success:
            QMessageBox.critical(self, 'Ошибка', str(msg))
            return
        self._persist_ticker_registry(lot_size)
        QMessageBox.information(self, 'Успех', f'Актив {ticker} добавлен\n{msg}')
        self.accept()