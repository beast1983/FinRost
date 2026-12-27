import tkinter as tk
import ttkbootstrap as tb
from tkinter import messagebox
from datetime import datetime
import matplotlib
matplotlib.use('TkAgg')
from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.transforms import blended_transform_factory
from matplotlib.ticker import FuncFormatter
from database import (
    get_snapshot_years,
    get_analysis_monthly,
    get_transaction_years,
    get_income_transactions,
    get_income_monthly_totals,
    get_exchange_rates,
    get_deal_transactions,
)
from performance import (
    xirr,
    twr_series,
    build_xirr_cashflows,
)
from table_utils import apply_zebra
import ui_theme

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


# ═══════════════════════════════════════════════════════════
#  Вкладка «Динамика портфеля»
# ═══════════════════════════════════════════════════════════

class DynamicsTab(tb.Frame):
    """Вкладка динамики портфеля (существующий код)."""

    def __init__(self, parent, controller=None):
        super().__init__(parent)
        self.controller = controller
        self._create_ui()
        self._update_filters()
        self.refresh()

    # ── получение ID счёта ──────────────────────────────────────

    def _get_account_filter(self):
        if self.controller and hasattr(self.controller, 'selected_account_id'):
            aid = self.controller.selected_account_id.get()
            if aid > 0:
                return aid
        return 'all'

    # ── создание интерфейса ──────────────────────────────────────

    def _create_ui(self):
        filter_frame = tb.Frame(self)
        filter_frame.pack(fill=tk.X, padx=10, pady=(10, 5))

        tb.Label(filter_frame, text="Период:").pack(side=tk.LEFT, padx=(0, 4))
        self.year_from_combo = tb.Combobox(
            filter_frame, state="readonly", width=8, justify=tk.CENTER,
        )
        self.year_from_combo.pack(side=tk.LEFT, padx=(0, 2))
        tb.Label(filter_frame, text="—").pack(side=tk.LEFT, padx=2)
        self.year_to_combo = tb.Combobox(
            filter_frame, state="readonly", width=8, justify=tk.CENTER,
        )
        self.year_to_combo.pack(side=tk.LEFT, padx=(0, 15))
        self.year_from_combo.bind('<<ComboboxSelected>>', lambda e: self.refresh())
        self.year_to_combo.bind('<<ComboboxSelected>>', lambda e: self.refresh())

        chart_frame = tb.Frame(self)
        chart_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=(5, 5))

        self.figure = Figure(figsize=(8, 4))
        self.ax = self.figure.add_subplot(111)
        self.canvas = FigureCanvasTkAgg(self.figure, master=chart_frame)
        self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)

        table_frame = ui_theme.LabelFrame(self, text="Доходность", padx=5, pady=5)
        table_frame.pack(fill=tk.X, padx=10, pady=(0, 10))

        columns = ('month', 'deposits', 'assets', 'balance', 'total', 'income', 'pct')
        self.tree = tb.Treeview(table_frame, columns=columns, show='headings')

        self.tree.heading('month', text='Месяц')
        self.tree.heading('deposits', text='Ввод/вывод')
        self.tree.heading('assets', text='Активы')
        self.tree.heading('balance', text='Деньги')
        self.tree.heading('total', text='Итого')
        self.tree.heading('income', text='Доход')
        self.tree.heading('pct', text='Доходность %')

        self.tree.column('month', width=120, anchor=tk.CENTER)
        self.tree.column('deposits', width=130, anchor=tk.E)
        self.tree.column('assets', width=130, anchor=tk.E)
        self.tree.column('balance', width=130, anchor=tk.E)
        self.tree.column('total', width=130, anchor=tk.E)
        self.tree.column('income', width=130, anchor=tk.E)
        self.tree.column('pct', width=110, anchor=tk.E)

        scrollbar = tb.Scrollbar(
            table_frame, orient=tk.VERTICAL, command=self.tree.yview,
        )
        self.tree.configure(yscroll=scrollbar.set)
        self.tree.pack(side=tk.LEFT, fill=tk.X, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

    # ── фильтры ──────────────────────────────────────────────────

    def _update_filters(self):
        current_year = str(datetime.now().year)
        from_val = self.year_from_combo.get() if self.year_from_combo['values'] else ''
        to_val = self.year_to_combo.get() if self.year_to_combo['values'] else ''

        years = get_snapshot_years()
        self.year_from_combo['values'] = years
        self.year_to_combo['values'] = years
        if not from_val or from_val not in years:
            from_val = current_year if current_year in years else years[0] if years else current_year
        if not to_val or to_val not in years:
            to_val = current_year if current_year in years else years[0] if years else current_year
        self.year_from_combo.set(from_val)
        self.year_to_combo.set(to_val)

    # ── обновление данных ────────────────────────────────────────

    def refresh(self):
        year_from = self.year_from_combo.get()
        year_to = self.year_to_combo.get()

        if int(year_from) > int(year_to):
            messagebox.showwarning("Неверный период", "Год «С» не может быть больше года «По»")
            return

        account_id = self._get_account_filter()

        rows, prev_total_rub = get_analysis_monthly(year_from, year_to, account_id)

        if not rows:
            self.ax.clear()
            self.ax.set_title("Нет данных")
            ui_theme.style_chart(self.figure, self.ax)
            self.canvas.draw()
            try:
                for item in self.tree.get_children():
                    self.tree.delete(item)
            except Exception:
                pass
            return

        from matplotlib.transforms import blended_transform_factory

        months = []
        year_labels = []
        balances = []
        assets_vals = []
        totals = []

        for r in rows:
            ym = r["ym"]
            month_num = int(ym.split('-')[1])
            yr = ym[:4]
            months.append(MONTHS_RU[month_num - 1])
            year_labels.append(yr)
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
        self.ax.plot(x, totals, color=ui_theme.INFO, linewidth=2, label='Итого портфель')
        self.ax.plot(x, assets_vals, color=ui_theme.ACCENT_STRONG, linewidth=2, label='Активы')
        self.ax.plot(x, balances, color=ui_theme.WARNING, linewidth=2, label='Деньги на счету')

        unique_years = []
        for y in year_labels:
            if not unique_years or unique_years[-1] != y:
                unique_years.append(y)

        if len(unique_years) > 1:
            bt = blended_transform_factory(self.ax.transData, self.ax.transAxes)
            for i in range(len(months)):
                if year_labels[i] != unique_years[0] and year_labels[i] != year_labels[i - 1]:
                    px = i - 0.5
                    self.ax.axvline(x=px, color=ui_theme.TEXT_2, linewidth=0.8, alpha=0.7)
                    self.ax.text(px, -0.15, str(year_labels[i]),
                                 transform=bt, ha='center', va='top', fontsize=9,
                                 fontweight='bold')

        self.ax.set_xticks(list(x))
        self.ax.set_xticklabels(months, fontsize=8)
        self.ax.set_ylabel('Руб')
        self.ax.legend()
        self.ax.grid(True, alpha=0.3)
        self.ax.yaxis.set_major_formatter(FuncFormatter(_format_rub))
        self.ax.tick_params(axis='y', labelsize=7)
        ui_theme.style_chart(self.figure, self.ax)
        self.figure.tight_layout()
        self.canvas.draw()

        try:
            for item in self.tree.get_children():
                self.tree.delete(item)
        except Exception:
            pass

        prev_total = prev_total_rub

        for r in rows:
            dep = r["deposits"] or 0
            wdr = r["withdrawals"] or 0
            assets = r["assets_value_rub"] or 0
            bal = r["balance_rub"] or 0
            total = r["portfolio_total_rub"] or 0

            month_num = int(r["ym"].split('-')[1])
            month_display = f"{MONTHS_RU[month_num - 1]} {r['ym'][:4]}"

            if prev_total is not None:
                income = total - (prev_total + dep - wdr)
                income_str = f"{income:+.2f}"
                base = prev_total + dep
                if base != 0:
                    pct = (income / base) * 100
                    pct_str = f"{pct:.2f}"
                else:
                    pct_str = "\u2014"
            else:
                income_str = "\u2014"
                pct_str = "\u2014"

            self.tree.insert('', tk.END, values=(
                month_display,
                f"{dep - wdr:.2f}",
                f"{assets:.2f}",
                f"{bal:.2f}",
                f"{total:.2f}",
                income_str,
                pct_str,
            ))

            prev_total = total

        apply_zebra(self.tree)


# ═══════════════════════════════════════════════════════════
#  Вкладка «Доходы»
# ═══════════════════════════════════════════════════════════

class IncomeTab(tb.Frame):
    """Вкладка доходов (купоны и дивиденды)."""

    def __init__(self, parent, controller=None):
        super().__init__(parent)
        self.controller = controller
        self._hover_bars = []      # список (month_label, coupons, dividends)
        self._hover_annotation = None
        self._bar_rects = []       # список (bar_coupon, bar_dividend)
        self._create_ui()
        self._update_filters()
        self.refresh()

    # ── получение ID счёта ──────────────────────────────────────

    def _get_account_filter(self):
        if self.controller and hasattr(self.controller, 'selected_account_id'):
            aid = self.controller.selected_account_id.get()
            if aid > 0:
                return aid
        return 'all'

    # ── создание интерфейса ──────────────────────────────────────

    def _create_ui(self):
        # Фильтры
        filter_frame = tb.Frame(self)
        filter_frame.pack(fill=tk.X, padx=10, pady=(10, 5))

        tb.Label(filter_frame, text="Период:").pack(side=tk.LEFT, padx=(0, 4))
        self.year_from_combo = tb.Combobox(
            filter_frame, state="readonly", width=8, justify=tk.CENTER,
        )
        self.year_from_combo.pack(side=tk.LEFT, padx=(0, 2))
        tb.Label(filter_frame, text="—").pack(side=tk.LEFT, padx=2)
        self.year_to_combo = tb.Combobox(
            filter_frame, state="readonly", width=8, justify=tk.CENTER,
        )
        self.year_to_combo.pack(side=tk.LEFT, padx=(0, 15))
        self.year_from_combo.bind('<<ComboboxSelected>>', lambda e: self.refresh())
        self.year_to_combo.bind('<<ComboboxSelected>>', lambda e: self.refresh())

        tb.Label(filter_frame, text="Тип:").pack(side=tk.LEFT, padx=(0, 4))
        self.type_combo = tb.Combobox(
            filter_frame, state="readonly", width=14,
        )
        self.type_combo.pack(side=tk.LEFT)
        self.type_combo['values'] = ['Все доходы', 'Купоны', 'Дивиденды']
        self.type_combo.set('Все доходы')
        self.type_combo.bind('<<ComboboxSelected>>', lambda e: self.refresh())

        # График
        chart_frame = tb.Frame(self)
        chart_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=(5, 5))

        self.figure = Figure(figsize=(8, 4))
        self.ax = self.figure.add_subplot(111)
        self.canvas = FigureCanvasTkAgg(self.figure, master=chart_frame)
        self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)

        # Аннотация-подсказка (пересоздаётся в refresh() после ax.clear())
        self._create_tooltip()

        # Привязка движения мыши
        self.canvas.mpl_connect("motion_notify_event", self._on_hover)
        self.canvas.mpl_connect("axes_leave_event", self._on_leave)

        # Таблица
        table_frame = ui_theme.LabelFrame(self, text="Доходы", padx=5, pady=5)
        table_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 10))

        columns = ('month', 'ticker', 'name', 'tx_type', 'amount', 'currency', 'amount_rub', 'account')
        self.tree = tb.Treeview(table_frame, columns=columns, show='headings')

        self.tree.heading('month', text='Месяц')
        self.tree.heading('ticker', text='Тикер')
        self.tree.heading('name', text='Название актива')
        self.tree.heading('tx_type', text='Тип')
        self.tree.heading('amount', text='Сумма')
        self.tree.heading('currency', text='Валюта')
        self.tree.heading('amount_rub', text='Сумма в рублях')
        self.tree.heading('account', text='Счёт')

        self.tree.column('month', width=90, anchor=tk.CENTER)
        self.tree.column('ticker', width=90, anchor=tk.CENTER)
        self.tree.column('name', width=180)
        self.tree.column('tx_type', width=80, anchor=tk.CENTER)
        self.tree.column('amount', width=90, anchor=tk.E)
        self.tree.column('currency', width=60, anchor=tk.CENTER)
        self.tree.column('amount_rub', width=120, anchor=tk.E)
        self.tree.column('account', width=140)

        scrollbar = tb.Scrollbar(
            table_frame, orient=tk.VERTICAL, command=self.tree.yview,
        )
        self.tree.configure(yscroll=scrollbar.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

    # ── фильтры ──────────────────────────────────────────────────

    def _update_filters(self):
        current_year = str(datetime.now().year)
        from_val = self.year_from_combo.get() if self.year_from_combo['values'] else ''
        to_val = self.year_to_combo.get() if self.year_to_combo['values'] else ''

        years = get_transaction_years()
        self.year_from_combo['values'] = years
        self.year_to_combo['values'] = years
        if not from_val or from_val not in years:
            from_val = current_year if current_year in years else years[0] if years else current_year
        if not to_val or to_val not in years:
            to_val = current_year if current_year in years else years[0] if years else current_year
        self.year_from_combo.set(from_val)
        self.year_to_combo.set(to_val)

    # ── обновление данных ────────────────────────────────────────

    def refresh(self):
        year_from = self.year_from_combo.get()
        year_to = self.year_to_combo.get()

        if int(year_from) > int(year_to):
            messagebox.showwarning("Неверный период", "Год «С» не может быть больше года «По»")
            return

        account_id = self._get_account_filter()
        type_filter = self.type_combo.get()

        rows = get_income_transactions(year_from, year_to, account_id, type_filter)
        totals = get_income_monthly_totals(year_from, year_to, account_id, type_filter)

        if not rows:
            self.ax.clear()
            self._create_tooltip()
            self.ax.set_title("Нет данных")
            ui_theme.style_chart(self.figure, self.ax)
            self.canvas.draw()
            try:
                for item in self.tree.get_children():
                    self.tree.delete(item)
            except Exception:
                pass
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
            yr = m[:4]
            mn = int(m.split('-')[1])
            month_names.append(MONTHS_RU[mn - 1])
            year_labels.append(yr)
            coupons.append(monthly[m]['купон'])
            dividends.append(monthly[m]['дивиденд'])

        total_income_rub = sum(m['купон'] + m['дивиденд'] for m in monthly.values())

        # ── График (stacked bar) ──
        self.ax.clear()
        self._create_tooltip()
        self._bar_rects = []
        self._hover_bars = []
        total_str = f"{total_income_rub:,.2f}".replace(",", " ")
        if year_from == year_to:
            chart_title = f"Доходы — {year_from} г. (итого: {total_str} ₽)"
        else:
            chart_title = f"Доходы — {year_from}–{year_to} г. (итого: {total_str} ₽)"
        self.ax.set_title(chart_title, fontsize=12)

        x = list(range(len(month_names)))
        width = 0.6

        if type_filter == 'Все доходы':
            bars_c = self.ax.bar(x, coupons, width, label='Купоны', color=ui_theme.WARNING)
            bars_d = self.ax.bar(x, dividends, width, bottom=coupons, label='Дивиденды', color=ui_theme.ACCENT_STRONG)
            self._bar_rects = list(zip(bars_c, bars_d))
        elif type_filter == 'Купоны':
            bars_c = self.ax.bar(x, coupons, width, label='Купоны', color=ui_theme.WARNING)
            self._bar_rects = [(b, None) for b in bars_c]
        elif type_filter == 'Дивиденды':
            bars_d = self.ax.bar(x, dividends, width, label='Дивиденды', color=ui_theme.ACCENT_STRONG)
            self._bar_rects = [(None, b) for b in bars_d]
        self._hover_bars = list(zip(month_names, coupons, dividends))

        unique_years = []
        for y in year_labels:
            if not unique_years or unique_years[-1] != y:
                unique_years.append(y)

        if len(unique_years) > 1:
            bt = blended_transform_factory(self.ax.transData, self.ax.transAxes)
            for i in range(len(month_names)):
                if year_labels[i] != unique_years[0] and year_labels[i] != year_labels[i - 1]:
                    px = i - 0.5
                    self.ax.axvline(x=px, color=ui_theme.TEXT_2, linewidth=0.8, alpha=0.7)
                    self.ax.text(px, -0.15, str(year_labels[i]),
                                 transform=bt, ha='center', va='top', fontsize=9,
                                 fontweight='bold')

        self.ax.set_xticks(list(x))
        self.ax.set_xticklabels(month_names, rotation=45, ha='right')
        self.ax.set_ylabel('Руб')

        self.ax.legend(loc='upper left')

        self.ax.grid(True, alpha=0.3, axis='y')
        self.ax.yaxis.set_major_formatter(FuncFormatter(_format_rub))
        self.ax.tick_params(axis='y', labelsize=7)
        ui_theme.style_chart(self.figure, self.ax)
        self.figure.tight_layout()
        self.canvas.draw()

        # ── Таблица ──
        try:
            for item in self.tree.get_children():
                self.tree.delete(item)
        except Exception:
            pass

        type_display = {'купон': 'Купон', 'дивиденд': 'Дивиденд'}

        for r in rows:
            amount = r["amount"] or 0
            currency = r["currency_code"] or "RUB"
            rate = _rate_for_currency(currency)
            amount_rub = amount * rate

            mn = int(r["month"].split('-')[1])
            month_display = f"{MONTHS_RU[mn - 1]} {r['month'][:4]}"

            self.tree.insert('', tk.END, values=(
                month_display,
                r["ticker"] or '',
                r["asset_name"] or '',
                type_display.get(r["tx_type"], r["tx_type"]),
                f"{amount:.2f}",
                currency,
                f"{amount_rub:.2f}",
                r["account_name"] or '',
            ))

        apply_zebra(self.tree)

    def _create_tooltip(self):
        """Создать аннотацию-подсказку на self.ax.

        Вызывается после каждого ax.clear() в refresh(), т.к. clear() удаляет
        все artists (включая аннотации) с оси.
        """
        self._tooltip = self.ax.annotate(
            "", xy=(0, 0), xytext=(-15, 14), textcoords="offset points",
            bbox=dict(boxstyle="round,pad=0.4", fc="#FFFCE0", ec="#888", lw=0.8),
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

class DealsTab(tb.Frame):
    """Вкладка финансового результата (покупки и продажи)."""

    def __init__(self, parent, controller=None):
        super().__init__(parent)
        self.controller = controller
        self._create_ui()
        self._update_filters()
        self.refresh()

    # ── получение ID счёта ──────────────────────────────────────

    def _get_account_filter(self):
        if self.controller and hasattr(self.controller, 'selected_account_id'):
            aid = self.controller.selected_account_id.get()
            if aid > 0:
                return aid
        return 'all'

    # ── создание интерфейса ──────────────────────────────────────

    def _create_ui(self):
        # Фильтры
        filter_frame = tb.Frame(self)
        filter_frame.pack(fill=tk.X, padx=10, pady=(10, 5))

        tb.Label(filter_frame, text="Период:").pack(side=tk.LEFT, padx=(0, 4))
        self.year_from_combo = tb.Combobox(
            filter_frame, state="readonly", width=8, justify=tk.CENTER,
        )
        self.year_from_combo.pack(side=tk.LEFT, padx=(0, 2))
        tb.Label(filter_frame, text="—").pack(side=tk.LEFT, padx=2)
        self.year_to_combo = tb.Combobox(
            filter_frame, state="readonly", width=8, justify=tk.CENTER,
        )
        self.year_to_combo.pack(side=tk.LEFT, padx=(0, 15))
        self.year_from_combo.bind('<<ComboboxSelected>>', lambda e: self.refresh())
        self.year_to_combo.bind('<<ComboboxSelected>>', lambda e: self.refresh())

        tb.Label(filter_frame, text="Тип:").pack(side=tk.LEFT, padx=(0, 4))
        self.type_combo = tb.Combobox(
            filter_frame, state="readonly", width=12,
        )
        self.type_combo.pack(side=tk.LEFT, padx=(0, 10))
        self.type_combo['values'] = ['Все', 'Покупки', 'Продажи']
        self.type_combo.set('Все')
        self.type_combo.bind('<<ComboboxSelected>>', lambda e: self.refresh())

        # График
        chart_frame = tb.Frame(self)
        chart_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=(5, 5))

        self.figure = Figure(figsize=(8, 4))
        self.ax = self.figure.add_subplot(111)
        self.canvas = FigureCanvasTkAgg(self.figure, master=chart_frame)
        self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)

        # Таблица
        table_frame = ui_theme.LabelFrame(self, text="Финрез", padx=5, pady=5)
        table_frame.pack(fill=tk.X, padx=10, pady=(0, 5))

        columns = ('date', 'ticker', 'name', 'tx_type', 'qty', 'price',
                   'amount', 'currency', 'amount_rub', 'account', 'profit_loss')
        self.tree = tb.Treeview(table_frame, columns=columns, show='headings')

        self.tree.heading('date', text='Дата', command=lambda: self._sort_column('date', False))
        self.tree.heading('ticker', text='Тикер', command=lambda: self._sort_column('ticker', False))
        self.tree.heading('name', text='Название актива', command=lambda: self._sort_column('name', False))
        self.tree.heading('tx_type', text='Тип', command=lambda: self._sort_column('tx_type', False))
        self.tree.heading('qty', text='Количество', command=lambda: self._sort_column('qty', False))
        self.tree.heading('price', text='Цена', command=lambda: self._sort_column('price', False))
        self.tree.heading('amount', text='Сумма', command=lambda: self._sort_column('amount', False))
        self.tree.heading('currency', text='Валюта', command=lambda: self._sort_column('currency', False))
        self.tree.heading('amount_rub', text='Сумма в рублях', command=lambda: self._sort_column('amount_rub', False))
        self.tree.heading('account', text='Счёт', command=lambda: self._sort_column('account', False))
        self.tree.heading('profit_loss', text='Прибыль/убыток', command=lambda: self._sort_column('profit_loss', False))

        self.tree.column('date', width=100, anchor=tk.CENTER)
        self.tree.column('ticker', width=90, anchor=tk.CENTER)
        self.tree.column('name', width=180)
        self.tree.column('tx_type', width=80, anchor=tk.CENTER)
        self.tree.column('qty', width=80, anchor=tk.E)
        self.tree.column('price', width=90, anchor=tk.E)
        self.tree.column('amount', width=100, anchor=tk.E)
        self.tree.column('currency', width=60, anchor=tk.CENTER)
        self.tree.column('amount_rub', width=120, anchor=tk.E)
        self.tree.column('account', width=140)
        self.tree.column('profit_loss', width=120, anchor=tk.E)

        scrollbar = tb.Scrollbar(
            table_frame, orient=tk.VERTICAL, command=self.tree.yview,
        )
        self.tree.configure(yscroll=scrollbar.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        # Итоговая строка
        self.total_label = tb.Label(
            self, text='Всего покупок: 0 | Всего продаж: 0 | Прибыль/убыток от продаж: 0.00 ₽',
            padding=5,
        )
        self.total_label.pack(fill=tk.X, padx=10, pady=(0, 10))

        # Сообщения
        self._empty_msg = None

    # ── сортировка ───────────────────────────────────────────────

    def _sort_column(self, col, reverse):
        """Сортировка по столбцу при клике на заголовок."""
        items = [(self.tree.set(k, col), k) for k in self.tree.get_children()]
        try:
            items.sort(key=lambda x: float(x[0]) if x[0].replace('.', '', 1).replace(',', '').replace('-', '').isdigit() else x[0], reverse=reverse)
        except ValueError:
            items.sort(reverse=reverse)
        for idx, (_, item) in enumerate(items):
            self.tree.move(item, '', idx)
        self.tree.heading(col, command=lambda: self._sort_column(col, not reverse))

    # ── фильтры ──────────────────────────────────────────────────

    def _update_filters(self):
        current_year = str(datetime.now().year)
        from_val = self.year_from_combo.get() if self.year_from_combo['values'] else ''
        to_val = self.year_to_combo.get() if self.year_to_combo['values'] else ''

        years = get_transaction_years()
        self.year_from_combo['values'] = years
        self.year_to_combo['values'] = years
        if not from_val or from_val not in years:
            from_val = current_year if current_year in years else years[0] if years else current_year
        if not to_val or to_val not in years:
            to_val = current_year if current_year in years else years[0] if years else current_year
        self.year_from_combo.set(from_val)
        self.year_to_combo.set(to_val)

    # ── обновление данных ────────────────────────────────────────

    def refresh(self):
        year_from = self.year_from_combo.get()
        year_to = self.year_to_combo.get()

        if int(year_from) > int(year_to):
            messagebox.showwarning("Неверный период", "Год «С» не может быть больше года «По»")
            return

        account_id = self._get_account_filter()
        type_filter = self.type_combo.get()

        rows = get_deal_transactions(year_from, year_to, account_id, type_filter)

        # ── Агрегация прибыли по месяцам ──
        monthly_profits = {}
        for r in rows:
            if r["tx_type"] == 'продажа' and r["profit"] is not None:
                currency = r["currency_code"] or "RUB"
                rate = _rate_for_currency(currency)
                profit_rub = r["profit"] * rate
                month = r["date"][:7]
                monthly_profits[month] = monthly_profits.get(month, 0.0) + profit_rub

        sorted_months = sorted(monthly_profits.keys())
        month_names = []
        year_labels = []
        profit_values = []

        for m in sorted_months:
            yr = m[:4]
            mn = int(m.split('-')[1])
            month_names.append(MONTHS_RU[mn - 1])
            year_labels.append(yr)
            profit_values.append(monthly_profits[m])

        # ── График ──
        self.ax.clear()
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
            if profit_x:
                self.ax.bar(profit_x, profit_y, color=ui_theme.ACCENT_STRONG, label='Прибыль')
            if loss_x:
                self.ax.bar(loss_x, loss_y, color=ui_theme.DANGER, label='Убыток')
            self.ax.axhline(y=0, color=ui_theme.TEXT_2, linewidth=0.5)

            unique_years = []
            for y in year_labels:
                if not unique_years or unique_years[-1] != y:
                    unique_years.append(y)

            if len(unique_years) > 1:
                bt = blended_transform_factory(self.ax.transData, self.ax.transAxes)
                for i in range(len(month_names)):
                    if year_labels[i] != unique_years[0] and year_labels[i] != year_labels[i - 1]:
                        px = i - 0.5
                        self.ax.axvline(x=px, color=ui_theme.TEXT_2, linewidth=0.8, alpha=0.7)
                        self.ax.text(px, -0.15, str(year_labels[i]),
                                     transform=bt, ha='center', va='top', fontsize=9,
                                     fontweight='bold')

            self.ax.set_xticks(list(x))
            self.ax.set_xticklabels(month_names, rotation=45, ha='right')
            self.ax.set_ylabel('Руб')

            self.ax.legend(loc='upper left')
            self.ax.grid(True, alpha=0.3, axis='y')
            self.ax.yaxis.set_major_formatter(FuncFormatter(_format_rub))
            self.ax.tick_params(axis='y', labelsize=7)
        else:
            self.ax.set_title("Нет данных о продажах")
        ui_theme.style_chart(self.figure, self.ax)
        self.figure.tight_layout()
        self.canvas.draw()

        # ── Очистка таблицы ──
        try:
            for item in self.tree.get_children():
                self.tree.delete(item)
        except Exception:
            pass

        if self._empty_msg:
            self._empty_msg.destroy()
            self._empty_msg = None

        if not rows:
            self._empty_msg = tb.Label(
                self.tree, text="Нет сделок за выбранный период",
                padding=20,
            )
            self._empty_msg.pack()
            self.total_label.configure(text='Всего покупок: 0 | Всего продаж: 0 | Прибыль/убыток от продаж: 0.00 ₽')
            return

        buy_total_rub = 0.0
        sell_total_rub = 0.0
        total_profit = 0.0

        type_display = {'покупка': 'Покупка', 'продажа': 'Продажа'}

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

            pl_text = ""
            if tx == 'продажа' and profit_loss is not None:
                if profit_loss >= 0:
                    pl_text = f"+{profit_loss:.2f}"
                    self.tree.insert('', tk.END, values=(
                        r["date"],
                        r["ticker"],
                        r["asset_name"] or '',
                        type_display.get(tx, tx),
                        f"{qty:.4f}" if qty != int(qty) else str(int(qty)),
                        f"{price:.2f}",
                        f"{amount:.2f}",
                        currency,
                        f"{amount_rub:.2f}",
                        r["account_name"] or '',
                        pl_text,
                    ), tags=('profit_pos',))
                else:
                    pl_text = f"{profit_loss:.2f}"
                    self.tree.insert('', tk.END, values=(
                        r["date"],
                        r["ticker"],
                        r["asset_name"] or '',
                        type_display.get(tx, tx),
                        f"{qty:.4f}" if qty != int(qty) else str(int(qty)),
                        f"{price:.2f}",
                        f"{amount:.2f}",
                        currency,
                        f"{amount_rub:.2f}",
                        r["account_name"] or '',
                        pl_text,
                    ), tags=('profit_neg',))
            else:
                pl_text = "—"
                self.tree.insert('', tk.END, values=(
                    r["date"],
                    r["ticker"],
                    r["asset_name"] or '',
                    type_display.get(tx, tx),
                    f"{qty:.4f}" if qty != int(qty) else str(int(qty)),
                    f"{price:.2f}",
                    f"{amount:.2f}",
                    currency,
                    f"{amount_rub:.2f}",
                    r["account_name"] or '',
                    pl_text,
                ))

        self.total_label.configure(
            text=f'Всего покупок: {buy_total_rub:.2f} ₽ | Всего продаж: {sell_total_rub:.2f} ₽ | Прибыль/убыток от продаж: {total_profit:+.2f} ₽'
        )

        # Стилизация тегов
        try:
            self.tree.tag_configure('profit_pos', foreground='green')
            self.tree.tag_configure('profit_neg', foreground='red')
        except Exception:
            pass

        apply_zebra(self.tree)


# ═══════════════════════════════════════════════════════════
#  Вкладка «Эффективность» (TWR / XIRR)
# ═══════════════════════════════════════════════════════════

class PerformanceTab(tb.Frame):
    """Вкладка эффективности: TWR (линия) и XIRR (цифра)."""

    def __init__(self, parent, controller=None):
        super().__init__(parent)
        self.controller = controller
        self._create_ui()
        self._update_filters()
        self.refresh()

    # ── получение ID счёта ──────────────────────────────────────

    def _get_account_filter(self):
        if self.controller and hasattr(self.controller, 'selected_account_id'):
            aid = self.controller.selected_account_id.get()
            if aid > 0:
                return aid
        return 'all'

    # ── создание интерфейса ──────────────────────────────────────

    def _create_ui(self):
        # Фильтры
        filter_frame = tb.Frame(self)
        filter_frame.pack(fill=tk.X, padx=10, pady=(10, 5))

        tb.Label(filter_frame, text="Период:").pack(side=tk.LEFT, padx=(0, 4))
        self.year_from_combo = tb.Combobox(
            filter_frame, state="readonly", width=8, justify=tk.CENTER,
        )
        self.year_from_combo.pack(side=tk.LEFT, padx=(0, 2))
        tb.Label(filter_frame, text="—").pack(side=tk.LEFT, padx=2)
        self.year_to_combo = tb.Combobox(
            filter_frame, state="readonly", width=8, justify=tk.CENTER,
        )
        self.year_to_combo.pack(side=tk.LEFT, padx=(0, 15))
        self.year_from_combo.bind('<<ComboboxSelected>>', lambda e: self.refresh())
        self.year_to_combo.bind('<<ComboboxSelected>>', lambda e: self.refresh())

        # Переключатель вида графика
        tb.Label(filter_frame, text="Вид:").pack(side=tk.LEFT, padx=(0, 4))
        self.view_combo = tb.Combobox(
            filter_frame, state="readonly", width=12, justify=tk.CENTER,
            values=["Накопительная", "По месяцам"],
        )
        self.view_combo.set("Накопительная")
        self.view_combo.pack(side=tk.LEFT, padx=(0, 15))
        self.view_combo.bind('<<ComboboxSelected>>', lambda e: self._draw_chart())

        # Карточки метрик: XIRR (слева) и TWR (справа)
        metrics_frame = tb.Frame(self)
        metrics_frame.pack(fill=tk.X, padx=10, pady=(5, 5))

        xirr_card = ui_theme.LabelFrame(metrics_frame, text="Внутренняя доходность (XIRR)", padx=12, pady=12)
        xirr_card.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 5))
        self.xirr_value_label = tb.Label(
            xirr_card, text="—", style='Metric.TLabel', anchor=tk.CENTER,
        )
        self.xirr_value_label.pack(fill=tk.X)
        tb.Label(xirr_card, text="годовых", anchor=tk.CENTER,
                 style='MetricMuted.TLabel').pack(fill=tk.X)

        twr_card = ui_theme.LabelFrame(metrics_frame, text="Чистый прирост активов (TWR)", padx=12, pady=12)
        twr_card.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(5, 0))
        self.twr_value_label = tb.Label(
            twr_card, text="—", style='Metric.TLabel', anchor=tk.CENTER,
        )
        self.twr_value_label.pack(fill=tk.X)
        tb.Label(twr_card, text="за период", anchor=tk.CENTER,
                 style='MetricMuted.TLabel').pack(fill=tk.X)

        # График TWR
        chart_frame = tb.Frame(self)
        chart_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=(5, 10))

        self.figure = Figure(figsize=(8, 4))
        self.ax = self.figure.add_subplot(111)
        self.canvas = FigureCanvasTkAgg(self.figure, master=chart_frame)
        self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)

    # ── фильтры ──────────────────────────────────────────────────

    def _update_filters(self):
        current_year = str(datetime.now().year)
        from_val = self.year_from_combo.get() if self.year_from_combo['values'] else ''
        to_val = self.year_to_combo.get() if self.year_to_combo['values'] else ''

        years = get_snapshot_years()
        self.year_from_combo['values'] = years
        self.year_to_combo['values'] = years
        if not from_val or from_val not in years:
            from_val = current_year if current_year in years else years[0] if years else current_year
        if not to_val or to_val not in years:
            to_val = current_year if current_year in years else years[0] if years else current_year
        self.year_from_combo.set(from_val)
        self.year_to_combo.set(to_val)

    # ── обновление данных ────────────────────────────────────────

    def refresh(self):
        year_from = self.year_from_combo.get()
        year_to = self.year_to_combo.get()

        if not year_from or not year_to:
            return
        if int(year_from) > int(year_to):
            messagebox.showwarning("Неверный период", "Год «С» не может быть больше года «По»")
            return

        account_id = self._get_account_filter()
        rows, prev_total = get_analysis_monthly(year_from, year_to, account_id)

        # Параметры для перерисовки при смене вида
        self._year_from = year_from
        self._year_to = year_to
        self._has_data = bool(rows)

        if not rows:
            self.xirr_value_label.configure(text="—", style='Metric.TLabel')
            self.twr_value_label.configure(text="—", style='Metric.TLabel')
            self._draw_chart()
            return

        # ── TWR: ряд и итог ──
        twr_points, twr_total = twr_series(rows, prev_total)

        # ── XIRR: денежные потоки ──
        # prev_total — стоимость портфеля на конец декабря года, предшествующего периоду
        start_ym = f"{int(year_from) - 1}-12"
        cashflows = build_xirr_cashflows(rows, prev_total, start_ym)
        xirr_rate = xirr(cashflows)

        # ── Карточки ──
        if xirr_rate is not None:
            self.xirr_value_label.configure(
                text=f"{xirr_rate * 100:+.2f} %",
                style='MetricSuccess.TLabel' if xirr_rate >= 0 else 'MetricDanger.TLabel',
            )
        else:
            self.xirr_value_label.configure(text="—", style='Metric.TLabel')

        self.twr_value_label.configure(
            text=f"{twr_total * 100:+.2f} %",
            style='MetricSuccess.TLabel' if twr_total >= 0 else 'MetricDanger.TLabel',
        )

        # Сохраняем данные для перерисовки при смене вида
        self._twr_points = twr_points
        self._twr_total = twr_total
        self._draw_chart()

    # ── отрисовка графика по текущему виду ──────────────────────

    def _draw_chart(self):
        self.ax.clear()

        # Нет данных
        if not getattr(self, '_has_data', False):
            self.ax.set_title("Нет данных за выбранный период", fontsize=12)
            self.ax.set_xticks([])
            self.ax.set_yticks([])
            self.figure.tight_layout()
            ui_theme.style_chart(self.figure, self.ax)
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
        view = self.view_combo.get()

        if view == "По месяцам":
            # Помесячный TWR: прибыль — зелёные столбцы вверх,
            # убыток — красные столбцы вниз
            monthly_vals = [p[1] for p in twr_points]
            pos = [v if v >= 0 else 0.0 for v in monthly_vals]
            neg = [v if v < 0 else 0.0 for v in monthly_vals]
            self.ax.bar(x, pos, color=ui_theme.ACCENT_STRONG, width=0.65, edgecolor='none')
            self.ax.bar(x, neg, color=ui_theme.DANGER, width=0.65, edgecolor='none')
            self.ax.axhline(y=0, color=ui_theme.TEXT_2, linewidth=0.6)

            # Подписи значений над/под каждым баром
            for i, v in enumerate(monthly_vals):
                if v >= 0:
                    self.ax.text(i, v, f"{v:+.2f}%", ha='center', va='bottom',
                                 color=ui_theme.ACCENT_STRONG, fontsize=7)
                else:
                    self.ax.text(i, v, f"{v:+.2f}%", ha='center', va='top',
                                 color=ui_theme.DANGER, fontsize=7)

            if year_from == year_to:
                chart_title = f"Помесячная доходность портфеля (TWR, %) — {year_from} г."
            else:
                chart_title = f"Помесячная доходность портфеля (TWR, %) — {year_from}–{year_to} г."
        else:
            # График накопительного TWR
            values = [p[2] for p in twr_points]
            line_color = ui_theme.ACCENT_STRONG if twr_total >= 0 else ui_theme.DANGER
            self.ax.plot(x, values, color=line_color, linewidth=2, marker='o', markersize=4)
            self.ax.fill_between(x, values, 0, color=line_color, alpha=0.12)
            self.ax.axhline(y=0, color=ui_theme.TEXT_2, linewidth=0.5)

            if year_from == year_to:
                chart_title = f"Изменение доходности портфеля (TWR, %) — {year_from} г."
            else:
                chart_title = f"Изменение доходности портфеля (TWR, %) — {year_from}–{year_to} г."

        self.ax.set_title(chart_title, fontsize=12)

        # Разделители годов
        unique_years = []
        for y in year_labels:
            if not unique_years or unique_years[-1] != y:
                unique_years.append(y)
        if len(unique_years) > 1:
            bt = blended_transform_factory(self.ax.transData, self.ax.transAxes)
            for i in range(len(months)):
                if year_labels[i] != unique_years[0] and year_labels[i] != year_labels[i - 1]:
                    px = i - 0.5
                    self.ax.axvline(x=px, color=ui_theme.TEXT_2, linewidth=0.8, alpha=0.7)
                    self.ax.text(px, -0.15, str(year_labels[i]),
                                 transform=bt, ha='center', va='top', fontsize=9,
                                 fontweight='bold')

        self.ax.set_xticks(x)
        self.ax.set_xticklabels(months, rotation=45, ha='right', fontsize=8)
        self.ax.set_ylabel('TWR, %')
        self.ax.grid(True, alpha=0.3)
        self.ax.yaxis.set_major_formatter(FuncFormatter(lambda v, p: f"{v:.0f} %"))
        self.ax.tick_params(axis='y', labelsize=7)
        ui_theme.style_chart(self.figure, self.ax)
        self.figure.tight_layout()
        self.canvas.draw()


