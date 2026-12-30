"""Раздел «Анализ» (Qt / PySide6).

Перенос analysis_view.py (tkinter): QTabWidget с вкладками «Динамика
портфеля», «Доходы», «Финрез», «Эффективность». Бизнес-логика не менялась:
те же запросы database.py и тот же расчёт TWR/XIRR через performance.py —
значения на той же БД совпадают со старой версией число-в-число.

Отличия от tkinter-версии:
- matplotlib.use('QtAgg') + FigureCanvasQTAgg вместо TkAgg/FigureCanvasTkAgg;
  backend сам детектит PySide6 (main.py импортирует PySide6 первым);
- <<NotebookTabChanged>> -> QTabWidget.currentChanged: ленивое обновление
  активной вкладки (как сейчас); currentChanged подключается после addTab,
  чтобы первая вкладка не обновлялась лишний раз;
- таблицы — QTableView + ui_kit.TableModel: сортировка кликом по заголовку
  (заменяет tk _sort_column у «Финреза»; сортировка по сырому значению, а
  не по отформатированной строке), цветные строки прибыль/убыток —
  row_colors-колбэк (в tk менялся только foreground, здесь так же);
- ручные figure.tight_layout() перед отрисовкой заменены на
  figure.set_tight_layout(True): движок tight пересчитывает отступы на
  каждой отрисовке, включая ресайз окна (FigureCanvasQT сам меняет размер
  Figure в resizeEvent);
- messagebox.showwarning -> QMessageBox.warning («Неверный период»);
- фильтр счёта: controller.selected_account_id — простое int (в tk был
  StringVar); «все счета» — 'all' (как принимают функции database.py);
- пустое состояние «Финреза» — скрытая таблица + подпись по центру карточки
  (в tk подпись лежала внутри Treeview);
- в «Доходах» при пустом периоде сбрасываются и список баров для hover
  (в tk оставались бары от предыдущей отрисовки); в «Финрезе» то же самое;
- сетка диаграмм «Доходы»/«Финрез» уходит под столбцы: set_axisbelow(True)
  после каждого ax.clear() (дефолтный axes.axisbelow='line' рисует сетку
  поверх патчей ax.bar);
- hover-подсказка с суммой месяца добавлена и в «Финрез» — порт паттерна
  «Доходов» (_create_tooltip/_on_hover/_on_leave).
"""

from datetime import datetime

import matplotlib

# QtAgg задаём ДО импорта backend_qtagg (settings_view с TkAgg main.py не
# импортирует — конфликта бэкендов нет).
matplotlib.use('QtAgg')

from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from matplotlib.ticker import FuncFormatter
from matplotlib.transforms import blended_transform_factory

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QMessageBox,
                               QTabWidget, QVBoxLayout, QWidget)

import ui_kit
import ui_theme_qt
from database import (get_analysis_monthly, get_deal_transactions,
                      get_exchange_rates, get_income_monthly_totals,
                      get_income_transactions, get_snapshot_years,
                      get_transaction_years)
from performance import build_xirr_cashflows, twr_series, xirr

MONTHS_RU = [
    'Янв', 'Фев', 'Мар', 'Апр', 'Май', 'Июн',
    'Июл', 'Авг', 'Сен', 'Окт', 'Ноя', 'Дек',
]


def _rate_for_currency(currency):
    """Курс валюты к рублю (текущий из настроек)."""
    rates = get_exchange_rates()
    mapping = {'USD': 'USD', 'EUR': 'EUR', 'CNY': 'CNY'}
    r_key = mapping.get(currency)
    if r_key:
        return rates.get(r_key, 1.0)
    return 1.0


def _format_rub(value, pos):
    """Форматирование оси Y: млн/тыс с запятой-разделителем."""
    av = abs(value)
    if av >= 1_000_000:
        return f"{value / 1_000_000:.1f}\nмлн".replace('.', ',')
    elif av >= 1_000:
        return f"{value / 1_000:.0f}\nтыс"
    else:
        return f"{value:.0f}"


# -- общие хелперы вкладок -------------------------------------------------

def _account_filter(controller):
    """Фильтр счёта для запросов БД: ID или 'all'.

    В Qt-версии controller.selected_account_id — простое int (в tk был
    StringVar с .get()); 0/None = показывать все счета.
    """
    aid = getattr(controller, 'selected_account_id', 0) or 0
    return aid if aid > 0 else 'all'


def _month_display(ym):
    """'2025-03' -> 'Мар 2025' (подпись месяца в таблицах и на осях)."""
    return f"{MONTHS_RU[int(ym.split('-')[1]) - 1]} {ym[:4]}"


def _fill_years(combo_from, combo_to, years):
    """Заполнить фильтры периода: выбор сохраняется, если год ещё в списке,
    иначе — текущий год (аналог tk Combobox.set + _update_filters)."""
    current_year = str(datetime.now().year)
    from_val = combo_from.currentText()
    to_val = combo_to.currentText()
    combo_from.clear()
    combo_to.clear()
    combo_from.addItems(years)
    combo_to.addItems(years)
    if from_val not in years:
        from_val = current_year if current_year in years else (
            years[0] if years else current_year)
    if to_val not in years:
        to_val = current_year if current_year in years else (
            years[0] if years else current_year)
    combo_from.setCurrentText(from_val)
    combo_to.setCurrentText(to_val)


def _check_period(combo_from, combo_to):
    """(year_from, year_to) из фильтров или None, если период не задан/неверен.

    Предупреждение — как в tk: «Год «С» не может быть больше года «По»».
    """
    year_from = combo_from.currentText()
    year_to = combo_to.currentText()
    if not year_from or not year_to:
        return None
    if int(year_from) > int(year_to):
        QMessageBox.warning(combo_from.window(), "Неверный период",
                            "Год «С» не может быть больше года «По»")
        return None
    return year_from, year_to


