"""Раздел «Обзор» (Qt / PySide6) — этап В (В.1–В.7).

Сводка по всему портфелю (все счета; фильтр счёта в сайдбаре не
применяется). Композиция по референс-макету (В.4) с итерацией В.5:
- верхний ряд из 4 карточек-метрик: стоимость портфеля, «Прибыль /
  убыток» — итог года (переоценка открытых позиций + купоны и дивиденды
  + реализованный финрез продаж, В.7), доходность с начала года (TWR +
  XIRR), свежесть данных + кнопка «Обновить»;
- «Счета» (стоимость, доля, P/L) и рядом «Кандидаты на продажу»
  (счётчик сработавших лимитов просадки из настроек + кнопка
  «Открыть Активы»);
- «Прогресс к цели» — строкой под «Счета» (прогресс-бар, сумма из
  суммы, процент, остаток; темп пополнений из срезов snapshots — если
  не вычисляется, только остаток);
- «Структура портфеля» (по типам бумаг) и «Курсы валют» (курсы из
  истории + сравнение с предыдущим месяцем);
- «Крупные позиции (top 10)» — как раньше.

Итерация В.5 (решение пользователя): блоки «Лидеры и отстающие за день»
и «Ближайшие купоны и погашения» удалены — дневная история оценок ещё
не накопилась и срок её появления неизвестен, а даты купонов и
погашений отсутствуют в данных приложения (ни в активах, ни в статике
MOEX). Из таблицы «Счета» удалён столбец «За день», а изменение за день
убрано из раздела полностью (В.6): «Стоимость портфеля» осталась без
подписи снизу. Механизм дневных оценок удалён полностью (В.9): таблица
asset_day_values и функции save_day_values/get_day_values убраны,
версия схемы откатана с 9 на 8 (миграция 7→8 сохранена). Блок «Курсы валют» переведён на историю курсов
(currency_rate_history): курсы USD/EUR/CNY и изменение к предыдущему
месяцу истории; разрез «сколько бумаг в какой валюте» убран.

Источники данных: активы (текущая оценка), транзакции (купоны,
дивиденды и продажи за год — карточка «Прибыль / убыток», В.7),
snapshots (TWR/XIRR с начала года и темп пополнений),
currency_rate_history (история курсов), настройки (цель портфеля,
лимиты просадки). Полная таблица активов на
«Обзор» не переносится. Оценка и P/L — той же формулой, что в «Активах»
(assets_view): облигации — цена (% номинала) × номинал × количество /
100, акции/ETF — цена × лот × количество; конвертация по курсам из
«Настроек → Валюты».

Стилевых механизмов нет: карточки/метрики/таблицы — из ui_kit, цвета —
из палитры темы (конвенция А.4), прогресс-бары — QSS из base.qss.
"""

from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QProgressBar,
                               QScrollArea, QVBoxLayout, QWidget)

import ui_kit
import ui_theme_qt
import snapshot_guard
# Предикат лимитов просадки общий с «Активами» (module-level функция).
from assets_view import _drawdown_alert
from database import (_MONTH_NAMES, get_all_accounts, get_all_assets,
                      get_analysis_monthly, get_deal_transactions,
                      get_drawdown_settings, get_exchange_rates,
                      get_income_monthly_totals, get_portfolio_goal,
                      get_rate_history, get_rate_history_years, get_snapshots)
from performance import build_xirr_cashflows, twr_series, xirr

# Отображаемые имена типов бумаг (как в «Активах»).
_TYPE_DISPLAY = {'акция': 'Акция', 'облигация': 'Облигация', 'etf': 'ETF'}

# Строк в таблице «Крупные позиции».
_TOP_COUNT = 10

# Валюты, для которых приложение ведёт историю курсов — тот же набор,
# что пишут snapshot_guard при обновлении цен и «Настройки → Валюты».
_TRACKED_CURRENCIES = ('USD', 'EUR', 'CNY')


# -- форматтеры (форматы ui_kit + знак для P/L) ---------------------------------

def _fmt_money(value):
    """Сумма, ₽: '1 234,56'; None — '—'."""
    if value is None:
        return '—'
    return ui_kit.format_number(value)


def _fmt_signed(value):
    """Знаковое число (карточка «Прибыль / убыток», P/L таблиц):
    положительные — с плюсом ('+1 234,56'); None — '—'."""
    if value is None:
        return '—'
    text = ui_kit.format_number(value)
    return '+' + text if value > 0 else text


