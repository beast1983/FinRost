"""Общие строительные блоки интерфейса ФинРост (Qt / PySide6).

Плоский модуль уровня репозитория (как и всё остальное). Заменяет:
    - table_utils.py     — зебра/цвета/сортировка таблиц (TableModel);
    - calendar_utils.py  — русскоязычный календарь (make_date_edit);
    - calc_popup.py      — встроенный калькулятор суммы (CalcPanel).

GUI-модуль: импорт требует PySide6 (в отличие от ui_theme_qt).

Таблицы (раздел 4 плана): QTableView + QAbstractTableModel; строки —
dict или sqlite3.Row из database.py как есть. Роли ячеек:
    DisplayRole       — отформатированный текст (fmt-колбэк колонки);
    TextAlignmentRole — вправо для сумм, центр для типов/валют;
    BackgroundRole/ForegroundRole — цветные строки (прибыль/убыток и т.п.)
    через row_colors-колбэк модели; цвет отдельной ячейки — через
    cell_colors-колбэк (перекрывает цвет строки для этой ячейки).
Сортировка по сырому значению — в sort() модели: в Qt6 роль SortRole
удалена (в Qt5 она была), а view для сортировки SortRole не запрашивает —
вызывает model.sort(column, order) напрямую.

Зебра — setAlternatingRowColors(True) + свойство alternate-background-color
в QSS. Пиксель-тесты (Qt 6.12) показали: селекторы ::item:alternate и
::item:hover ПОБЕЖДАЮТ BackgroundRole и стирают цветные строки, а свойство
alternate-background-color — уступает. Поэтому зебра только через свойство,
и строка с собственным цветом перекрывает зебру (нужный приоритет,
аналог reveal_row_colors). Подробности — в комментариях секции 7 base.qss.

Сортировка: view.setSortingEnabled(True) → модель.sort() по сырому значению
(числа и None упорядочены корректно, None всегда внизу); после пересборки
(set_rows) порядок сортировки сохраняется. Выделение между пересборками
восстанавливается по ключу строки (capture_selection/restore_selection —
перенос _pending_selection/_restore_selection из assets_view).
"""

from PySide6.QtCore import (QAbstractTableModel, QDate, QItemSelectionModel,
                            QLocale, QModelIndex, Qt)
from PySide6.QtGui import QColor, QFont
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDateEdit,
                               QDialogButtonBox, QFrame, QGridLayout,
                               QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QPushButton, QStyle, QStyleOptionComboBox,
                               QStylePainter, QTableView, QVBoxLayout, QWidget)

import ui_theme_qt

# ---------------------------------------------------------------------------
# SVG-иконки: рендер в paintEvent (не QIcon), путь из sidebar.py /
# assets_view.py. Цвет обводки подставляется при создании рендерера, а
# код выбирает его из ui_theme_qt в момент отрисовки — при смене темы
# иконки перекрашиваются сами, устаревшего QIcon не возникает.
# ---------------------------------------------------------------------------

_SVG_TEMPLATE = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
    'stroke="{color}" stroke-width="{width}" stroke-linecap="round" '
    'stroke-linejoin="round">{body}</svg>'
)

# Кэш QSvgRenderer: ключ — (тело иконки, цвет, толщина). Комбинаций мало
# (темы × состояния кнопок), чистка не нужна.
_svg_renderers = {}


def svg_renderer(body, color, stroke_width=2.0):
    """QSvgRenderer для иконки 24×24 + цвет (кэшируется)."""
    key = (body, color, stroke_width)
    renderer = _svg_renderers.get(key)
    if renderer is None:
        svg = _SVG_TEMPLATE.format(color=color, width=stroke_width, body=body)
        renderer = QSvgRenderer(svg.encode('utf-8'))
        _svg_renderers[key] = renderer
    return renderer


# ---------------------------------------------------------------------------
# Кнопки
# ---------------------------------------------------------------------------