def _draw_year_separators(ax, year_labels, count):
    """Вертикальные линии и номера годов на границах лет.

    Общий блок, четырежды повторявшийся в tk-версии (после ax.clear()).
    """
    unique_years = []
    for y in year_labels:
        if not unique_years or unique_years[-1] != y:
            unique_years.append(y)
    if len(unique_years) <= 1:
        return
    bt = blended_transform_factory(ax.transData, ax.transAxes)
    for i in range(count):
        if (year_labels[i] != unique_years[0]
                and year_labels[i] != year_labels[i - 1]):
            px = i - 0.5
            ax.axvline(x=px, color=ui_theme_qt.TEXT_2, linewidth=0.8, alpha=0.7)
            ax.text(px, -0.15, str(year_labels[i]), transform=bt,
                    ha='center', va='top', fontsize=9, fontweight='bold')


def _apply_widths(table, widths):
    """Ширины колонок (аналог tree.column(width=...) в tk)."""
    header = table.horizontalHeader()
    header.setStretchLastSection(False)
    for i, width in enumerate(widths):
        header.resizeSection(i, width)


def _set_metric(label, text, variant=None):
    """Значение метрики + цветной вариант (None/success/danger) с repolish.

    MetricLabel задаёт цвет QSS-селекторами QLabel#metric / QLabel[metric=...];
    при смене варианта нужно снять objectName и переотрисовать виджет
    (селекторы по свойствам в QSS не пересчитываются сами).
    """
    label.setText(text)
    if variant:
        label.setObjectName('')
        label.setProperty('metric', variant)
    else:
        label.setProperty('metric', '')
        label.setObjectName('metric')
    style = label.style()
    style.unpolish(label)
    style.polish(label)
    label.update()


def _fmt_2(value):
    """Число с двумя знаками (None -> '')."""
    return '' if value is None else f"{value:.2f}"


def _fmt_2_or_dash(value):
    """Число с двумя знаками; None -> «—» (Доход/Доходность %)."""
    return '—' if value is None else f"{value:.2f}"


def _fmt_signed(value):
    """Число со знаком; None -> «—» (Доход за месяц)."""
    return '—' if value is None else f"{value:+.2f}"


def _fmt_month(value):
    """'2025-03' -> 'Мар 2025' (fmt колонки месяца)."""
    return '' if not value else _month_display(value)


def _fmt_qty(value):
    """Количество: целое — без знака, дробное — 4 знака (как в tk)."""
    if value is None:
        return ''
    return f"{value:.4f}" if value != int(value) else str(int(value))


def _fmt_pl(value):
    """Прибыль/убыток: «+5000.00» / «-1200.00» / «—» (как в tk)."""
    if value is None:
        return '—'
    return f"+{value:.2f}" if value >= 0 else f"{value:.2f}"


# ═══════════════════════════════════════════════════════════
#  Вкладка «Динамика портфеля»
# ═══════════════════════════════════════════════════════════

class DynamicsTab(QWidget):
    """Вкладка динамики портфеля: линии Итого/Активы/Деньги + таблица."""

    def __init__(self, parent=None, controller=None):
        super().__init__(parent)
        self.controller = controller
        self._create_ui()
        self._update_filters()
        self.year_from_combo.currentIndexChanged.connect(
            lambda _=0: self.refresh())
        self.year_to_combo.currentIndexChanged.connect(
            lambda _=0: self.refresh())
        self.refresh()

    # -- создание интерфейса -------------------------------------------------

    def _create_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        # Фильтры периода
        filters = QHBoxLayout()
        filters.setSpacing(6)
        filters.addWidget(QLabel('Период:'))
        self.year_from_combo = QComboBox()
        self.year_from_combo.setMinimumWidth(90)
        filters.addWidget(self.year_from_combo)
        filters.addWidget(QLabel('—'))
        self.year_to_combo = QComboBox()
        self.year_to_combo.setMinimumWidth(90)
        filters.addWidget(self.year_to_combo)
        filters.addStretch(1)
        layout.addLayout(filters)

        # График
        self.figure = Figure(figsize=(8, 4))
        self.figure.set_tight_layout(True)
        self.ax = self.figure.add_subplot(111)
        self.canvas = FigureCanvasQTAgg(self.figure)
        layout.addWidget(self.canvas, 3)

        # Таблица «Доходность»
        table_card = ui_kit.Card()
        card_layout = QVBoxLayout(table_card)
        card_layout.setContentsMargins(10, 10, 10, 10)
        card_layout.setSpacing(6)
        title = QLabel('Доходность')
        title.setObjectName('cardTitle')
        card_layout.addWidget(title)

        self.model = ui_kit.TableModel(self._columns(), [])
        self.table = ui_kit.make_table(self.model)
        _apply_widths(self.table, (120, 130, 130, 130, 130, 130, 110))
        card_layout.addWidget(self.table)
        layout.addWidget(table_card, 2)

    def _columns(self):
        """Колонки таблицы «Доходность» (7, как в tk)."""
        return [
            {'header': 'Месяц', 'key': 'ym', 'align': 'center',
             'fmt': _fmt_month},
            {'header': 'Ввод/вывод', 'key': 'dep_wdr', 'align': 'right',
             'fmt': _fmt_2},
            {'header': 'Активы', 'key': 'assets', 'align': 'right',
             'fmt': _fmt_2},
            {'header': 'Деньги', 'key': 'balance', 'align': 'right',
             'fmt': _fmt_2},
            {'header': 'Итого', 'key': 'total', 'align': 'right',
             'fmt': _fmt_2},
            {'header': 'Доход', 'key': 'income', 'align': 'right',
             'fmt': _fmt_signed},
            {'header': 'Доходность %', 'key': 'pct', 'align': 'right',
             'fmt': _fmt_2_or_dash},
        ]

    # -- фильтры ---------------------------------------------------------------

    def _update_filters(self):
        _fill_years(self.year_from_combo, self.year_to_combo,
                    get_snapshot_years())

    # -- обновление данных ------------------------------------------------------

    def refresh(self):
        period = _check_period(self.year_from_combo, self.year_to_combo)
        if period is None:
            return
        year_from, year_to = period
        account_id = _account_filter(self.controller)

        rows, prev_total_rub = get_analysis_monthly(year_from, year_to,
                                                    account_id)

        if not rows:
            self.ax.clear()
            self.ax.set_title("Нет данных")
            ui_theme_qt.style_chart(self.figure, self.ax)
            self.canvas.draw()
            self.model.set_rows([])
            return

        months = []
        year_labels = []
        balances = []
        assets_vals = []
        totals = []

        for r in rows:
            ym = r["ym"]
            months.append(MONTHS_RU[int(ym.split('-')[1]) - 1])
            year_labels.append(ym[:4])
            balances.append(r["balance_rub"] or 0)
            assets_vals.append(r["assets_value_rub"] or 0)
            totals.append(r["portfolio_total_rub"] or 0)

        self.ax.clear()
        if year_from == year_to:
            chart_title = f"Динамика портфеля — {year_from} г."
        else:
            chart_title = f"Динамика портфеля — {year_from}–{year_to} г."
        self.ax.set_title(chart_title, fontsize=12)

        x = list(range(len(months)))
        self.ax.plot(x, totals, color=ui_theme_qt.INFO, linewidth=2,
                     label='Итого портфель')
        self.ax.plot(x, assets_vals, color=ui_theme_qt.ACCENT_STRONG,
                     linewidth=2, label='Активы')
        self.ax.plot(x, balances, color=ui_theme_qt.WARNING, linewidth=2,
                     label='Деньги на счету')

        _draw_year_separators(self.ax, year_labels, len(months))

        self.ax.set_xticks(x)
        self.ax.set_xticklabels(months, fontsize=8)
        self.ax.set_ylabel('Руб')
        self.ax.legend()
        self.ax.grid(True, alpha=0.3)
        self.ax.yaxis.set_major_formatter(FuncFormatter(_format_rub))
        self.ax.tick_params(axis='y', labelsize=7)
        ui_theme_qt.style_chart(self.figure, self.ax)
        self.canvas.draw()

        # Таблица: доход считается цепочкой от prev_total (как в tk)
        table_rows = []
        prev_total = prev_total_rub
        for r in rows:
            dep = r["deposits"] or 0
            wdr = r["withdrawals"] or 0
            assets = r["assets_value_rub"] or 0
            bal = r["balance_rub"] or 0
            total = r["portfolio_total_rub"] or 0

            if prev_total is not None:
                income = total - (prev_total + dep - wdr)
                base = prev_total + dep
                pct = (income / base) * 100 if base != 0 else None
            else:
                income = None
                pct = None

            table_rows.append({
                'ym': r["ym"],
                'dep_wdr': dep - wdr,
                'assets': assets,
                'balance': bal,
                'total': total,
                'income': income,
                'pct': pct,
            })
            prev_total = total

        self.model.set_rows(table_rows)