def _fmt_pct(value):
    """Процент с одним знаком после запятой: '12,3'; None — '—'."""
    if value is None:
        return '—'
    return f"{value:.1f}".replace('.', ',')


def _fmt_pct_signed(value):
    """P/L, %: положительные — с плюсом ('+12,3'); None — '—'."""
    if value is None:
        return '—'
    text = _fmt_pct(value)
    return '+' + text if value > 0 else text


def _fmt_time(text):
    """Частное время 'HH:MM' из метки 'YYYY-MM-DD HH:MM:SS' (или '')."""
    return text[11:16] if len(text) >= 16 else ''


# Устаревшесть данных — правило snapshot_guard (STALE_DAYS = 1), общая
# для «Активах» и «Обзоре»: _is_stale(None / '') -> True.


# -- расчёты (формула стоимости «Активов») ---------------------------------------

def _asset_rub(asset, price, rates):
    """Стоимость позиции в рублях по заданной цене.

    Облигации: цена — % от номинала (номинал по умолчанию 1000);
    акции/ETF: цена × размер лота × количество. Валюта бумаги —
    currency_code (LEFT JOIN валют), курсы — из настроек («Валюты»).
    """
    if asset["asset_type"] == "облигация":
        face = asset["face_value"] or 1000
        value = asset["quantity"] * price * face / 100
    else:
        lot = asset["lot_size"] or 1
        value = asset["quantity"] * lot * price
    currency = asset["currency_code"] if "currency_code" in asset.keys() else None
    currency = currency or "RUB"
    if currency == "USD":
        value *= rates.get("USD", 90.0)
    elif currency == "EUR":
        value *= rates.get("EUR", 100.0)
    elif currency == "CNY":
        value *= rates.get("CNY", 12.0)
    return value


def _account_display(account):
    """'Имя · номер' либо просто имя (как в комбобоксе счетов)."""
    number = account["account_number"] if "account_number" in account.keys() else ""
    return f"{account['name']} · {number}" if number else account["name"]


def _fit_table(table, nrows):
    """Зафиксировать высоту таблицы по числу строк.

    Внутри прокручиваемой области «Обзора» таблица не должна ни тянуться
    на всю высоту, ни показывать свой скролл — высота = заголовок +
    строки + небольшой запас.
    """
    rows = max(nrows, 1)
    row_h = table.rowHeight(0) or 30
    head_h = table.horizontalHeader().sizeHint().height() or 28
    height = head_h + rows * row_h + 4
    table.setMinimumHeight(height)
    table.setMaximumHeight(height)