def set_variant(widget, name):
    """Сменить QSS-вариант виджета (QPushButton[variant="..."]) с repolish.

    Селекторы по динамическим свойствам в QSS не пересчитываются сами,
    поэтому после смены свойства — полный unpolish/polish (раздел 2.4 плана).
    """
    widget.setProperty('variant', name)
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def make_button(text, variant=None, on_click=None, parent=None):
    """QPushButton с вариантом из base.qss (primary/success/info/warning/
    danger/secondary) и необязательным слотом on_click()."""
    btn = QPushButton(text, parent)
    if variant:
        set_variant(btn, variant)
    if on_click is not None:
        btn.clicked.connect(on_click)
    return btn


def make_button_box(specs, parent=None):
    """QDialogButtonBox со стилизованными кнопками форм (этап 5).

    specs — список кортежей (текст, вариант, слот, роль): вариант — из
    base.qss (None — обычная кнопка), роль — QDialogButtonBox.ButtonRole
    (AcceptRole/RejectRole). Порядок в specs не влияет на раскладку:
    QButtonBox сам расставляет кнопки по ролям справа (QSS-секция 10
    задаёт им min-width 88px). Enter нажимает кнопку AcceptRole и Esc
    закрывает диалог через reject() — обе клавиши обрабатывает сам Qt
    (проверено зондом этапа 5), подключать ничего не нужно.
    """
    box = QDialogButtonBox(parent)
    for text, variant, slot, role in specs:
        box.addButton(make_button(text, variant, slot), role)
    return box


# ---------------------------------------------------------------------------
# Контейнеры и подписи
# ---------------------------------------------------------------------------