# ═══════════════════════════════════════════════════════════
#  Вкладка «Доходы»
# ═══════════════════════════════════════════════════════════

class IncomeTab(QWidget):
    """Вкладка доходов (купоны и дивиденды): stacked bar + таблица."""

    def __init__(self, parent=None, controller=None):
        super().__init__(parent)
        self.controller = controller
        self._hover_bars = []      # список (month_label, coupons, dividends)
        self._tooltip = None
        self._bar_rects = []       # список (bar_coupon, bar_dividend)
        self._create_ui()
        self._update_filters()
        self.year_from_combo.currentIndexChanged.connect(
            lambda _=0: self.refresh())
        self.year_to_combo.currentIndexChanged.connect(
            lambda _=0: self.refresh())
        self.type_combo.currentIndexChanged.connect(
            lambda _=0: self.refresh())
        self.refresh()

    # -- создание интерфейса -------------------------------------------------

    def _create_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        # Фильтры
        filters = QHBoxLayout()
        filters.setSpacing(6)
        filters.addWidget(QLabel('Период:'))
        self.year_from_combo = QComboBox()
        self.year_from_combo.setMinimumWidth(90)
        filters.addWidget(self.year_from_combo)
        filters.addWidget(QLabel('—'))
        self.year_to_combo = QComboBox()
        self.year_to_combo.setMinimumWidth(90)
        filters.addWidget(self.year_to_combo)

        filters.addWidget(QLabel('Тип:'))
        self.type_combo = QComboBox()
        self.type_combo.setMinimumWidth(130)
        self.type_combo.addItems(['Все доходы', 'Купоны', 'Дивиденды'])
        filters.addWidget(self.type_combo)
        filters.addStretch(1)
        layout.addLayout(filters)

        # График
        self.figure = Figure(figsize=(8, 4))
        self.figure.set_tight_layout(True)
        self.ax = self.figure.add_subplot(111)
        self.canvas = FigureCanvasQTAgg(self.figure)
        layout.addWidget(self.canvas, 2)

        # Аннотация-подсказка (пересоздаётся в refresh() после ax.clear())
        self._create_tooltip()

        # Привязка движения мыши (QtAgg-бэкенд шлёт те же mpl-события)
        self.canvas.mpl_connect("motion_notify_event", self._on_hover)
        self.canvas.mpl_connect("axes_leave_event", self._on_leave)

        # Таблица
        table_card = ui_kit.Card()
        card_layout = QVBoxLayout(table_card)
        card_layout.setContentsMargins(10, 10, 10, 10)
        card_layout.setSpacing(6)
        title = QLabel('Доходы')
        title.setObjectName('cardTitle')
        card_layout.addWidget(title)

        self.model = ui_kit.TableModel(self._columns(), [])
        self.table = ui_kit.make_table(self.model)
        _apply_widths(self.table, (90, 90, 180, 80, 90, 60, 120, 140))
        card_layout.addWidget(self.table)
        layout.addWidget(table_card, 2)

    def _columns(self):
        """Колонки таблицы доходов (8, как в tk)."""
        return [
            {'header': 'Месяц', 'key': 'month', 'align': 'center',
             'fmt': _fmt_month},
            {'header': 'Тикер', 'key': 'ticker', 'align': 'center'},
            {'header': 'Название актива', 'key': 'name'},
            {'header': 'Тип', 'key': 'type', 'align': 'center'},
            {'header': 'Сумма', 'key': 'amount', 'align': 'right',
             'fmt': _fmt_2},
            {'header': 'Валюта', 'key': 'currency', 'align': 'center'},
            {'header': 'Сумма в рублях', 'key': 'amount_rub', 'align': 'right',
             'fmt': _fmt_2},
            {'header': 'Счёт', 'key': 'account'},
        ]

    # -- фильтры ---------------------------------------------------------------

    def _update_filters(self):
        _fill_years(self.year_from_combo, self.year_to_combo,
                    get_transaction_years())

    # -- обновление данных ------------------------------------------------------

    def refresh(self):
        period = _check_period(self.year_from_combo, self.year_to_combo)
        if period is None:
            return
        year_from, year_to = period
        account_id = _account_filter(self.controller)
        type_filter = self.type_combo.currentText()

        rows = get_income_transactions(year_from, year_to, account_id,
                                       type_filter)
        totals = get_income_monthly_totals(year_from, year_to, account_id,
                                           type_filter)

        if not rows:
            self.ax.clear()
            self.ax.set_axisbelow(True)
            self._create_tooltip()
            self._bar_rects = []
            self._hover_bars = []
            self.ax.set_title("Нет данных")
            ui_theme_qt.style_chart(self.figure, self.ax)
            self.canvas.draw()
            self.model.set_rows([])
            return

        # ── Агрегация по месяцам для графика ──
        monthly = {}
        for r in totals:
            m = r["month"]
            if m not in monthly:
                monthly[m] = {'купон': 0.0, 'дивиденд': 0.0}
            rate = _rate_for_currency(r["currency_code"])
            val = (r["total_amount"] or 0) * rate
            monthly[m][r["tx_type"]] += val

        # Собираем отсортированные месяцы и названия
        sorted_months = sorted(monthly.keys())
        month_names = []
        year_labels = []
        coupons = []
        dividends = []

        for m in sorted_months:
            year_labels.append(m[:4])
            month_names.append(MONTHS_RU[int(m.split('-')[1]) - 1])
            coupons.append(monthly[m]['купон'])
            dividends.append(monthly[m]['дивиденд'])

        total_income_rub = sum(m['купон'] + m['дивиденд']
                               for m in monthly.values())

        # ── График (stacked bar) ──
        self.ax.clear()
        # Сетка под столбцами: дефолтный axes.axisbelow='line' даёт сетке
        # zorder 1.5 и рисует её поверх патчей ax.bar (zorder 1).
        self.ax.set_axisbelow(True)
        self._create_tooltip()
        self._bar_rects = []
        self._hover_bars = []
        total_str = f"{total_income_rub:,.2f}".replace(",", " ")
        if year_from == year_to:
            chart_title = f"Доходы — {year_from} г. (итого: {total_str} ₽)"
        else:
            chart_title = (f"Доходы — {year_from}–{year_to} г. "
                           f"(итого: {total_str} ₽)")
        self.ax.set_title(chart_title, fontsize=12)

        x = list(range(len(month_names)))
        width = 0.6

        if type_filter == 'Все доходы':
            bars_c = self.ax.bar(x, coupons, width, label='Купоны',
                                 color=ui_theme_qt.WARNING)
            bars_d = self.ax.bar(x, dividends, width, bottom=coupons,
                                 label='Дивиденды',
                                 color=ui_theme_qt.ACCENT_STRONG)
            self._bar_rects = list(zip(bars_c, bars_d))
        elif type_filter == 'Купоны':
            bars_c = self.ax.bar(x, coupons, width, label='Купоны',
                                 color=ui_theme_qt.WARNING)
            self._bar_rects = [(b, None) for b in bars_c]
        elif type_filter == 'Дивиденды':
            bars_d = self.ax.bar(x, dividends, width, label='Дивиденды',
                                 color=ui_theme_qt.ACCENT_STRONG)
            self._bar_rects = [(None, b) for b in bars_d]
        self._hover_bars = list(zip(month_names, coupons, dividends))

        _draw_year_separators(self.ax, year_labels, len(month_names))

        self.ax.set_xticks(x)
        self.ax.set_xticklabels(month_names, rotation=45, ha='right')
        self.ax.set_ylabel('Руб')

        self.ax.legend(loc='upper left')

        self.ax.grid(True, alpha=0.3, axis='y')
        self.ax.yaxis.set_major_formatter(FuncFormatter(_format_rub))
        self.ax.tick_params(axis='y', labelsize=7)
        ui_theme_qt.style_chart(self.figure, self.ax)
        self.canvas.draw()

        # ── Таблица ──
        type_display = {'купон': 'Купон', 'дивиденд': 'Дивиденд'}
        table_rows = []
        for r in rows:
            amount = r["amount"] or 0
            currency = r["currency_code"] or "RUB"
            rate = _rate_for_currency(currency)
            amount_rub = amount * rate

            table_rows.append({
                'month': r["month"],
                'ticker': r["ticker"] or '',
                'name': r["asset_name"] or '',
                'type': type_display.get(r["tx_type"], r["tx_type"]),
                'amount': amount,
                'currency': currency,
                'amount_rub': amount_rub,
                'account': r["account_name"] or '',
            })

        self.model.set_rows(table_rows)

    def _create_tooltip(self):
        """Создать аннотацию-подсказку на self.ax.

        Вызывается после каждого ax.clear() в refresh(), т.к. clear() удаляет
        все artists (включая аннотации) с оси.
        """
        self._tooltip = self.ax.annotate(
            "", xy=(0, 0), xytext=(-15, 14), textcoords="offset points",
            bbox=dict(boxstyle="round,pad=0.4",
                      fc=ui_theme_qt.WARNING_SOFT,
                      ec=ui_theme_qt.TEXT_2, lw=0.8),
            fontsize=9, annotation_clip=False, horizontalalignment='right',
        )
        self._tooltip.set_visible(False)

    def _on_hover(self, event):
        """Показать всплывающую сумму при наведении на столбец."""
        if event.inaxes != self.ax or not getattr(self, "_bar_rects", None):
            if self._tooltip.get_visible():
                self._tooltip.set_visible(False)
                self.canvas.draw_idle()
            return

        for idx, (b_c, b_d) in enumerate(self._bar_rects):
            rects = [r for r in (b_c, b_d) if r is not None]
            if any(r.contains(event)[0] for r in rects):
                month, cp, dv = self._hover_bars[idx]
                total = cp + dv
                lines = [f"{month}:  {total:,.2f} ₽".replace(",", " ")]
                if b_c is not None and cp:
                    lines.append(f"  купоны: {cp:,.2f}".replace(",", " "))
                if b_d is not None and dv:
                    lines.append(f"  дивиденды: {dv:,.2f}".replace(",", " "))
                # Привязка к курсору: подсказка чуть выше и правее мышки
                self._tooltip.xy = (event.xdata, event.ydata)
                self._tooltip.set_text("\n".join(lines))
                self._tooltip.set_visible(True)
                self.canvas.draw_idle()
                return

        if self._tooltip.get_visible():
            self._tooltip.set_visible(False)
            self.canvas.draw_idle()

    def _on_leave(self, _event):
        """Скрыть подсказку при уходе мыши с оси."""
        if self._tooltip.get_visible():
            self._tooltip.set_visible(False)
            self.canvas.draw_idle()