# ═══════════════════════════════════════════════════════════
#  AnalysisView — корневая вкладка с Notebook
# ═══════════════════════════════════════════════════════════

class AnalysisView(tb.Frame):
    """Вкладка анализа доходности портфеля."""

    def __init__(self, parent, controller=None):
        super().__init__(parent)
        self.controller = controller
        notebook = tb.Notebook(self)
        notebook.pack(fill=tk.BOTH, expand=True, padx=0, pady=0)

        self.dynamics_tab = DynamicsTab(notebook, controller=self.controller)
        self.income_tab = IncomeTab(notebook, controller=self.controller)
        self.deals_tab = DealsTab(notebook, controller=self.controller)
        self.perf_tab = PerformanceTab(notebook, controller=self.controller)

        notebook.add(self.dynamics_tab, text="Динамика портфеля")
        notebook.add(self.income_tab, text="Доходы")
        notebook.add(self.deals_tab, text="Финрез")
        notebook.add(self.perf_tab, text="Эффективность")

        self.notebook = notebook

        # При переключении вкладок обновляем данные
        self.notebook.bind('<<NotebookTabChanged>>', lambda e: self._on_tab_change())

    def _on_tab_change(self):
        """Обновить данные при переключении вкладки."""
        tab_id = self.notebook.index(self.notebook.select())
        tabs = [self.dynamics_tab, self.income_tab, self.deals_tab, self.perf_tab]
        if tab_id == 0:
            self.dynamics_tab.refresh()
        elif tab_id == 1:
            self.income_tab.refresh()
        elif tab_id == 2:
            self.deals_tab.refresh()
        elif tab_id == 3:
            self.perf_tab.refresh()

    def refresh(self):
        """Обновить все вкладки."""
        self.dynamics_tab.refresh()
        self.income_tab.refresh()
        self.deals_tab.refresh()
        self.perf_tab.refresh()