class Card(QFrame):
    """Карточка-панель (QSS QFrame#card): поверхность, рамка, скругление.

    Layout внутрь не добавляется — раскладку строит само окно/виджет.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('card')


class MutedLabel(QLabel):
    """Вторичная подпись: [class="muted"] либо [class="caption"] (мелкий шрифт)."""

    def __init__(self, text='', caption=False, parent=None):
        super().__init__(text, parent)
        self.setProperty('class', 'caption' if caption else 'muted')


class MetricLabel(QLabel):
    """Крупная метрика числа: #metric по умолчанию; variant — success/
    danger/warning/muted (цвет из палитры темы, QSS-селекторы [metric=...])."""

    def __init__(self, text='0', variant=None, parent=None):
        super().__init__(text, parent)
        if variant:
            self.setProperty('metric', variant)
        else:
            self.setObjectName('metric')


# ---------------------------------------------------------------------------
# Комбобокс с многоточием
# ---------------------------------------------------------------------------

class ElidedComboBox(QComboBox):
    """QComboBox, обрезающий длинный текущий текст многоточием.

    Обычный комбобокс хочет ширину по самому длинному пункту и распирает
    layout (например, сайдбар фиксированной ширины). Этот рисует сам:
    initStyleOption заполняет QStyleOptionComboBox, currentText подменяется
    на текст с многоточием (по ширине поля SC_ComboBoxEditField), затем
    стилем рисуются рамка со стрелкой (drawComplexControl) и подпись
    (drawControl(CE_ComboBoxLabel) — в Qt 6.12 комплексный контрол подпись
    сам не рисует, её рисует нативный paintEvent QComboBox). Цвета берутся
    из правил QSS тем (светлая/тёмная). Выпадающий список может быть шире
    комбобокса — минимальную ширину popup задаёт код, заполняющий список
    (view().setMinimumWidth).
    """

    def paintEvent(self, event):
        opt = QStyleOptionComboBox()
        self.initStyleOption(opt)
        field = self.style().subControlRect(QStyle.CC_ComboBox, opt,
                                            QStyle.SC_ComboBoxEditField, self)
        opt.currentText = self.fontMetrics().elidedText(
            self.currentText(), Qt.ElideRight, field.width())
        painter = QStylePainter(self)
        painter.drawComplexControl(QStyle.CC_ComboBox, opt)
        painter.drawControl(QStyle.CE_ComboBoxLabel, opt)


# ---------------------------------------------------------------------------
# Дата
# ---------------------------------------------------------------------------

def make_date_edit(initial_date=None, parent=None):
    """QDateEdit с русской локалью и попап-календарём.

    Замена calendar_utils.create_date_entry: tkcalendar и babel больше не
    нужны — QDateEdit с QLocale ru_RU и calendarPopup показывает попап-
    календарь с русскими названиями месяцев средствами Qt (именительный
    падеж — «июнь», не «июня»; та же проблема решалась в tk-версии через
    get_month_names(context='stand-alone')).

    initial_date: datetime.date/datetime/None (сегодня). Формат dd.MM.yyyy.
    """
    edit = QDateEdit(parent)
    locale = QLocale(QLocale.Language.Russian, QLocale.Country.Russia)
    edit.setLocale(locale)
    edit.setDisplayFormat('dd.MM.yyyy')
    edit.setCalendarPopup(True)
    calendar = edit.calendarWidget()
    if calendar is not None:
        calendar.setLocale(locale)
    if initial_date is not None:
        if hasattr(initial_date, 'date'):  # datetime -> date
            initial_date = initial_date.date()
        edit.setDate(QDate(initial_date.year,
                           initial_date.month,
                           initial_date.day))
    else:
        # дефолт QDateEdit — не «сегодня»; задаём явно (как DateEntry в tk-версии)
        edit.setDate(QDate.currentDate())
    return edit


# ---------------------------------------------------------------------------
# Калькулятор суммы (перенос calc_popup.py)
# ---------------------------------------------------------------------------

class _CalcDisplay(QLineEdit):
    """Дисплей калькулятора: цифры и операторы перехватываются как кнопки,
    остальной ввод (навигация, Ctrl-сочетания) уходит стандартной обработке."""

    def __init__(self, panel, parent=None):
        super().__init__(parent)
        self._panel = panel

    def keyPressEvent(self, event):
        if self._panel.handle_key(event):
            return
        super().keyPressEvent(event)


class CalcPanel(QWidget):
    """Встроенный мини-калькулятор для поля суммы (перенос calc_popup.py).

    Раскрывается кнопкой «±» прямо в диалоге (attach_calc_button): вводится
    базовая сумма, затем операции (+ − × ÷) и «=». «ОК» записывает результат
    в поле суммы. Логика (_digit/_set_op/_equals/_format/...) перенесена
    дословно, включая деление на ноль («Ошибка») и формат результата
    (до 6 знаков, без хвостовых нулей).

    Отличия от tkinter-версии:
    - show/hide переименованы в open_panel/close_panel (show/hide заняты
      у QWidget и переопределять их нельзя);
    - раскрытие диалога автоматически через layout (видимая панель входит
      в minimumSize окна), а при закрытии панели исходный размер окна
      восстанавливается — перенос трюка _saved_geometry из calc_popup.py
      (tkinter-layout не пересчитывал размер сам, поэтому там нужен был
      явный resize + adjustSize).
    """

    def __init__(self, parent, entry):
        super().__init__(parent)
        self.entry = entry
        self._shown = False
        self._saved_size = None   # размер окна до раскрытия панели

        self._acc = None          # накопленное значение
        self._op = None           # ожидающая операция: + - * /
        self._new_operand = True  # следующая цифра начинает новое число

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        self.display = _CalcDisplay(self)
        self.display.setText('0')
        self.display.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        font = QFont(self.display.font())
        font.setPointSize(int(ui_theme_qt.fonts().get('display', 12)))
        font.setBold(True)
        self.display.setFont(font)
        layout.addWidget(self.display)

        grid = QGridLayout()
        grid.setSpacing(3)
        layout.addLayout(grid)

        def add_btn(row, column, text, variant=None, slot=None,
                    row_span=1, column_span=1):
            btn = make_button(text, variant, slot)
            btn.setMinimumWidth(34)
            grid.addWidget(btn, row, column, row_span, column_span)
            return btn

        # Раскладка кнопок — один в один как в calc_popup.py (tkinter).
        add_btn(0, 0, 'C', 'danger', self._clear)
        add_btn(0, 1, '⌫', 'secondary', self._backspace)
        add_btn(0, 2, '÷', None, lambda: self._set_op('/'))
        add_btn(0, 3, '×', None, lambda: self._set_op('*'))

        digit_rows = (('7', '8', '9'), ('4', '5', '6'), ('1', '2', '3'))
        for r, trio in enumerate(digit_rows, start=1):
            for c, digit in enumerate(trio):
                add_btn(r, c, digit, None, lambda d=digit: self._digit(d))
        add_btn(1, 3, '−', None, lambda: self._set_op('-'))
        add_btn(2, 3, '+', None, lambda: self._set_op('+'))
        add_btn(3, 3, '=', 'success', self._equals, row_span=2)
        add_btn(4, 0, '0', None, lambda: self._digit('0'), column_span=2)
        add_btn(4, 2, '.', None, lambda: self._digit('.'))

        for column in range(4):
            grid.setColumnStretch(column, 1)

        actions = QHBoxLayout()
        actions.addWidget(make_button('ОК', 'success', self._apply))
        actions.addWidget(make_button('Отмена', 'secondary', self.close_panel))
        layout.addLayout(actions)

        layout.addWidget(MutedLabel('Enter — «=» / применить, Esc — закрыть',
                                    caption=True))

    # -- состояние панели ---------------------------------------------------

    def toggle(self):
        if self._shown:
            self.close_panel()
        else:
            self.open_panel()

    def open_panel(self):
        """Показать панель (со сбросом состояния), фокус — на дисплей."""
        if not self._shown:
            self._clear()
            self._shown = True
            # Запомнить размер окна до расширения (восстановим при закрытии)
            self._saved_size = self.window().size()
            self.setVisible(True)
            self.display.setFocus()

    def close_panel(self):
        """Скрыть панель, вернуть исходный размер окна, фокус — в поле."""
        self._shown = False
        self.setVisible(False)
        if self._saved_size is not None:
            saved = self._saved_size
            self._saved_size = None
            win = self.window()
            #minimumSize окна пересчитывается асинхронно: без принудительной
            #реактивации layout resize() упрётся в старый минимум
            lay = win.layout()
            if lay is not None:
                lay.invalidate()
                lay.activate()
            if win.size() != saved:
                win.resize(saved)
        self.entry.setFocus()

    # -- ввод с клавиатуры (перенос _on_key) ---------------------------------

    def handle_key(self, event):
        """Обработать клавишу на дисплее; True — клавиша принята калькулятором.

        Цифры и операторы работают как кнопки; Enter — «=» / применить,
        Esc — закрыть, Backspace — стереть. Навигация и сочетания с
        Ctrl/Alt — стандартная обработка QLineEdit."""
        if event.modifiers() & (Qt.ControlModifier | Qt.AltModifier
                                | Qt.MetaModifier):
            return False
        key = event.key()
        if key in (Qt.Key_Return, Qt.Key_Enter):
            if self._op is not None:
                self._equals()
            else:
                self._apply()
            return True
        if key == Qt.Key_Escape:
            self.close_panel()
            return True
        if key == Qt.Key_Backspace:
            self._backspace()
            return True

        text = event.text()
        if not text:
            return False  # стрелки, Home/End и прочее — как обычно

        if text.isdigit():
            self._digit(text)
            return True
        if text in ('.', ','):
            self._digit('.')
            return True
        if text == '-':
            if self._new_operand:
                self.display.setText('-')
                self._new_operand = False
            else:
                self._set_op('-')
            return True
        if text == '+':
            self._set_op('+')
            return True
        if text == '*':
            self._set_op('*')
            return True
        if text == '/':
            self._set_op('/')
            return True
        return False

    # -- логика калькулятора (перенос дословно) ------------------------------

    def _digit(self, d):
        if self._new_operand:
            self.display.setText('')
            self._new_operand = False
        cur = self.display.text()
        if d == '.':
            if '.' not in cur:
                self.display.setText((cur or '0') + '.')
        elif cur == '0':
            self.display.setText(d)
        elif cur == '-0':
            self.display.setText('-' + d)
        else:
            self.display.setText(cur + d)

    def _set_op(self, op):
        value = self._read_display()
        if value is None:
            return
        if self._op is not None and not self._new_operand:
            result = self._compute(self._acc, value, self._op)
            if result is None:
                self._show_error()
                return
            self._acc = result
            self.display.setText(self._format(result))
        else:
            self._acc = value
        self._op = op
        self._new_operand = True

    def _equals(self):
        value = self._read_display()
        if value is None:
            return
        if self._op is not None:
            result = self._compute(self._acc, value, self._op)
            if result is None:
                self._show_error()
                return
            self.display.setText(self._format(result))
            self._acc = result
            self._op = None
        self._new_operand = True

    def _clear(self):
        self.display.setText('0')
        self._acc = None
        self._op = None
        self._new_operand = True

    def _backspace(self):
        if self._new_operand:
            return
        cur = self.display.text()[:-1]
        if cur in ('', '-'):
            cur = '0'
        self.display.setText(cur)

    def _read_display(self):
        try:
            return float(self.display.text().strip().replace(',', '.'))
        except ValueError:
            return None

    def _compute(self, a, b, op):
        try:
            if op == '+':
                return a + b
            if op == '-':
                return a - b
            if op == '*':
                return a * b
            if op == '/':
                if b == 0:
                    return None
                return a / b
        except Exception:
            return None
        return None

    def _show_error(self):
        self.display.setText('Ошибка')
        self._acc = None
        self._op = None
        self._new_operand = True

    def _format(self, value):
        value = round(value, 6)
        if abs(value - round(value)) < 1e-9:
            return str(int(round(value)))
        return ('%.6f' % value).rstrip('0').rstrip('.')

    def _apply(self):
        if self._op is not None:
            self._equals()
        value = self._read_display()
        if value is None:
            return
        self.entry.setText(self._format(value))
        self.close_panel()


def attach_calc_button(host, entry, row=None, column=None, colspan=8):
    """Кнопка «±» рядом с полем суммы + скрытая панель калькулятора.

    Замена calc_popup.attach_calc_button. host — QLayout диалога
    (QGridLayout/QFormLayout/QVBoxLayout), куда добавляются кнопка и панель.
    row/column — позиция кнопки в host (только QGridLayout; панель встаёт
    строкой ниже кнопки шириной colspan). В прочих layout кнопка и панель
    добавляются в конец (для паттерна «поле и ± в одну строку» caller
    кладёт entry и кнопку в свой QHBoxLayout — см. этап 2.1 плана).
    Возвращает кнопку «±».
    """
    panel = CalcPanel(entry.window(), entry)
    panel.setVisible(False)
    button = make_button('±', 'secondary', panel.toggle)
    if isinstance(host, QGridLayout) and row is not None:
        host.addWidget(button, row, column if column is not None else 1)
        host.addWidget(panel, row + 1, 0, 1, colspan)
    else:
        host.addWidget(panel)
        host.addWidget(button)
    return button


# ---------------------------------------------------------------------------
# Таблицы (замена table_utils.py + ролей/сортировки/выделения)
# ---------------------------------------------------------------------------

_CURRENCY_SYMBOLS = {'RUB': '₽', 'USD': '$', 'EUR': '€', 'CNY': '¥'}


def format_number(value):
    """Число с русскими разделителями: '21 150,50' (2 знака, None -> '')."""
    if value is None:
        return ''
    whole, frac = ('%.2f' % float(value)).split('.')
    sign = '-' if whole.startswith('-') else ''
    digits = whole.lstrip('-')
    grouped = ''
    while len(digits) > 3:
        grouped = ' ' + digits[-3:] + grouped
        digits = digits[:-3]
    return sign + digits + grouped + ',' + frac


def format_money(value, currency='RUB'):
    """Сумма с символом валюты: '21 150,50 ₽' (None -> '')."""
    if value is None:
        return ''
    return format_number(value) + ' ' + _CURRENCY_SYMBOLS.get(currency, currency)


_ALIGNMENTS = {
    'left': int(Qt.AlignLeft | Qt.AlignVCenter),
    'right': int(Qt.AlignRight | Qt.AlignVCenter),
    'center': int(Qt.AlignHCenter | Qt.AlignVCenter),
}


def _cell(row, key):
    """Значение колонки из строки dict/sqlite3.Row (нет колонки -> None)."""
    try:
        return row[key]
    except (IndexError, KeyError, TypeError):
        return None


def _to_qcolor(value):
    """str('#rrggbb')/QColor -> QColor (для Background/ForegroundRole)."""
    return value if isinstance(value, QColor) else QColor(str(value))


def _sort_wrap(value):
    """Ключ сортировки, безопасный для смешанных типов:
    числа -> (0, число, ''), прочее -> (1, 0.0, str), None -> (2, 0.0, '').
    Кортежи одного ранга сравниваются посимвольно — TypeError не возникает."""
    if value is None:
        return (2, 0.0, '')
    if isinstance(value, bool):
        return (0, float(value), '')
    if isinstance(value, (int, float)):
        return (0, float(value), '')
    return (1, 0.0, str(value))


class TableModel(QAbstractTableModel):
    """Базовая табличная модель FinRost (замена раскрасок table_utils.py).

    columns — список словарей-описаний колонок:
        header   — заголовок колонки (обязательно);
        key      — ключ строки (dict/sqlite3.Row) для значений и сортировки;
        align    — 'left' (по умолчанию) / 'right' (суммы) / 'center';
        fmt      — колбэк value -> str для DisplayRole (по умолчанию str());
        tooltip_key — ключ строки с текстом подсказки ячейки (ToolTipRole;
                   В.3: пометка устаревшей цены в «Активах»); нет — без
                   подсказки;
        sort_key — колбэк value -> сырое число/дата для сортировки (sort()).
    rows — список dict/sqlite3.Row (например, результат fetchall()).
    row_colors — колбэк (row, index) -> (bg, fg) либо None: цветные строки
        (прибыль/убыток, drawdown_alert и т.п.); цвета — '#rrggbb' или QColor.
    cell_colors — колбэк (row, index, column) -> (bg, fg) либо None: цвет
        отдельной ячейки; перекрывает row_colors для этой ячейки, None —
        оставить цвет строки.
    key_key — имя ключа строки для capture/restore_selection (по умолчанию 'id').

    Сортировка кликом по заголовку (view.setSortingEnabled(True)): sort()
    переставляет строки по сырому значению, None — всегда внизу, сортировка
    устойчива (equal-строки сохраняют порядок БД). После set_rows() порядок
    текущей сортировки восстанавливается (пересборка не сбрасывает вид).
    """

    def __init__(self, columns, rows=(), row_colors=None, cell_colors=None,
                 parent=None):
        super().__init__(parent)
        self.columns = list(columns)
        self.rows = list(rows)
        self.row_colors = row_colors
        self.cell_colors = cell_colors
        self.key_key = 'id'
        self._sort_col = None
        self._sort_order = Qt.AscendingOrder

    # --- данные модели ------------------------------------------------------

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.columns)

    def flags(self, index):
        return Qt.ItemIsSelectable | Qt.ItemIsEnabled  # только чтение

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.columns[section]['header']
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        col = self.columns[index.column()]
        value = _cell(row, col['key'])

        if role == Qt.DisplayRole:
            fmt = col.get('fmt')
            if fmt is not None:
                return fmt(value)
            return '' if value is None else str(value)
        if role == Qt.TextAlignmentRole:
            return _ALIGNMENTS.get(col.get('align', 'left'),
                                   _ALIGNMENTS['left'])
        if role == Qt.ToolTipRole:
            # В.3: подсказка ячейки — необязательный 'tooltip_key' колонки.
            tkey = col.get('tooltip_key')
            if not tkey:
                return None
            tip = _cell(row, tkey)
            return None if tip is None else str(tip)
        if role in (Qt.BackgroundRole, Qt.ForegroundRole):
            # Цвет ячейки важнее цвета строки: cell_colors перекрывает
            # row_colors для конкретной ячейки (вернул None — цвет строки).
            pair = None
            if self.cell_colors is not None:
                pair = self.cell_colors(row, index.row(), col)
            if pair is None and self.row_colors is not None:
                pair = self.row_colors(row, index.row())
            if pair is None:
                return None
            bg, fg = pair
            if role == Qt.BackgroundRole:
                return _to_qcolor(bg) if bg is not None else None
            return _to_qcolor(fg) if fg is not None else None
        return None

    # --- строки и сортировка --------------------------------------------------

    def set_rows(self, rows):
        """Заменить строки (refresh). Порядок текущей сортировки сохраняется."""
        self.beginResetModel()
        self.rows = list(rows)
        if self._sort_col is not None:
            self._apply_sort()
        self.endResetModel()

    def sort(self, column, order=Qt.AscendingOrder):
        """Сортировка по клику на заголовок (вызывается view).

        Недействительная колонка (QTableView зовёт sort(-1, ...), когда
        индикатор скрыт) — сброс сортировки: строки остаются в порядке БД.
        Без проверки columns[-1] отсортировал бы по последней колонке.
        """
        if not 0 <= column < len(self.columns):
            self._sort_col = None
            return
        self._sort_col = column
        self._sort_order = order
        self._apply_sort()
        self.layoutChanged.emit()

    def _apply_sort(self):
        """Отсортировать строки по текущей колонке; None — всегда внизу."""
        col = self.columns[self._sort_col]
        keyfn = col.get('sort_key')

        def raw(row):
            value = _cell(row, col['key'])
            if value is None:
                return None  # sort_key к None не применяем (float(None) упал бы)
            return keyfn(value) if keyfn is not None else value

        valued = [row for row in self.rows if raw(row) is not None]
        empty = [row for row in self.rows if raw(row) is None]
        valued.sort(key=lambda row: _sort_wrap(raw(row)),
                    reverse=(self._sort_order == Qt.DescendingOrder))
        self.rows = valued + empty


def make_table(model, parent=None, multi_select=False, sort_column=None):
    """QTableView с настройками FinRost (раздел 4 плана).

    - зебра: setAlternatingRowColors(True) + alternate-background-color из QSS;
    - сортировка кликом по заголовку (порядок переживает set_rows модели);
    - выделение строк; multi_select — мультивыделение (как у активов);
    - только чтение (NoEditTriggers), вертикальный заголовок скрыт.
    """
    view = QTableView(parent)
    view.setModel(model)
    view.setAlternatingRowColors(True)
    view.setSelectionBehavior(QAbstractItemView.SelectRows)
    view.setSelectionMode(QAbstractItemView.ExtendedSelection if multi_select
                          else QAbstractItemView.SingleSelection)
    view.setEditTriggers(QAbstractItemView.NoEditTriggers)
    view.setShowGrid(False)
    view.setWordWrap(False)
    view.verticalHeader().setVisible(False)
    view.horizontalHeader().setHighlightSections(False)
    view.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
    view.horizontalHeader().setStretchLastSection(True)
    if sort_column is not None:
        view.setSortingEnabled(False)
        view.sortByColumn(sort_column, Qt.AscendingOrder)
    else:
        # Qt 6.12: дефолтный индикатор заголовка — (0, Descending), и
        # setSortingEnabled(True) сразу сортирует модель по нему. Прячем
        # индикатор до включения сортировки: таблица стартует в порядке
        # БД (как Treeview в tkinter-версии), сортировка — только по клику.
        view.horizontalHeader().setSortIndicator(-1, Qt.AscendingOrder)
    view.setSortingEnabled(True)
    return view


def capture_selection(view):
    """Запомнить ключи выделенных строк (до долгой операции/refresh).

    Перенос _pending_selection из assets_view: ключ — значение model.key_key
    в выделенных строках; отсутствующие/None пропускаются.
    """
    model = view.model()
    keys = set()
    for index in view.selectionModel().selectedRows():
        value = _cell(model.rows[index.row()], model.key_key)
        if value is not None:
            keys.add(value)
    return keys


def restore_selection(view, keys):
    """Восстановить выделение по ключам после пересборки модели.

    Перенос _restore_selection из assets_view: проходит строки модели и
    выделяет те, чей key_key входит в keys. Возвращает число выделенных строк.
    """
    model = view.model()
    if not keys:
        return 0
    selection = view.selectionModel()
    flags = QItemSelectionModel.Select | QItemSelectionModel.Rows
    restored = 0
    for row in range(model.rowCount()):
        if _cell(model.rows[row], model.key_key) in keys:
            selection.select(model.index(row, 0), flags)
            restored += 1
    return restored