# ═══════════════════════════════════════════════════════════
#  Вкладка «Финрез» (Финансовый результат)
# ═══════════════════════════════════════════════════════════

def _deal_row_colors(row, _index):
    """Цветные строки «Финреза»: прибыль — зелёные, убыток — красные.

    Как в tk-версии, менялся только foreground (None — обычная строка).
    Цвета читаются в момент отрисовки — после смены темы обновятся сами.
    """
    profit = row['profit']
    if profit is None:
        return None
    if profit >= 0:
        return (None, ui_theme_qt.POSITIVE)
    return (None, ui_theme_qt.DANGER)


class DealsTab(QWidget):
    """Вкладка финансового результата (покупки и продажи)."""

    def __init__(self, parent=None, controller=None):
        super().__init__(parent)
        self.controller = controller
        self._hover_bars = []      # список (подпись «Мар 2025», сумма столбца)
        self._tooltip = None       # аннотация-подсказка (пересоздаётся в refresh())
        self._bar_rects = {}       # индекс месяца -> его столбец (прибыль/убыток)
        self._create_ui()
        self._update_filters()
        self.year_from_combo.currentIndexChanged.connect(
            lambda _=0: self.refresh())
        self.year_to_combo.currentIndexChanged.connect(
            lambda _=0: self.refresh())
        self.type_combo.currentIndexChanged.connect(
            lambda _=0: self.refresh())
        self.refresh()

    # -- создание интерфейса -------------------------------------------------

    def _create_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        # Фильтры
        filters = QHBoxLayout()
        filters.setSpacing(6)
        filters.addWidget(QLabel('Период:'))
        self.year_from_combo = QComboBox()
        self.year_from_combo.setMinimumWidth(90)
        filters.addWidget(self.year_from_combo)
        filters.addWidget(QLabel('—'))
        self.year_to_combo = QComboBox()
        self.year_to_combo.setMinimumWidth(90)
        filters.addWidget(self.year_to_combo)

        filters.addWidget(QLabel('Тип:'))
        self.type_combo = QComboBox()
        self.type_combo.setMinimumWidth(110)
        self.type_combo.addItems(['Все', 'Покупки', 'Продажи'])
        filters.addWidget(self.type_combo)
        filters.addStretch(1)
        layout.addLayout(filters)

        # График
        self.figure = Figure(figsize=(8, 4))
        self.figure.set_tight_layout(True)
        self.ax = self.figure.add_subplot(111)
        self.canvas = FigureCanvasQTAgg(self.figure)
        layout.addWidget(self.canvas, 3)

        # Подсказка при наведении на столбец — сумма месяца (как в «Доходах»)
        self._create_tooltip()
        self.canvas.mpl_connect("motion_notify_event", self._on_hover)
        self.canvas.mpl_connect("axes_leave_event", self._on_leave)

        # Таблица
        table_card = ui_kit.Card()
        card_layout = QVBoxLayout(table_card)
        card_layout.setContentsMargins(10, 10, 10, 10)
        card_layout.setSpacing(6)
        title = QLabel('Финрез')
        title.setObjectName('cardTitle')
        card_layout.addWidget(title)

        self.model = ui_kit.TableModel(self._columns(),
                                       row_colors=_deal_row_colors)
        self.table = ui_kit.make_table(self.model)
        _apply_widths(self.table, (100, 90, 180, 80, 80, 90, 100, 60, 120,
                                   140, 120))
        card_layout.addWidget(self.table)

        # Пустое состояние (в tk подпись лежала внутри Treeview)
        self.empty_label = ui_kit.MutedLabel('Нет сделок за выбранный период')
        self.empty_label.setAlignment(Qt.AlignCenter)
        self.empty_label.setVisible(False)
        card_layout.addWidget(self.empty_label)
        layout.addWidget(table_card, 2)

        # Итоговая строка
        self.total_label = QLabel(
            'Всего покупок: 0 | Всего продаж: 0 | '
            'Прибыль/убыток от продаж: 0.00 ₽')
        layout.addWidget(self.total_label)

    def _columns(self):
        """Колонки «Финреза» (11, как в tk; сортировка — кликом по заголовку)."""
        return [
            {'header': 'Дата', 'key': 'date', 'align': 'center'},
            {'header': 'Тикер', 'key': 'ticker', 'align': 'center'},
            {'header': 'Название актива', 'key': 'name'},
            {'header': 'Тип', 'key': 'type', 'align': 'center'},
            {'header': 'Количество', 'key': 'qty', 'align': 'right',
             'fmt': _fmt_qty},
            {'header': 'Цена', 'key': 'price', 'align': 'right',
             'fmt': _fmt_2},
            {'header': 'Сумма', 'key': 'amount', 'align': 'right',
             'fmt': _fmt_2},
            {'header': 'Валюта', 'key': 'currency', 'align': 'center'},
            {'header': 'Сумма в рублях', 'key': 'amount_rub', 'align': 'right',
             'fmt': _fmt_2},
            {'header': 'Счёт', 'key': 'account'},
            {'header': 'Прибыль/убыток', 'key': 'profit', 'align': 'right',
             'fmt': _fmt_pl},
        ]

    # -- фильтры ---------------------------------------------------------------

    def _update_filters(self):
        _fill_years(self.year_from_combo, self.year_to_combo,
                    get_transaction_years())

    # -- обновление данных ------------------------------------------------------

    def refresh(self):
        period = _check_period(self.year_from_combo, self.year_to_combo)
        if period is None:
            return
        year_from, year_to = period
        account_id = _account_filter(self.controller)
        type_filter = self.type_combo.currentText()

        rows = get_deal_transactions(year_from, year_to, account_id,
                                     type_filter)

        # ── Агрегация прибыли по месяцам ──
        monthly_profits = {}
        for r in rows:
            if r["tx_type"] == 'продажа' and r["profit"] is not None:
                currency = r["currency_code"] or "RUB"
                rate = _rate_for_currency(currency)
                profit_rub = r["profit"] * rate
                month = r["date"][:7]
                monthly_profits[month] = monthly_profits.get(month, 0.0) \
                    + profit_rub

        sorted_months = sorted(monthly_profits.keys())
        month_names = []
        year_labels = []
        profit_values = []

        for m in sorted_months:
            year_labels.append(m[:4])
            month_names.append(MONTHS_RU[int(m.split('-')[1]) - 1])
            profit_values.append(monthly_profits[m])

        # ── График ──
        self.ax.clear()
        # Сетка под столбцами (дефолтный axes.axisbelow='line' рисует её
        # поверх патчей ax.bar) и подсказка заново: clear() удаляет всех
        # artists с оси, включая аннотацию.
        self.ax.set_axisbelow(True)
        self._create_tooltip()
        if month_names:
            if year_from == year_to:
                chart_title = f"Финрез — {year_from} г."
            else:
                chart_title = f"Финрез — {year_from}–{year_to} г."
            self.ax.set_title(chart_title, fontsize=12)

            x = list(range(len(month_names)))
            profit_x = [i for i, p in enumerate(profit_values) if p >= 0]
            profit_y = [profit_values[i] for i in profit_x]
            loss_x = [i for i, p in enumerate(profit_values) if p < 0]
            loss_y = [profit_values[i] for i in loss_x]
            self._bar_rects = {}
            if profit_x:
                profit_rects = self.ax.bar(profit_x, profit_y,
                                            color=ui_theme_qt.POSITIVE,
                                            label='Прибыль')
                for i, rect in zip(profit_x, profit_rects):
                    self._bar_rects[i] = rect
            if loss_x:
                loss_rects = self.ax.bar(loss_x, loss_y,
                                         color=ui_theme_qt.DANGER,
                                         label='Убыток')
                for i, rect in zip(loss_x, loss_rects):
                    self._bar_rects[i] = rect
            # Подписи для подсказки: месяц + год (при периоде за несколько
            # лет голые «Мар» повторялись бы). У месяца ровно один столбец.
            month_labels = [f"{name} {year}"
                            for name, year in zip(month_names, year_labels)]
            self._hover_bars = list(zip(month_labels, profit_values))
            self.ax.axhline(y=0, color=ui_theme_qt.TEXT_2, linewidth=0.5)

            _draw_year_separators(self.ax, year_labels, len(month_names))

            self.ax.set_xticks(x)
            self.ax.set_xticklabels(month_names, rotation=45, ha='right')
            self.ax.set_ylabel('Руб')

            self.ax.legend(loc='upper left')
            self.ax.grid(True, alpha=0.3, axis='y')
            self.ax.yaxis.set_major_formatter(FuncFormatter(_format_rub))
            self.ax.tick_params(axis='y', labelsize=7)
        else:
            # Как в «Доходах»: без продаж сбрасываем и бары для hover, чтобы
            # подсказка не ссылалась на столбцы прошлой отрисовки.
            self._bar_rects = {}
            self._hover_bars = []
            self.ax.set_title("Нет данных о продажах")
        ui_theme_qt.style_chart(self.figure, self.ax)
        self.canvas.draw()

        # ── Таблица ──
        self.empty_label.setVisible(not rows)
        self.table.setVisible(bool(rows))

        if not rows:
            self.model.set_rows([])
            self.total_label.setText(
                'Всего покупок: 0 | Всего продаж: 0 | '
                'Прибыль/убыток от продаж: 0.00 ₽')
            return

        buy_total_rub = 0.0
        sell_total_rub = 0.0
        total_profit = 0.0

        type_display = {'покупка': 'Покупка', 'продажа': 'Продажа'}
        table_rows = []

        for r in rows:
            qty = r["qty"] or 0
            price = r["price"] or 0
            amount = qty * price
            currency = r["currency_code"] or "RUB"
            rate = _rate_for_currency(currency)
            amount_rub = amount * rate
            profit_loss = r["profit"]

            tx = r["tx_type"]
            if tx == 'покупка':
                buy_total_rub += amount_rub
            elif tx == 'продажа':
                sell_total_rub += amount_rub
                if profit_loss is not None:
                    total_profit += profit_loss

            table_rows.append({
                'date': r["date"],
                'ticker': r["ticker"] or '',
                'name': r["asset_name"] or '',
                'type': type_display.get(tx, tx),
                'qty': qty,
                'price': price,
                'amount': amount,
                'currency': currency,
                'amount_rub': amount_rub,
                'account': r["account_name"] or '',
                'profit': profit_loss,
            })

        self.model.set_rows(table_rows)

        self.total_label.setText(
            f'Всего покупок: {buy_total_rub:.2f} ₽ | '
            f'Всего продаж: {sell_total_rub:.2f} ₽ | '
            f'Прибыль/убыток от продаж: {total_profit:+.2f} ₽')

    # -- подсказка при наведении на столбец (как в IncomeTab) ---------------

    def _create_tooltip(self):
        """Создать аннотацию-подсказку на self.ax.

        Вызывается после каждого ax.clear() в refresh(), т.к. clear() удаляет
        все artists (включая аннотации) с оси.
        """
        self._tooltip = self.ax.annotate(
            "", xy=(0, 0), xytext=(-15, 14), textcoords="offset points",
            bbox=dict(boxstyle="round,pad=0.4",
                      fc=ui_theme_qt.WARNING_SOFT,
                      ec=ui_theme_qt.TEXT_2, lw=0.8),
            fontsize=9, annotation_clip=False, horizontalalignment='right',
        )
        self._tooltip.set_visible(False)

    def _on_hover(self, event):
        """Показать всплывающую сумму месяца при наведении на его столбец."""
        if event.inaxes != self.ax or not getattr(self, "_bar_rects", None):
            if self._tooltip.get_visible():
                self._tooltip.set_visible(False)
                self.canvas.draw_idle()
            return

        for idx, rect in self._bar_rects.items():
            if rect.contains(event)[0]:
                label, value = self._hover_bars[idx]
                # Привязка к курсору: подсказка чуть выше и правее мышки
                self._tooltip.xy = (event.xdata, event.ydata)
                self._tooltip.set_text(
                    f"{label}:  {value:+,.2f} ₽".replace(",", " "))
                self._tooltip.set_visible(True)
                self.canvas.draw_idle()
                return

        if self._tooltip.get_visible():
            self._tooltip.set_visible(False)
            self.canvas.draw_idle()

    def _on_leave(self, _event):
        """Скрыть подсказку при уходе мыши с оси."""
        if self._tooltip.get_visible():
            self._tooltip.set_visible(False)
            self.canvas.draw_idle()