class OverviewView(QWidget):
    """Раздел «Обзор»: сводка по портфелю (В.1, В.4) + прогресс к цели (В.2).

    View пересоздаётся при каждом переключении раздела (контракт каркаса),
    поэтому refresh() вызывается из конструктора — данные всегда свежие.
    Счёт в сайдбаре на раздел не влияет: обзор всегда по всем счетам.
    """

    def __init__(self, parent=None, controller=None):
        super().__init__(parent)
        self.controller = controller
        self._build_ui()
        self.refresh()

    # -- сборка ------------------------------------------------------------------

    def _build_ui(self):
        # Композиция высокая — раздел целиком в прокручиваемой области.
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        # Горизонтальный скролл — только запасной вариант: если ряд из 4
        # карточек не влезает по ширине (узкое окно), прокрутка появится
        # вместо обрезки карточек (AlwaysOff резал бы кнопку «Обновить»).
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        outer.addWidget(self.scroll)
        inner = QWidget()
        self.scroll.setWidget(inner)
        layout = QVBoxLayout(inner)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        # -- ряд 1: четыре карточки-метрики --------------------------------------
        row1 = QHBoxLayout()
        row1.setSpacing(10)
        self.value_card, self.value_metric, self.value_sub = \
            self._metric_card('Стоимость портфеля', with_sub=False)
        self.pl_card, self.pl_metric, self.pl_sub = \
            self._metric_card('Прибыль / убыток')
        self.ytd_card, self.ytd_metric, self.ytd_sub = \
            self._metric_card('Доходность с начала года')
        self.upd_card, self.upd_metric, self.upd_sub = \
            self._metric_card('Данные обновлены')
        upd_row = QHBoxLayout()
        upd_row.addStretch(1)
        upd_row.addWidget(ui_kit.make_button('Обновить', 'primary',
                                             self._refresh_prices))
        self.upd_card.layout().addLayout(upd_row)
        for card in (self.value_card, self.pl_card, self.ytd_card,
                     self.upd_card):
            row1.addWidget(card, 1)
        layout.addLayout(row1)

        # -- ряд 2: Счета | Кандидаты на продажу -------------------------------
        self.acc_model = ui_kit.TableModel(self._account_columns(),
                                           cell_colors=self._sign_cell_colors)
        self.acc_table = ui_kit.make_table(self.acc_model)
        self.acc_table.horizontalHeader().resizeSection(0, 170)
        acc_card = self._make_card(
            'Счета', self.acc_table,
            'P/L — по текущим активам; охват — все счета.')
        self.cand_card, self.cand_metric, self.cand_sub = \
            self._metric_card('Кандидаты на продажу')
        cand_row = QHBoxLayout()
        cand_row.addStretch(1)
        cand_row.addWidget(ui_kit.make_button('Открыть Активы', 'secondary',
                                              self._open_assets))
        self.cand_card.layout().addLayout(cand_row)
        row2 = QHBoxLayout()
        row2.setSpacing(10)
        row2.addWidget(acc_card, 3)
        row2.addWidget(self.cand_card, 2)
        layout.addLayout(row2)

        # -- ряд 3: Прогресс к цели — строкой под «Счета» -------------------------
        goal_card = ui_kit.Card()
        goal_lay = QHBoxLayout(goal_card)
        goal_lay.setContentsMargins(10, 8, 10, 8)
        goal_lay.setSpacing(10)
        goal_title = QLabel('Прогресс к цели')
        goal_title.setObjectName('cardTitle')
        goal_lay.addWidget(goal_title)
        self.goal_bar = QProgressBar()
        self.goal_bar.setRange(0, 100)
        self.goal_bar.setValue(0)
        self.goal_bar.setTextVisible(False)
        goal_lay.addWidget(self.goal_bar, 2)
        self.goal_caption = ui_kit.MutedLabel('Цель не задана')
        self.goal_caption.setWordWrap(True)
        goal_lay.addWidget(self.goal_caption, 3)
        layout.addWidget(goal_card)

        # -- ряд 4: Структура портфеля | Курсы валют ------------------------------
        self.struct_box = QVBoxLayout()
        self.struct_box.setSpacing(6)
        struct_card = self._boxed_card('Структура портфеля', self.struct_box)
        self.rate_box = QVBoxLayout()
        self.rate_box.setSpacing(6)
        rate_card = self._boxed_card(
            'Курсы валют', self.rate_box,
            'Курсы — из истории («Настройки → Валюты»); сравнение с '
            'предыдущим месяцем истории.')
        row5 = QHBoxLayout()
        row5.setSpacing(10)
        row5.addWidget(struct_card, 1)
        row5.addWidget(rate_card, 1)
        layout.addLayout(row5)

        # -- ряд 5: Крупные позиции top-10 -----------------------------------------
        self.top_model = ui_kit.TableModel(self._top_columns())
        self.top_table = ui_kit.make_table(self.top_model)
        self.top_table.horizontalHeader().resizeSection(0, 200)
        self.top_table.horizontalHeader().resizeSection(1, 160)
        layout.addWidget(self._make_card(
            f'Крупные позиции (top {_TOP_COUNT})', self.top_table))

    @staticmethod
    def _metric_card(title, with_sub=True):
        """Карточка метрики: подпись + крупное число + подпись снизу.

        with_sub=False — карточка без нижней подписи (В.6: у «Стоимости
        портфеля» подписи нет вовсе).
        """
        card = ui_kit.Card()
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(4)
        title_label = ui_kit.MutedLabel(title)
        title_label.setWordWrap(True)  # узкое окно: заголовок переносится
        lay.addWidget(title_label)
        metric = ui_kit.MetricLabel('—')
        lay.addWidget(metric)
        sub = None
        if with_sub:
            sub = ui_kit.MutedLabel('')
            sub.setWordWrap(True)
            lay.addWidget(sub)
        # В.6: карточки ряда прижимает к верху — заголовки и суммы всех
        # карточек стоят на одной линии (иначе распределение пустого
        # места сдвигало бы содержимое вниз по-разному в каждой карточке).
        lay.addStretch(1)
        return card, metric, sub

    @staticmethod
    def _boxed_card(title, box, hint=None):
        """Карточка с заголовком, необязательной подписью и готовым блоком."""
        card = ui_kit.Card()
        lay = QVBoxLayout(card)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(6)
        label = QLabel(title)
        label.setObjectName('cardTitle')
        lay.addWidget(label)
        if hint:
            hint_label = ui_kit.MutedLabel(hint)
            hint_label.setWordWrap(True)
            lay.addWidget(hint_label)
        lay.addLayout(box)
        lay.addStretch(1)
        return card

    @staticmethod
    def _make_card(title, table, hint=None):
        """Карточка раздела: заголовок + необязательная подпись + таблица."""
        card = ui_kit.Card()
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(10, 10, 10, 10)
        card_lay.setSpacing(6)

        title_label = QLabel(title)
        title_label.setObjectName('cardTitle')
        card_lay.addWidget(title_label)
        if hint:
            hint_label = ui_kit.MutedLabel(hint)
            hint_label.setWordWrap(True)
            card_lay.addWidget(hint_label)

        card_lay.addWidget(table, 1)
        return card

    def _struct_row(self, type_name, total, share):
        """Строка «Структуры портфеля»: тип + полоса доли + сумма."""
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        name = QLabel(type_name)
        name.setMinimumWidth(90)
        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setValue(int(share) if share is not None else 0)
        bar.setTextVisible(False)
        bar.setFixedHeight(10)
        value = ui_kit.MutedLabel(
            f'{ui_kit.format_money(total)} · {_fmt_pct(share)} %')
        lay.addWidget(name)
        lay.addWidget(bar, 1)
        lay.addWidget(value)
        return row

    def _rate_row(self, currency, rate, note, note_color):
        """Строка «Курсов валют»: код и курс + сравнение с прошлым месяцем.

        note — текст изменения («▼ -0,6 % · ноябрь: было 82,37 ₽») или
        пояснение об отсутствии истории; note_color — цвет текста (или
        None — приглушённый).
        """
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        name = QLabel(f'{currency} · {ui_kit.format_number(rate)} ₽')
        name.setMinimumWidth(110)
        note_label = ui_kit.MutedLabel(note)
        if note_color:
            note_label.setStyleSheet(f'color: {note_color};')
        lay.addWidget(name)
        lay.addStretch(1)
        lay.addWidget(note_label)
        return w

    @staticmethod
    def _result_caption(reval, income, sales):
        """Подпись «Прибыли / убытка»: каждый компонент — с новой строки.

        Формат (В.8): «переоценка -117 487,17 ₽» / «купоны и дивиденды
        +196 274,35 ₽» / «продажи -48 012,00 ₽» — по строке на компонент
        (разделитель <br>). Цвет компонента — по знаку (плюс — зелёный,
        минус — красный, ноль и «—» — приглушённые); это HTML-спаны
        внутри MutedLabel, при смене темы обновятся при перестроении
        раздела.
        """
        parts = []
        for label, value in (('переоценка', reval),
                             ('купоны и дивиденды', income),
                             ('продажи', sales)):
            if value is None:
                body, color = '—', None
            else:
                body = f'{_fmt_signed(value)} ₽'
                color = (ui_theme_qt.ACCENT_STRONG if value > 0
                         else ui_theme_qt.DANGER if value < 0 else None)
            if color:
                parts.append(f'{label} <span style="color: {color};">'
                             f'{body}</span>')
            else:
                parts.append(f'{label} {body}')
        return '<br>'.join(parts)

    # -- описания колонок таблиц ----------------------------------------------------

    def _account_columns(self):
        return [
            {'header': 'Счёт', 'key': 'account'},
            {'header': 'Стоимость, ₽', 'key': 'total', 'align': 'right',
             'fmt': _fmt_money},
            {'header': 'Доля, %', 'key': 'share', 'align': 'right',
             'fmt': _fmt_pct},
            {'header': 'P/L, ₽', 'key': 'pl', 'align': 'right',
             'fmt': _fmt_signed},
            {'header': 'P/L, %', 'key': 'pl_pct', 'align': 'right',
             'fmt': _fmt_pct_signed},
        ]

    def _top_columns(self):
        return [
            {'header': 'Бумага', 'key': 'name'},
            {'header': 'Счёт', 'key': 'account'},
            {'header': 'Тип', 'key': 'type', 'align': 'center'},
            {'header': 'Стоимость, ₽', 'key': 'total', 'align': 'right',
             'fmt': _fmt_money},
            {'header': 'Доля, %', 'key': 'share', 'align': 'right',
             'fmt': _fmt_pct},
        ]

    def _sign_cell_colors(self, row, _index, col):
        """Цвета ячеек P/L по знаку (конвенция А.4).

        Положительное — зелёный оттенок, отрицательное — красный, ноль
        или «—» — без цвета. Красятся только ячейки, не строка.
        """
        if col.get('key') not in ('pl', 'pl_pct'):
            return None
        value = row.get(col['key'])
        if value is None or value == 0:
            return None
        if value > 0:
            return (ui_theme_qt.ACCENT_SOFT, ui_theme_qt.ACCENT_STRONG)
        return (ui_theme_qt.DANGER_SOFT, ui_theme_qt.DANGER)

    @staticmethod
    def _set_metric(label, text, variant):
        """Текст метрики + вариант цвета (success/danger/None — обычная).

        Вариант — динамическое свойство QSS (селекторы [metric=...]), но
        у MetricLabel по умолчанию objectName 'metric', а ID-селектор в
        Qt сильнее селектора по свойству (проверено пробой): на время
        варианта objectName снимаем, в нейтральном состоянии —
        возвращаем. Смена требует unpolish/polish.
        """
        label.setText(text)
        if variant:
            label.setObjectName('')
            label.setProperty('metric', variant)
        else:
            label.setProperty('metric', None)
            label.setObjectName('metric')
        style = label.style()
        style.unpolish(label)
        style.polish(label)

    @staticmethod
    def _clear_layout(layout):
        """Очистить вертикальный блок строк (перед пересборкой в refresh)."""
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
            elif item.layout() is not None:
                OverviewView._clear_layout(item.layout())

    # -- действия -------------------------------------------------------------------

    def _open_assets(self):
        """«Открыть Активы» — перейти к разделу «Активы» (там видны лимиты)."""
        if self.controller is not None:
            self.controller.show_section(2)

    def _refresh_prices(self):
        """Кнопка «Обновить»: цены с прогресс-баром, затем пересборка."""
        status = {}
        _success, _not_found, completed = \
            snapshot_guard._refresh_prices_with_progress(
                self, lambda text: status.update(text=text))
        if completed:
            self.refresh()
        else:
            self.upd_sub.setText(status.get('text', 'цены не обновлены'))

    # -- данные -----------------------------------------------------------------------

    def refresh(self):
        """Пересчитать сводку по БД (все счета) и обновить карточки/таблицы."""
        rates = get_exchange_rates()
        assets = get_all_assets(None)
        accounts = {int(a['id']): a for a in get_all_accounts()}

        # По каждому активу: стоимость (текущая цена или средняя — как в
        # «Активах»), закупочная стоимость и P/L (нужны обе цены).
        items = []
        for asset in assets:
            current = asset['current_price'] or 0
            average = asset['avg_price'] or 0
            price_for_total = current or average
            cost = _asset_rub(asset, average, rates) if average > 0 else None
            pl = None
            if current > 0 and average > 0:
                pl = (_asset_rub(asset, current, rates)
                      - _asset_rub(asset, average, rates))
            currency = (asset['currency_code']
                        if 'currency_code' in asset.keys() else None)
            items.append({
                'asset_id': asset['id'],
                'name': asset['name'] or asset['ticker'] or '—',
                'type': _TYPE_DISPLAY.get(asset['asset_type'],
                                          asset['asset_type']),
                'account_id': asset['broker_id'],
                'currency': currency or 'RUB',
                'total': _asset_rub(asset, price_for_total, rates),
                'cost': cost,
                'pl': pl,
                'avg': average,
                'curr': current,
                'raw': asset,
            })

        total_all = sum(item['total'] for item in items)

        def share(part):
            """Доля суммы в портфеле, % (None — пустой портфель)."""
            return part / total_all * 100.0 if total_all > 0 else None

        # -- метрики ряда 1 -------------------------------------------------------
        self.value_metric.setText(ui_kit.format_money(total_all))

        # Год — строкой в одном месте: SQL сравнивает strftime('%Y', date)
        # (TEXT) с параметрами (контракт analysis_view), и период купонов,
        # дивидендов и финреза продаж на карточке — тоже текущий год.
        year = str(datetime.now().year)

        # -- Прибыль / убыток: три составляющие (В.7) -------------------------------
        # Переоценка открытых позиций — как раньше (текущая цена против
        # средней); купоны/дивиденды и финрез продаж — из транзакций за год
        # (те же геттеры, что у «Анализа»), в рублях по курсам из настроек.
        pl_items = [item for item in items if item['pl'] is not None]
        reval = sum(item['pl'] for item in pl_items) if pl_items else None
        income = sum((r['total_amount'] or 0)
                     * rates.get(r['currency_code'] or 'RUB', 1.0)
                     for r in get_income_monthly_totals(year, year, 'all',
                                                        'Все доходы'))
        sales = sum((r['profit'] or 0)
                    * rates.get(r['currency_code'] or 'RUB', 1.0)
                    for r in get_deal_transactions(year, year, 'all', 'Все')
                    if r['tx_type'] == 'продажа'
                    and r['profit'] is not None)
        total_result = (reval or 0.0) + income + sales
        variant = ('success' if total_result > 0
                   else 'danger' if total_result < 0 else None)
        self._set_metric(self.pl_metric, _fmt_signed(total_result), variant)
        self.pl_sub.setText(self._result_caption(reval, income, sales))

        monthly, prev_total = get_analysis_monthly(year, year, 'all')
        if monthly:
            _points, twr_total = twr_series(monthly, prev_total)
            cashflows = build_xirr_cashflows(monthly, prev_total,
                                             f'{int(year) - 1}-12')
            xirr_rate = xirr(cashflows)
            variant = ('success' if twr_total > 0
                       else 'danger' if twr_total < 0 else None)
            self._set_metric(self.ytd_metric,
                             _fmt_pct_signed(twr_total * 100.0), variant)
            xirr_text = (f'{xirr_rate * 100:+.2f} % годовых'
                         if xirr_rate is not None else '—')
            self.ytd_sub.setText(f'TWR с начала года · XIRR: {xirr_text}')
        else:
            self._set_metric(self.ytd_metric, '—', None)
            self.ytd_sub.setText('Нет срезов за этот год')

        updated = snapshot_guard.get_assets_update_date()
        if updated:
            self.upd_metric.setText(updated[:10])
            state = ('данные устарели' if snapshot_guard._is_stale(updated)
                     else 'данные актуальны')
            self.upd_sub.setText(f'{_fmt_time(updated)} · {state}')
        else:
            self.upd_metric.setText('—')
            self.upd_sub.setText('цены ещё не обновлялись')

        # -- Счета ------------------------------------------------------------------
        by_account = {}
        for item in items:
            by_account.setdefault(item['account_id'], []).append(item)
        acc_rows = []
        for account_id, account_items in by_account.items():
            account = accounts.get(account_id)
            if account is not None:
                name = _account_display(account)
            elif account_id:
                name = f'Счёт #{account_id}'
            else:
                name = 'Без счёта'
            total = sum(x['total'] for x in account_items)
            known = [x for x in account_items if x['pl'] is not None]
            pl = sum(x['pl'] for x in known) if known else None
            cost_known = sum(x['cost'] for x in known)
            pl_pct = (pl / cost_known * 100.0
                      if (pl is not None and cost_known > 0) else None)
            acc_rows.append({'account': name, 'total': total,
                             'share': share(total), 'pl': pl,
                             'pl_pct': pl_pct})
        acc_rows.sort(key=lambda r: r['total'], reverse=True)
        self.acc_model.set_rows(acc_rows)
        _fit_table(self.acc_table, len(acc_rows))

        # -- Прогресс к цели (В.2) + темп пополнений ----------------------------------
        goal = get_portfolio_goal()
        if goal:
            pct = total_all / goal * 100.0
            self.goal_bar.setValue(int(min(100, max(0, pct))))
            caption = (f'Собрано {ui_kit.format_money(total_all)} из '
                       f'{ui_kit.format_money(goal)} ({_fmt_pct(pct)} %) · '
                       f'осталось {ui_kit.format_money(goal - total_all)}')
            pace = self._deposit_pace()
            if pace:
                caption += f' · темп ~{ui_kit.format_money(pace)}/мес'
            self.goal_caption.setText(caption)
        else:
            self.goal_bar.setValue(0)
            self.goal_caption.setText(
                'Цель не задана — укажите в «Настройках → Основные»')

        # -- Кандидаты на продажу ------------------------------------------------------
        dd = get_drawdown_settings()
        candidates = [it for it in items
                      if it['avg'] > 0 and it['curr'] > 0
                      and _drawdown_alert(it['raw'], it['avg'], it['curr'],
                                          it['currency'], rates, dd)]
        count = len(candidates)
        self._set_metric(self.cand_metric, str(count),
                         'danger' if count else None)
        self.cand_sub.setText(
            'бумаг с сработавшими лимитами просадки' if count
            else 'лимиты просадки не сработали')

        # -- Структура портфеля -----------------------------------------------------------
        self._clear_layout(self.struct_box)
        by_type = {}
        for item in items:
            row = by_type.setdefault(item['type'], {'type': item['type'],
                                                    'total': 0.0})
            row['total'] += item['total']
        type_rows = sorted(by_type.values(),
                           key=lambda r: r['total'], reverse=True)
        for row in type_rows:
            self.struct_box.addWidget(
                self._struct_row(row['type'], row['total'],
                                 share(row['total'])))

        # -- Курсы валют: история курсов + сравнение с предыдущим месяцем ---------------
        # (В.5: вместо разреза по бумагам — курсы из currency_rate_history;
        # точку текущего месяца пишет snapshot_guard при обновлении цен.)
        self._clear_layout(self.rate_box)
        years = get_rate_history_years()
        year_from, year_to = min(years), max(years)
        for cur in _TRACKED_CURRENCIES:
            points = get_rate_history(cur, year_from, year_to)
            rate = points[-1][1] if points else rates.get(cur, 1.0)
            if len(points) >= 2 and points[-2][1]:
                cur_rate, prev_rate = points[-1][1], points[-2][1]
                pct = (cur_rate - prev_rate) / prev_rate * 100.0
                month = _MONTH_NAMES[int(points[-2][0][5:7]) - 1].lower()
                arrow = '▲ +' if pct > 0 else ('▼ ' if pct < 0 else '· ')
                note = (f'{arrow}{_fmt_pct_signed(pct)} % · {month}: '
                        f'было {ui_kit.format_number(prev_rate)} ₽')
                color = (ui_theme_qt.ACCENT_STRONG if pct > 0
                         else ui_theme_qt.DANGER if pct < 0 else None)
            elif len(points) == 1:
                note, color = 'история за один месяц', None
            else:
                note, color = 'истории курсов нет', None
            self.rate_box.addWidget(self._rate_row(cur, rate, note, color))

        # -- Крупные позиции top-10 ------------------------------------------------------------
        top_rows = []
        for item in sorted(items, key=lambda x: x['total'], reverse=True)[
                :_TOP_COUNT]:
            account = accounts.get(item['account_id'])
            if account is not None:
                acc_name = _account_display(account)
            elif item['account_id']:
                acc_name = f"Счёт #{item['account_id']}"
            else:
                acc_name = 'Без счёта'
            top_rows.append({'name': item['name'], 'account': acc_name,
                             'type': item['type'], 'total': item['total'],
                             'share': share(item['total'])})
        self.top_model.set_rows(top_rows)
        _fit_table(self.top_table, len(top_rows))

    # -- темп пополнений -------------------------------------------------------------

    @staticmethod
    def _deposit_pace(months_back=6):
        """Средний темп пополнений, ₽/мес (только завершённые месяцы).

        Текущий (неполный) месяц исключён; месяцы без среза не считаются.
        0.0 — темп не вычисляется (пополнений не было), «Прогресс к цели»
        тогда показывает только остаток.
        """
        current_ym = datetime.now().strftime('%Y-%m')
        by_month = {}
        for snap in get_snapshots(None):
            ym = snap['date'][:7]
            if ym >= current_ym:
                continue
            by_month[ym] = by_month.get(ym, 0.0) + (snap['deposits'] or 0.0)
        recent = sorted(by_month)[-months_back:]
        if not recent:
            return 0.0
        total = sum(by_month[m] for m in recent)
        return total / len(recent) if total > 0 else 0.0