# ═══════════════════════════════════════════════════════════
#  Вкладка «Эффективность» (TWR / XIRR)
# ═══════════════════════════════════════════════════════════

class PerformanceTab(QWidget):
    """Вкладка эффективности: TWR (линия/бары) и XIRR/TWR (цифры)."""

    def __init__(self, parent=None, controller=None):
        super().__init__(parent)
        self.controller = controller
        # Состояние для перерисовки при смене вида графика
        self._year_from = None
        self._year_to = None
        self._has_data = False
        self._twr_points = []
        self._twr_total = 0.0
        self._create_ui()
        self._update_filters()
        self.year_from_combo.currentIndexChanged.connect(
            lambda _=0: self.refresh())
        self.year_to_combo.currentIndexChanged.connect(
            lambda _=0: self.refresh())
        self.view_combo.currentIndexChanged.connect(
            lambda _=0: self._draw_chart())
        self.refresh()

    # -- создание интерфейса -------------------------------------------------

    def _create_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        # Фильтры: период + переключатель вида графика
        filters = QHBoxLayout()
        filters.setSpacing(6)
        filters.addWidget(QLabel('Период:'))
        self.year_from_combo = QComboBox()
        self.year_from_combo.setMinimumWidth(90)
        filters.addWidget(self.year_from_combo)
        filters.addWidget(QLabel('—'))
        self.year_to_combo = QComboBox()
        self.year_to_combo.setMinimumWidth(90)
        filters.addWidget(self.year_to_combo)

        filters.addWidget(QLabel('Вид:'))
        self.view_combo = QComboBox()
        self.view_combo.setMinimumWidth(140)
        self.view_combo.addItems(["Накопительная", "По месяцам"])
        filters.addWidget(self.view_combo)
        filters.addStretch(1)
        layout.addLayout(filters)

        # Карточки метрик: XIRR (слева) и TWR (справа)
        metrics = QHBoxLayout()
        metrics.setSpacing(8)

        xirr_card = ui_kit.Card()
        xirr_layout = QVBoxLayout(xirr_card)
        xirr_layout.setContentsMargins(12, 10, 12, 10)
        xirr_layout.setSpacing(4)
        xirr_title = QLabel('Внутренняя доходность (XIRR)')
        xirr_title.setObjectName('cardTitle')
        xirr_title.setAlignment(Qt.AlignCenter)
        xirr_layout.addWidget(xirr_title)
        self.xirr_label = ui_kit.MetricLabel('—')
        self.xirr_label.setAlignment(Qt.AlignCenter)
        xirr_layout.addWidget(self.xirr_label)
        xirr_caption = ui_kit.MutedLabel('годовых')
        xirr_caption.setAlignment(Qt.AlignCenter)
        xirr_layout.addWidget(xirr_caption)
        metrics.addWidget(xirr_card, 1)

        twr_card = ui_kit.Card()
        twr_layout = QVBoxLayout(twr_card)
        twr_layout.setContentsMargins(12, 10, 12, 10)
        twr_layout.setSpacing(4)
        twr_title = QLabel('Чистый прирост активов (TWR)')
        twr_title.setObjectName('cardTitle')
        twr_title.setAlignment(Qt.AlignCenter)
        twr_layout.addWidget(twr_title)
        self.twr_label = ui_kit.MetricLabel('—')
        self.twr_label.setAlignment(Qt.AlignCenter)
        twr_layout.addWidget(self.twr_label)
        twr_caption = ui_kit.MutedLabel('за период')
        twr_caption.setAlignment(Qt.AlignCenter)
        twr_layout.addWidget(twr_caption)
        metrics.addWidget(twr_card, 1)

        layout.addLayout(metrics)

        # График TWR
        self.figure = Figure(figsize=(8, 4))
        self.figure.set_tight_layout(True)
        self.ax = self.figure.add_subplot(111)
        self.canvas = FigureCanvasQTAgg(self.figure)
        layout.addWidget(self.canvas, 1)

    # -- фильтры ---------------------------------------------------------------

    def _update_filters(self):
        _fill_years(self.year_from_combo, self.year_to_combo,
                    get_snapshot_years())

    # -- обновление данных ------------------------------------------------------

    def refresh(self):
        period = _check_period(self.year_from_combo, self.year_to_combo)
        if period is None:
            return
        year_from, year_to = period

        account_id = _account_filter(self.controller)
        rows, prev_total = get_analysis_monthly(year_from, year_to,
                                                account_id)

        # Параметры для перерисовки при смене вида
        self._year_from = year_from
        self._year_to = year_to
        self._has_data = bool(rows)

        if not rows:
            _set_metric(self.xirr_label, "—")
            _set_metric(self.twr_label, "—")
            self._twr_points = []
            self._twr_total = 0.0
            self._draw_chart()
            return

        # ── TWR: ряд и итог ──
        twr_points, twr_total = twr_series(rows, prev_total)

        # ── XIRR: денежные потоки ──
        # prev_total — стоимость портфеля на конец декабря года,
        # предшествующего периоду
        start_ym = f"{int(year_from) - 1}-12"
        cashflows = build_xirr_cashflows(rows, prev_total, start_ym)
        xirr_rate = xirr(cashflows)

        # ── Карточки ──
        if xirr_rate is not None:
            _set_metric(self.xirr_label, f"{xirr_rate * 100:+.2f} %",
                        'success' if xirr_rate >= 0 else 'danger')
        else:
            _set_metric(self.xirr_label, "—")

        _set_metric(self.twr_label, f"{twr_total * 100:+.2f} %",
                    'success' if twr_total >= 0 else 'danger')

        # Сохраняем данные для перерисовки при смене вида
        self._twr_points = twr_points
        self._twr_total = twr_total
        self._draw_chart()

    # -- отрисовка графика по текущему виду ────────────────────────────────────

    def _draw_chart(self):
        self.ax.clear()

        # Нет данных
        if not self._has_data:
            self.ax.set_title("Нет данных за выбранный период", fontsize=12)
            self.ax.set_xticks([])
            self.ax.set_yticks([])
            ui_theme_qt.style_chart(self.figure, self.ax)
            self.canvas.draw()
            return

        twr_points = self._twr_points
        twr_total = self._twr_total
        year_from = self._year_from
        year_to = self._year_to

        # Разбор точек ряда
        months = []
        year_labels = []
        for ym, _monthly_pct, _cum_pct in twr_points:
            mn = int(ym.split('-')[1])
            months.append(MONTHS_RU[mn - 1])
            year_labels.append(ym[:4])

        x = list(range(len(months)))
        view = self.view_combo.currentText()

        if view == "По месяцам":
            # Помесячный TWR: прибыль — зелёные столбцы вверх,
            # убыток — красные столбцы вниз
            monthly_vals = [p[1] for p in twr_points]
            pos = [v if v >= 0 else 0.0 for v in monthly_vals]
            neg = [v if v < 0 else 0.0 for v in monthly_vals]
            self.ax.bar(x, pos, color=ui_theme_qt.POSITIVE, width=0.65,
                        edgecolor='none')
            self.ax.bar(x, neg, color=ui_theme_qt.DANGER, width=0.65,
                        edgecolor='none')
            self.ax.axhline(y=0, color=ui_theme_qt.TEXT_2, linewidth=0.6)

            # Подписи значений над/под каждым баром
            for i, v in enumerate(monthly_vals):
                if v >= 0:
                    self.ax.text(i, v, f"{v:+.2f}%", ha='center', va='bottom',
                                 color=ui_theme_qt.POSITIVE, fontsize=7)
                else:
                    self.ax.text(i, v, f"{v:+.2f}%", ha='center', va='top',
                                 color=ui_theme_qt.DANGER, fontsize=7)

            if year_from == year_to:
                chart_title = (f"Помесячная доходность портфеля (TWR, %) — "
                               f"{year_from} г.")
            else:
                chart_title = (f"Помесячная доходность портфеля (TWR, %) — "
                               f"{year_from}–{year_to} г.")
        else:
            # График накопительного TWR
            values = [p[2] for p in twr_points]
            line_color = (ui_theme_qt.POSITIVE if twr_total >= 0
                          else ui_theme_qt.DANGER)
            self.ax.plot(x, values, color=line_color, linewidth=2, marker='o',
                         markersize=4)
            self.ax.fill_between(x, values, 0, color=line_color, alpha=0.12)
            self.ax.axhline(y=0, color=ui_theme_qt.TEXT_2, linewidth=0.5)

            if year_from == year_to:
                chart_title = (f"Изменение доходности портфеля (TWR, %) — "
                               f"{year_from} г.")
            else:
                chart_title = (f"Изменение доходности портфеля (TWR, %) — "
                               f"{year_from}–{year_to} г.")

        self.ax.set_title(chart_title, fontsize=12)

        _draw_year_separators(self.ax, year_labels, len(months))

        self.ax.set_xticks(x)
        self.ax.set_xticklabels(months, rotation=45, ha='right', fontsize=8)
        self.ax.set_ylabel('TWR, %')
        self.ax.grid(True, alpha=0.3)
        self.ax.yaxis.set_major_formatter(
            FuncFormatter(lambda v, p: f"{v:.0f} %"))
        self.ax.tick_params(axis='y', labelsize=7)
        ui_theme_qt.style_chart(self.figure, self.ax)
        self.canvas.draw()


# ═══════════════════════════════════════════════════════════
#  AnalysisView — корневой вид с QTabWidget
# ═══════════════════════════════════════════════════════════

class AnalysisView(QWidget):
    """Вкладка анализа доходности портфеля (4 под-вкладки)."""

    def __init__(self, parent=None, controller=None):
        super().__init__(parent)
        self.controller = controller

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.tabs = QTabWidget()
        self.dynamics_tab = DynamicsTab(self.tabs, controller=self.controller)
        self.income_tab = IncomeTab(self.tabs, controller=self.controller)
        self.deals_tab = DealsTab(self.tabs, controller=self.controller)
        self.perf_tab = PerformanceTab(self.tabs, controller=self.controller)

        self.tabs.addTab(self.dynamics_tab, "Динамика портфеля")
        self.tabs.addTab(self.income_tab, "Доходы")
        self.tabs.addTab(self.deals_tab, "Финрез")
        self.tabs.addTab(self.perf_tab, "Эффективность")
        layout.addWidget(self.tabs)

        # При переключении вкладок обновляем данные активной.
        # Подключаем после addTab — иначе первая вкладка обновилась бы
        # дважды при создании (каждая вкладка уже обновила себя сама).
        self.tabs.currentChanged.connect(self._on_tab_change)

    def _on_tab_change(self, index):
        """Обновить данные при переключении вкладки (лениво, как в tk)."""
        tabs = (self.dynamics_tab, self.income_tab, self.deals_tab,
                self.perf_tab)
        if 0 <= index < len(tabs):
            tabs[index].refresh()

    def refresh(self):
        """Обновить все вкладки (при смене счёта в топбаре)."""
        self.dynamics_tab.refresh()
        self.income_tab.refresh()
        self.deals_tab.refresh()
        self.perf_tab.refresh()
