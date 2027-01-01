"""Раздел «Настройки» (Qt / PySide6).

Перенос settings_view.py (tkinter): QTabWidget с вкладками «Основные»,
«Валюты», «Хранилище», «Тикеры», «Эталонные ОФЗ». Бизнес-логика не менялась: те же функции
database.py (настройки просадки, курсы и история currency_rate_history,
реестр тикеров, CSV-импорт/экспорт, архивация), те же проверки и те же
тексты сообщений.

Отличия от tkinter-версии:
- messagebox -> QMessageBox, файловые диалоги -> QFileDialog (нативные
  диалоги Windows);
- переключатель темы (light/dark) добавлен в «Основные»: имя темы хранится
  в app_config.json («theme», по умолчанию light), применяется без
  перезапуска — ui_theme_qt.apply_theme перекрашивает виджеты, а график
  валют перерисовывается вручную (matplotlib не реагирует на QSS);
- Canvas+MouseWheel («Хранилище») -> QScrollArea; поиск с debounce
  after(300) и цепочка MOEX-синхронизации after(350/500) -> QTimer;
- ttkbootstrap.Notebook -> QTabWidget; CardLabelFrame -> ui_kit.Card +
  QLabel#cardTitle; Treeview -> ui_kit.TableModel + make_table;
- matplotlib.use('QtAgg') + FigureCanvasQTAgg вместо TkAgg;
- calendar_utils (tkcalendar) -> ui_kit.make_date_edit (QDateEdit с
  русской локалью);
- _bind_entry_context_menu удалён: у QLineEdit нативное контекстное меню;
- мёртвый словарь self.currencies (не использовался) не перенесён;
  методы обновления/сохранения курса по одной валюте (_refresh_usd_rate
  и др.) перенесены как в tk-версии — в UI не подключены.
"""

import matplotlib
# QtAgg задаём ДО импорта backend_qtagg (и до любых других matplotlib-бэков)
matplotlib.use('QtAgg')

from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PySide6.QtCore import Qt, QTimer, QThread, Signal
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog,
                               QDialogButtonBox, QFileDialog, QFrame,
                               QGridLayout, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QMessageBox, QScrollArea, QSpinBox,
                               QTabWidget, QVBoxLayout, QWidget)

import app_config
import ui_kit
import ui_theme_qt
from api_client import fetch_cbr_exchange_rates, fetch_ticker_static
from database import (
    get_connection, get_all_accounts,
    get_snapshot_years, get_transaction_years,
    import_asset_slices, import_incomes,
    get_all_ticker_names, import_ticker_names, add_ticker_name,
    update_ticker_name, delete_ticker_name, rename_ticker,
    get_ticker_name, get_ticker_info,
    set_ticker_disabled, get_disabled_tickers,
    update_ticker_from_moex, convert_placeholder_tickers,
    get_db_path, backup_database,
    get_drawdown_settings, set_drawdown_settings,
    get_portfolio_goal, set_portfolio_goal,
    upsert_rate_history, get_rate_history, get_rate_history_years,
    get_ofz_basket,
    _write_lock,
)
from datetime import datetime

RATE_HISTORY_CURRENCIES = ('USD', 'EUR', 'CNY')

MONTHS_RU = [
    'Янв', 'Фев', 'Мар', 'Апр', 'Май', 'Июн',
    'Июл', 'Авг', 'Сен', 'Окт', 'Ноя', 'Дек',
]

_RU_KEYWORDS = (
    'актив', 'тип', 'валюта', 'купон', 'дивиденд',
    'баланс', 'акция', 'облигация', 'фонд', 'индекс', 'доход',
)


def _detect_encoding(filepath):
    """Определить кодировку файла: UTF-8 → UTF-16 → cp1251/cp866 по ключевым словам."""
    with open(filepath, 'rb') as f:
        raw = f.read()

    # 1) UTF-8 (строго)
    try:
        raw.decode('utf-8-sig')
        return 'utf-8-sig'
    except (UnicodeDecodeError, LookupError):
        pass

    # 2) UTF-16
    try:
        raw.decode('utf-16')
        return 'utf-16'
    except (UnicodeDecodeError, LookupError):
        pass

    # 3) cp1251 vs cp866 — по наличию русских ключевых слов
    best_enc, best_score = 'cp1251', 0
    for enc in ('cp1251', 'cp866'):
        text = raw.decode(enc, errors='ignore').lower()
        score = sum(text.count(kw) for kw in _RU_KEYWORDS)
        if score > best_score:
            best_score = score
            best_enc = enc
    return best_enc


def _parse_number(value):
    """Распарсить число в российском формате: '2 021,88' → 2021.88."""
    if not value or not value.strip():
        return None
    cleaned = value.replace('\xa0', '').replace(' ', '').replace('\u2009', '')
    cleaned = cleaned.replace(',', '.')
    try:
        return float(cleaned)
    except ValueError:
        return None


def _is_header_row(parts):
    """Проверить, является ли строка заголовком CSV."""
    if len(parts) < 4:
        return False
    return (parts[0].strip().lower() == 'актив' and
            parts[2].strip().lower() == 'тип' and
            parts[3].strip().lower() == 'валюта')


class _CbrRatesWorker(QThread):
    """Фоновая загрузка курсов ЦБ РФ одним запросом (этап 4).

    В потоке — только HTTP-запрос; запись в БД и весь UI остаются в
    главном потоке (слот _apply_rates по сигналу rates). Раньше запрос
    выполнялся синхронно и блокировал интерфейс на время сети.
    """

    rates = Signal(object)   # dict {код: курс} или None при ошибке сети

    def run(self):
        try:
            self.rates.emit(fetch_cbr_exchange_rates())
        except Exception:
            self.rates.emit(None)


class _MoexSyncWorker(QThread):
    """Фоновая синхронизация тикеров с Мосбиржей (этап 4).

    Запросы идут по одному с паузой 350 мс (этикет Мосбиржи). Раньше
    цепочка QTimer.singleShot выполняла запросы в UI-потоке — каждый
    HTTP-запрос блокировал интерфейс. Теперь запросы и короткие записи
    в БД (busy_timeout сериализует) — в потоке; статусы и итог
    доставляются сигналами в главный поток. Прерывание —
    requestInterruption() (проверяется перед каждым тикером).
    """

    status = Signal(str)     # «TICKER (i/N)...»
    done = Signal(object)    # (ok, fail, auto_disabled, failed_list)

    def __init__(self, tickers, parent=None):
        super().__init__(parent)
        self._tickers = tickers

    def run(self):
        ok = fail = auto_disabled = 0
        failed_list = []
        total = len(self._tickers)
        for idx, ticker in enumerate(self._tickers, 1):
            if self.isInterruptionRequested():
                return
            self.status.emit(f"{ticker} ({idx}/{total})...")
            try:
                data = fetch_ticker_static(ticker)
                if data:
                    update_ticker_from_moex(
                        ticker,
                        shortname=data.get("shortname", ''),
                        currency=data.get("currency", ''),
                        lot_size=data.get("lot_size", 1),
                        asset_type=data.get("asset_type"),
                    )
                    ok += 1
                else:
                    fail += 1
                    # Бумага снята с торгов — исключаем из дальнейших обновлений
                    set_ticker_disabled(ticker, True)
                    auto_disabled += 1
                    failed_list.append(
                        (ticker, "нет данных / снят с торгов — выключен"))
            except Exception as e:
                fail += 1
                failed_list.append((ticker, str(e)))
                print(f"[sync] Ошибка при {ticker}: {e}")
            if idx < total:
                # Пауза между запросами к Мосбирже
                self.msleep(350)
        self.done.emit((ok, fail, auto_disabled, failed_list))


# ═══════════════════════════════════════════════════════════
#  SettingsView — корневой вид с QTabWidget
# ═══════════════════════════════════════════════════════════

class SettingsView(QWidget):
    """Окно настроек с вкладками: Основные, Валюты, Хранилище, Тикеры, Эталонные ОФЗ."""

    def __init__(self, parent=None, controller=None):
        super().__init__(parent)
        self.controller = controller

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.tabs = QTabWidget()
        self.general_tab = GeneralSettingsTab(self.tabs, self)
        self.tabs.addTab(self.general_tab, "Основные")
        self.currencies_tab = CurrenciesSettingsTab(self.tabs, self)
        self.tabs.addTab(self.currencies_tab, "Валюты")
        self.storage_tab = StorageSettingsTab(self.tabs, self)
        self.tabs.addTab(self.storage_tab, "Хранилище")
        self.tickers_tab = TickerRegistryTab(self.tabs)
        self.tabs.addTab(self.tickers_tab, "Тикеры")
        self.ofz_tab = OfzBenchmarkTab(self.tabs)
        self.tabs.addTab(self.ofz_tab, "Эталонные ОФЗ")

        layout.addWidget(self.tabs)

    def refresh(self):
        """Обновить активную вкладку (контракт view)."""
        tab = self.tabs.widget(self.tabs.currentIndex())
        if tab is not None and hasattr(tab, 'refresh'):
            tab.refresh()


# ═══════════════════════════════════════════════════════════
#  Вкладка «Основные»
# ═══════════════════════════════════════════════════════════

class GeneralSettingsTab(QWidget):
    """Вкладка «Основные»: лимит просадки + тема оформления + импорт QUIK."""

    def __init__(self, parent=None, settings_view=None):
        super().__init__(parent)
        self.settings_view = settings_view
        self.dd_stock_pct_edit = QLineEdit("20")
        self.dd_stock_money_edit = QLineEdit("0")
        self.dd_bond_pct_edit = QLineEdit("0")
        self.dd_bond_money_edit = QLineEdit("0")
        self.dd_bond_critical_edit = QLineEdit("80")
        self.goal_edit = QLineEdit()
        self.quik_broker_combo = QComboBox()
        self._broker_map = {}
        self._create_ui()
        self._load_drawdown_settings()
        self._load_goal()
        self._populate_brokers()
        self._init_theme_combo()

    # -- сборка ---------------------------------------------------------------

    def _create_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        # ─── Лимиты просадки (акции / облигации): две карточки в ряд ───
        dd_row = QHBoxLayout()
        dd_row.setSpacing(10)
        dd_row.addWidget(self._build_dd_card(
            "Лимит просадки — Акции",
            [("Падение от цены покупки, %:", self.dd_stock_pct_edit),
             ("Падение за одну бумагу, ₽:", self.dd_stock_money_edit)]), 1)
        dd_row.addWidget(self._build_dd_card(
            "Лимит просадки — Облигации",
            [("Падение от цены покупки, %:", self.dd_bond_pct_edit),
             ("Падение за одну бумагу, ₽:", self.dd_bond_money_edit),
             ("Критическая цена (≤ % номинала):", self.dd_bond_critical_edit)]), 1)
        layout.addLayout(dd_row)

        save_row = QHBoxLayout()
        save_row.addWidget(ui_kit.make_button('Сохранить', 'success',
                                              self._save_drawdown_settings))
        save_row.addStretch(1)
        layout.addLayout(save_row)

        # ─── Цель портфеля (В.2): сумма-цель для прогресс-бара «Обзора» ───
        layout.addWidget(self._build_goal_card())

        # ─── Импорт заявок QUIK ───
        layout.addWidget(self._build_quik_card())

        # ─── Тема оформления ───
        layout.addWidget(self._build_theme_card())

        layout.addStretch(1)

    def _build_dd_card(self, title, fields):
        """Карточка лимитов просадки: описание + строки (подпись, поле)."""
        card = ui_kit.Card()
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(10, 10, 10, 10)
        card_layout.setSpacing(6)

        title_label = QLabel(title)
        title_label.setObjectName('cardTitle')
        card_layout.addWidget(title_label)

        hint = ui_kit.MutedLabel(
            "Подсветка «кандидата на продажу».\n0 — критерий выключен.")
        hint.setWordWrap(True)
        card_layout.addWidget(hint)

        for label_text, edit in fields:
            edit.setMaximumWidth(110)
            row = QHBoxLayout()
            row.addWidget(QLabel(label_text), 1)
            row.addWidget(edit)
            card_layout.addLayout(row)

        return card

    def _build_goal_card(self):
        """Карточка «Цель портфеля» (В.2): сумма-цель для «Обзора»."""
        card = ui_kit.Card()
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(10, 10, 10, 10)
        card_layout.setSpacing(6)

        title_label = QLabel("Цель портфеля")
        title_label.setObjectName('cardTitle')
        card_layout.addWidget(title_label)

        hint = ui_kit.MutedLabel(
            "Сумма-цель портфеля, ₽. На «Обзоре» показывается прогресс-баром.\n"
            "Пусто — цель не задана.")
        hint.setWordWrap(True)
        card_layout.addWidget(hint)

        row = QHBoxLayout()
        row.addWidget(QLabel("Сумма-цель, ₽:"), 1)
        self.goal_edit.setMaximumWidth(160)
        row.addWidget(self.goal_edit)
        row.addSpacing(6)
        row.addWidget(ui_kit.make_button('Сохранить', 'success',
                                         self._save_goal))
        row.addStretch(1)
        card_layout.addLayout(row)

        return card

    def _build_quik_card(self):
        """Карточка «Импорт заявок QUIK»: описание + брокер + выбор файла."""
        card = ui_kit.Card()
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(10, 10, 10, 10)
        card_layout.setSpacing(6)

        title_label = QLabel("Импорт заявок QUIK")
        title_label.setObjectName('cardTitle')
        card_layout.addWidget(title_label)

        desc = ui_kit.MutedLabel(
            "Исполненные и частично исполненные заявки из XLSX-экспорта "
            "QUIK пишутся в транзакции (для частичных — по колонке "
            "«Исполнено»); активы и баланс счёта меняются как при "
            "обычных сделках (отключается галочкой в окне импорта).\n"
            "Новые тикеры попадают в реестр (тип — по секции биржи). "
            "Дата задаётся в окне; повторный импорт дубли не создаёт.")
        desc.setWordWrap(True)
        card_layout.addWidget(desc)

        row = QHBoxLayout()
        row.addWidget(QLabel("Брокер:"))
        # Пустая первая строка: как readonly-комбобокс tk — без выбора по умолчанию
        self.quik_broker_combo.addItem("")
        self.quik_broker_combo.setMinimumWidth(200)
        row.addWidget(self.quik_broker_combo)
        row.addStretch(1)
        row.addWidget(ui_kit.make_button('Выбрать файл…', 'primary',
                                         self._import_quik_orders))
        card_layout.addLayout(row)

        return card

    def _build_theme_card(self):
        """Карточка «Оформление»: переключатель темы (применяется сразу)."""
        card = ui_kit.Card()
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(10, 10, 10, 10)
        card_layout.setSpacing(6)

        title_label = QLabel("Оформление")
        title_label.setObjectName('cardTitle')
        card_layout.addWidget(title_label)

        row = QHBoxLayout()
        row.addWidget(QLabel("Тема:"))
        self.theme_combo = QComboBox()
        self.theme_combo.setMinimumWidth(160)
        row.addWidget(self.theme_combo)
        row.addStretch(1)
        row.addWidget(ui_kit.MutedLabel(
            "Применяется сразу, без перезапуска."))
        card_layout.addLayout(row)

        return card

    # -- лимиты просадки ---------------------------------------------------------

    def _load_drawdown_settings(self):
        try:
            s = get_drawdown_settings()
            self.dd_stock_pct_edit.setText(f"{s['dd_stock_pct']:g}")
            self.dd_stock_money_edit.setText(f"{s['dd_stock_money']:g}")
            self.dd_bond_pct_edit.setText(f"{s['dd_bond_pct']:g}")
            self.dd_bond_money_edit.setText(f"{s['dd_bond_money']:g}")
            self.dd_bond_critical_edit.setText(f"{s['dd_bond_critical']:g}")
        except Exception:
            pass

    def _save_drawdown_settings(self):
        fields = [
            ("Падение (акции), %", self.dd_stock_pct_edit, 0, 100),
            ("Падение (акции), ₽", self.dd_stock_money_edit, 0, None),
            ("Падение (облигации), %", self.dd_bond_pct_edit, 0, 100),
            ("Падение (облигации), ₽", self.dd_bond_money_edit, 0, None),
            ("Критическая цена (облигации), % номинала",
             self.dd_bond_critical_edit, 0, 100),
        ]
        values = []
        for title, edit, lo, hi in fields:
            val = _parse_number(edit.text())
            if val is None:
                QMessageBox.critical(self, 'Ошибка',
                                     f"Введите корректное значение: {title}")
                return
            if val < lo or (hi is not None and val > hi):
                hi_str = hi if hi is not None else "∞"
                QMessageBox.critical(
                    self, 'Ошибка',
                    f"{title}: значение должно быть от {lo} до {hi_str}")
                return
            values.append(val)

        set_drawdown_settings(*values)
        QMessageBox.information(self, 'Сохранено', "Лимиты просадки сохранены.")

    # -- цель портфеля (В.2) ---------------------------------------------------------

    def _load_goal(self):
        try:
            goal = get_portfolio_goal()
        except Exception:
            goal = None
        if goal:
            self.goal_edit.setText(ui_kit.format_number(goal))

    def _save_goal(self):
        text = self.goal_edit.text().strip()
        if not text:
            set_portfolio_goal(None)
            QMessageBox.information(self, 'Сохранено',
                                    "Цель портфеля очищена.")
            return
        val = _parse_number(text)
        if val is None or val <= 0:
            QMessageBox.critical(
                self, 'Ошибка',
                "Введите сумму-цель положительным числом или оставьте поле "
                "пустым, чтобы очистить цель.")
            return
        set_portfolio_goal(val)
        QMessageBox.information(self, 'Сохранено', "Цель портфеля сохранена.")

    # -- брокеры и QUIK ------------------------------------------------------------

    def _populate_brokers(self):
        self._broker_map = {}
        accounts = get_all_accounts()
        for acc in accounts:
            display = acc['name']
            if acc['account_number']:
                display += f" · {acc['account_number']}"
            self.quik_broker_combo.addItem(display)
            self._broker_map[display] = acc['id']

    def _import_quik_orders(self):
        from quik_import import parse_quik_xlsx, QuikImportDialog
        path, _ = QFileDialog.getOpenFileName(
            self, "Выберите XLSX-экспорт заявок QUIK", "",
            "Excel (*.xlsx);;Все файлы (*.*)")
        if not path:
            return
        try:
            orders = parse_quik_xlsx(path)
        except ValueError as e:
            QMessageBox.critical(self, 'Ошибка формата', str(e))
            return
        except Exception as e:
            QMessageBox.critical(self, 'Ошибка чтения файла',
                                 f"Не удалось прочитать файл:\n{e}")
            return
        if not orders:
            QMessageBox.information(
                self, 'Импорт', "В файле не найдено заявок (покупка/продажа).")
            return
        accounts = get_all_accounts()
        if not accounts:
            QMessageBox.warning(
                self, 'Нет счетов',
                "Сначала создайте счёт на вкладке «Счета».")
            return

        default_account_id = self._broker_map.get(
            self.quik_broker_combo.currentText())

        def on_done(imported, skipped, new_tickers, stats=None):
            msg = f"Импортировано транзакций: {imported}"
            if skipped:
                msg += f"\nПропущено дубликатов: {skipped}"
            if new_tickers:
                msg += f"\nНовых тикеров в реестре: {new_tickers}"
            if stats:
                if stats.get('created'):
                    msg += (f"\nНовых позиций: {len(stats['created'])} "
                            f"({', '.join(dict.fromkeys(stats['created']))})")
                if stats.get('bought'):
                    msg += (f"\nДокупено позиций: {len(stats['bought'])} "
                            f"({', '.join(dict.fromkeys(stats['bought']))})")
                if stats.get('sold'):
                    msg += (f"\nПродано позиций: {len(stats['sold'])} "
                            f"({', '.join(dict.fromkeys(stats['sold']))})")
                for w in stats.get('warnings', []):
                    msg += f"\nВнимание: {w}"
            QMessageBox.information(self, 'Импорт заявок завершён', msg)

        dlg = QuikImportDialog(self, orders, accounts,
                               default_account_id=default_account_id,
                               on_done=on_done)
        dlg.exec()

    # -- тема оформления --------------------------------------------------------------

    # Понятные названия тем (Б.4): в выпадающем списке — человекочитаемое,
    # внутреннее имя хранится в itemData. Фиксированный порядок: сначала
    # светлые (бирюзовая → зелёная → индиго → бумага), затем тёмные
    # (бирюзовая → графитовая → полночь); дополнительные темы из
    # themes/*.json добавляются в конец сырыми именами.
    _THEME_LABELS = (
        ('light', 'Светлая бирюзовая'),
        ('light_green', 'Светлая зелёная'),
        ('indigo', 'Индиго'),
        ('paper', 'Тёплая бумага'),
        ('dark', 'Тёмная бирюзовая'),
        ('graphite', 'Графитовая'),
        ('midnight', 'Полночь'),
    )

    def _init_theme_combo(self):
        themes = ui_theme_qt.available_themes()
        current = app_config.load_config().get('theme', 'light')
        if current not in themes:
            current = 'light'
        known = dict(self._THEME_LABELS)
        ordered = [(name, known[name]) for name in known if name in themes]
        ordered += [(name, name) for name in themes if name not in known]
        for name, label in ordered:
            self.theme_combo.addItem(label, name)
        self.theme_combo.setCurrentIndex(
            max(0, self.theme_combo.findData(current)))
        # Подключаем после заполнения — иначе текущая тема «переключилась» бы
        # ещё на этапе сборки вкладки.
        self.theme_combo.currentIndexChanged.connect(self._on_theme_changed)

    def _on_theme_changed(self, index):
        """Смена темы: сохранить в конфиг, применить, перерисовать график."""
        name = self.theme_combo.itemData(index)
        if not name:
            return
        cfg = app_config.load_config()
        cfg['theme'] = name
        app_config.save_config(cfg)
        ui_theme_qt.apply_theme(QApplication.instance(), name)
        # matplotlib не реагирует на QSS — перерисовываем график валют
        # в новой палитре (он единственный график в этом разделе).
        if self.settings_view is not None:
            self.settings_view.currencies_tab._refresh_rate_chart()


# ═══════════════════════════════════════════════════════════
#  Вкладка «Валюты»
# ═══════════════════════════════════════════════════════════

class CurrenciesSettingsTab(QWidget):
    """Вкладка настройки валют."""

    def __init__(self, parent=None, settings_view=None):
        super().__init__(parent)
        self.settings_view = settings_view

        # Курс USD/RUB
        self.usd_rub_edit = QLineEdit("90.0")
        # Курс EUR/RUB
        self.eur_rub_edit = QLineEdit("100.0")
        # Курс CNY/RUB
        self.cny_rub_edit = QLineEdit("12.0")
        self.last_update_date_label = QLabel(
            datetime.now().strftime("%Y-%m-%d"))
        self._usd_status_label = ui_kit.MutedLabel()
        self._rates_worker = None   # QThread-воркер загрузки курсов ЦБ (или None)

        self._create_ui()
        self._load_rates_from_db()

    # -- сборка ---------------------------------------------------------------

    def _create_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        # Карточка со всеми тремя курсами в одну строку
        rates_card = ui_kit.Card()
        rates_layout = QVBoxLayout(rates_card)
        rates_layout.setContentsMargins(10, 10, 10, 10)
        rates_layout.setSpacing(6)

        title_label = QLabel("Курсы валют")
        title_label.setObjectName('cardTitle')
        rates_layout.addWidget(title_label)

        currencies_info = [
            ("USD", self.usd_rub_edit, "₽ за 1 USD"),
            ("EUR", self.eur_rub_edit, "₽ за 1 EUR"),
            ("CNY", self.cny_rub_edit, "₽ за 1 CNY"),
        ]

        rates_row = QHBoxLayout()
        rates_row.setSpacing(10)
        for label_text, edit, suffix in currencies_info:
            col_card = ui_kit.Card()
            col_layout = QVBoxLayout(col_card)
            col_layout.setContentsMargins(8, 8, 8, 8)
            col_layout.setSpacing(4)

            col_title = QLabel(label_text)
            col_title.setObjectName('cardTitle')
            col_layout.addWidget(col_title)

            row = QHBoxLayout()
            row.addWidget(QLabel("Курс:"))
            edit.setMaximumWidth(100)
            row.addWidget(edit)
            row.addStretch(1)
            col_layout.addLayout(row)

            col_layout.addWidget(ui_kit.MutedLabel(suffix))
            rates_row.addWidget(col_card, 1)
        rates_layout.addLayout(rates_row)
        layout.addWidget(rates_card)

        # Дата обновления и статус
        date_row = QHBoxLayout()
        date_row.addWidget(QLabel("Дата обновления:"))
        date_row.addWidget(self.last_update_date_label)
        date_row.addSpacing(10)
        date_row.addWidget(self._usd_status_label)
        date_row.addStretch(1)
        layout.addLayout(date_row)

        # Общие кнопки
        btn_row = QHBoxLayout()
        btn_row.addWidget(ui_kit.make_button('🔄 Обновить курсы', 'info',
                                             self._refresh_all_rates))
        btn_row.addSpacing(10)
        btn_row.addWidget(ui_kit.make_button('Сохранить', 'success',
                                             self._save_all_rates))
        btn_row.addStretch(1)
        layout.addLayout(btn_row)

        # ─── История курсов (график) ───
        layout.addWidget(self._create_rate_chart(), 1)

    def _create_rate_chart(self):
        """Панель «История курсов»: фильтры + линейный график по месяцам."""
        chart_card = ui_kit.Card()
        chart_layout = QVBoxLayout(chart_card)
        chart_layout.setContentsMargins(10, 10, 10, 10)
        chart_layout.setSpacing(6)

        title_label = QLabel("История курсов")
        title_label.setObjectName('cardTitle')
        chart_layout.addWidget(title_label)

        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel("Валюта:"))
        self.rate_currency_combo = QComboBox()
        self.rate_currency_combo.setMinimumWidth(90)
        filter_row.addWidget(self.rate_currency_combo)
        filter_row.addSpacing(12)
        filter_row.addWidget(QLabel("Год:"))
        self.rate_year_from_combo = QComboBox()
        self.rate_year_from_combo.setMinimumWidth(90)
        filter_row.addWidget(self.rate_year_from_combo)
        filter_row.addWidget(QLabel("—"))
        self.rate_year_to_combo = QComboBox()
        self.rate_year_to_combo.setMinimumWidth(90)
        filter_row.addWidget(self.rate_year_to_combo)
        filter_row.addStretch(1)
        chart_layout.addLayout(filter_row)

        self.rate_figure = Figure(figsize=(8, 3))
        # Ручные figure.tight_layout() в tk заменены на set_tight_layout:
        # расчёт отступов на каждой отрисовке, включая ресайз окна.
        self.rate_figure.set_tight_layout(True)
        self.rate_ax = self.rate_figure.add_subplot(111)
        self.rate_canvas = FigureCanvasQTAgg(self.rate_figure)
        self.rate_canvas.setMinimumHeight(220)
        chart_layout.addWidget(self.rate_canvas, 1)

        # Заполняем и подключаем ПОСЛЕ заполнения (иначе currentTextChanged
        # сработает на пустых комбобоксах при сборке).
        self.rate_currency_combo.addItems(list(RATE_HISTORY_CURRENCIES) + ["Все"])
        self.rate_currency_combo.setCurrentText("USD")
        self._populate_rate_chart_years()
        self.rate_currency_combo.currentTextChanged.connect(
            self._refresh_rate_chart)
        self.rate_year_from_combo.currentTextChanged.connect(
            self._refresh_rate_chart)
        self.rate_year_to_combo.currentTextChanged.connect(
            self._refresh_rate_chart)
        self._refresh_rate_chart()

        return chart_card

    def _populate_rate_chart_years(self):
        """Заполнить комбобоксы годов из истории курсов."""
        years = get_rate_history_years()
        if not years:
            years = [str(datetime.now().year)]
        # Сигналы заблокированы: пересборка годов не должна дёргать график —
        # перерисовка вызывается явно (как .set() в tk не звал ComboboxSelected).
        self.rate_year_from_combo.blockSignals(True)
        self.rate_year_to_combo.blockSignals(True)
        self.rate_year_from_combo.clear()
        self.rate_year_from_combo.addItems(years)
        self.rate_year_to_combo.clear()
        self.rate_year_to_combo.addItems(years)
        self.rate_year_from_combo.setCurrentText(years[-1])
        self.rate_year_to_combo.setCurrentText(years[0])
        self.rate_year_from_combo.blockSignals(False)
        self.rate_year_to_combo.blockSignals(False)

    def _refresh_rate_chart(self):
        """Перерисовать график истории курсов по фильтрам."""
        currency = self.rate_currency_combo.currentText()
        year_from = self.rate_year_from_combo.currentText()
        year_to = self.rate_year_to_combo.currentText()

        if not year_from or not year_to:
            return
        if int(year_from) > int(year_to):
            QMessageBox.warning(self, 'Неверный период',
                                "Год «С» не может быть больше года «По»")
            return

        currencies = RATE_HISTORY_CURRENCIES if currency == "Все" else (currency,)
        series = {}
        for cur in currencies:
            series[cur] = get_rate_history(cur, year_from, year_to)

        self.rate_ax.clear()

        has_data = any(series.values())
        if not has_data:
            self.rate_ax.set_title(
                "Нет данных — история начнёт накапливаться после обновления курсов")
            self.rate_ax.set_xticks([])
            self.rate_ax.set_yticks([])
            ui_theme_qt.style_chart(self.rate_figure, self.rate_ax)
            self.rate_canvas.draw()
            return

        all_months = sorted({m for pts in series.values() for m, _ in pts})
        x_index = {m: i for i, m in enumerate(all_months)}

        # Цвета читаются в момент отрисовки — после apply_theme график
        # перерисовывается уже в палитре новой темы.
        for cur in currencies:
            pts = series.get(cur) or []
            if not pts:
                continue
            xs = [x_index[m] for m, _ in pts]
            ys = [r for _, r in pts]
            line_color = {
                'USD': ui_theme_qt.INFO,
                'EUR': ui_theme_qt.ACCENT_STRONG,
                'CNY': ui_theme_qt.WARNING,
            }.get(cur, ui_theme_qt.INFO)
            self.rate_ax.plot(xs, ys, color=line_color, marker='o',
                              linewidth=1.8, markersize=4, label=cur)

        labels = []
        for m in all_months:
            month_num = int(m.split('-')[1])
            labels.append(f"{MONTHS_RU[month_num - 1]} {m[2:4]}")
        self.rate_ax.set_xticks(range(len(labels)))
        self.rate_ax.set_xticklabels(labels, rotation=45, ha='right', fontsize=8)
        self.rate_ax.set_ylabel("₽ за единицу")
        self.rate_ax.grid(True, alpha=0.3)
        title_currency = "USD / EUR / CNY" if currency == "Все" else currency
        if year_from == year_to:
            self.rate_ax.set_title(f"Курс {title_currency} — {year_from} г.", fontsize=12)
        else:
            self.rate_ax.set_title(f"Курс {title_currency} — {year_from}–{year_to} г.", fontsize=12)
        if currency == "Все":
            self.rate_ax.legend(fontsize=9)
        ui_theme_qt.style_chart(self.rate_figure, self.rate_ax)
        self.rate_canvas.draw()

    def _record_rate_history(self, rates):
        """Записать точки истории за текущий месяц и перерисовать график."""
        for cur, rate in rates.items():
            if cur in RATE_HISTORY_CURRENCIES:
                try:
                    upsert_rate_history(cur, rate)
                except Exception:
                    pass
        self._populate_rate_chart_years()
        self._refresh_rate_chart()

    # -- чтение/запись курсов -------------------------------------------------------

    def _load_rates_from_db(self):
        try:
            conn = get_connection()
            cursor = conn.cursor()

            # USD курс
            cursor.execute("SELECT setting_value, updated_at FROM settings WHERE setting_key = 'usd_rub_rate'")
            row = cursor.fetchone()
            if row:
                self.usd_rub_edit.setText(str(row["setting_value"]))
                self.last_update_date_label.setText(
                    row["updated_at"] or datetime.now().strftime("%Y-%m-%d"))

            # EUR курс
            cursor.execute("SELECT setting_value, updated_at FROM settings WHERE setting_key = 'eur_rub_rate'")
            row = cursor.fetchone()
            if row:
                self.eur_rub_edit.setText(str(row["setting_value"]))

            # CNY курс
            cursor.execute("SELECT setting_value, updated_at FROM settings WHERE setting_key = 'cny_rub_rate'")
            row = cursor.fetchone()
            if row:
                self.cny_rub_edit.setText(str(row["setting_value"]))

            self._usd_status_label.setText("")
            conn.close()
        except Exception:
            pass

    def _refresh_usd_rate(self):
        """Обновление курса USD через ЦБ РФ (в tk не подключено к UI)."""
        self._usd_status_label.setText("Загрузка...")
        QApplication.processEvents()  # показать статус до блокирующего запроса

        rates = fetch_cbr_exchange_rates()

        if rates and "USD" in rates:
            new_rate = rates["USD"]
            self.usd_rub_edit.setText(str(round(new_rate, 4)))
            today = datetime.now().strftime("%Y-%m-%d")
            self.last_update_date_label.setText(today)

            # Сохраняем в БД
            with _write_lock:
                conn = get_connection()
                cursor = conn.cursor()
                try:
                    cursor.execute("""
                        INSERT INTO settings (setting_key, setting_value, updated_at)
                        VALUES ('usd_rub_rate', ?, ?)
                        ON CONFLICT(setting_key) DO UPDATE SET setting_value = ?, updated_at = ?
                    """, (str(round(new_rate, 4)), today, str(round(new_rate, 4)), today))
                    conn.commit()
                    self._usd_status_label.setText("✓ Обновлено")
                    QMessageBox.information(
                        self, 'Успех',
                        f"Курс USD обновлён с ЦБ РФ:\n{new_rate:.4f} ₽ за 1 USD")
                except Exception as e:
                    conn.rollback()
                    QMessageBox.critical(self, 'Ошибка',
                                         f"Не удалось сохранить курс: {e}")
                finally:
                    conn.close()
        else:
            self._usd_status_label.setText("✗ Ошибка")
            QMessageBox.warning(
                self, 'Не обновлено',
                "Не удалось получить курс USD с ЦБ РФ.\n"
                "Проверьте подключение к интернету.\n\n"
                "Будет использован старый курс.")

    def _refresh_eur_rate(self):
        """Обновление курса EUR через ЦБ РФ (в tk не подключено к UI)."""
        rates = fetch_cbr_exchange_rates()

        if rates and "EUR" in rates:
            new_rate = rates["EUR"]
            self.eur_rub_edit.setText(str(round(new_rate, 4)))
            today = datetime.now().strftime("%Y-%m-%d")
            self.last_update_date_label.setText(today)

            # Сохраняем в БД
            with _write_lock:
                conn = get_connection()
                cursor = conn.cursor()
                try:
                    cursor.execute("""
                        INSERT INTO settings (setting_key, setting_value, updated_at)
                        VALUES ('eur_rub_rate', ?, ?)
                        ON CONFLICT(setting_key) DO UPDATE SET setting_value = ?, updated_at = ?
                    """, (str(round(new_rate, 4)), today, str(round(new_rate, 4)), today))
                    conn.commit()
                    QMessageBox.information(
                        self, 'Успех',
                        f"Курс EUR обновлён с ЦБ РФ:\n{new_rate:.4f} ₽ за 1 EUR")
                except Exception as e:
                    conn.rollback()
                    QMessageBox.critical(self, 'Ошибка',
                                         f"Не удалось сохранить курс: {e}")
                finally:
                    conn.close()
        else:
            QMessageBox.warning(
                self, 'Не обновлено',
                "Не удалось получить курс EUR с ЦБ РФ.\n"
                "Проверьте подключение к интернету.\n\n"
                "Будет использован старый курс.")

    def _refresh_cny_rate(self):
        """Обновление курса CNY через ЦБ РФ (в tk не подключено к UI)."""
        rates = fetch_cbr_exchange_rates()

        if rates and "CNY" in rates:
            new_rate = rates["CNY"]
            self.cny_rub_edit.setText(str(round(new_rate, 4)))
            today = datetime.now().strftime("%Y-%m-%d")
            self.last_update_date_label.setText(today)

            conn = get_connection()
            cursor = conn.cursor()
            with _write_lock:
                try:
                    cursor.execute("""
                        INSERT INTO settings (setting_key, setting_value, updated_at)
                        VALUES ('cny_rub_rate', ?, ?)
                        ON CONFLICT(setting_key) DO UPDATE SET setting_value = ?, updated_at = ?
                    """, (str(round(new_rate, 4)), today, str(round(new_rate, 4)), today))
                    conn.commit()
                    QMessageBox.information(
                        self, 'Успех',
                        f"Курс CNY обновлён с ЦБ РФ:\n{new_rate:.4f} ₽ за 1 CNY")
                except Exception as e:
                    conn.rollback()
                    QMessageBox.critical(self, 'Ошибка',
                                         f"Не удалось сохранить курс: {e}")
                finally:
                    conn.close()
        else:
            QMessageBox.warning(
                self, 'Не обновлено',
                "Не удалось получить курс CNY с ЦБ РФ.\n"
                "Проверьте подключение к интернету.\n\n"
                "Будет использован старый курс.")

    def _refresh_all_rates(self):
        """Обновление всех курсов через ЦБ РФ одним запросом (фоновый поток).

        этап 4: HTTP-запрос вынесен в QThread (_CbrRatesWorker) — интерфейс
        не блокируется; применение результатов (_apply_rates) — в UI-потоке.
        """
        worker = getattr(self, '_rates_worker', None)
        if worker is not None:
            try:
                if worker.isRunning():
                    return  # запрос уже выполняется
            except RuntimeError:
                pass  # воркер уже удалён после finished (deleteLater)

        self._usd_status_label.setText("Загрузка...")

        worker = _CbrRatesWorker()
        worker.rates.connect(self._apply_rates)
        worker.finished.connect(worker.deleteLater)
        self._rates_worker = worker
        worker.start()

    def _apply_rates(self, rates):
        """Применение курсов ЦБ в UI-потоке (слот сигнала воркера)."""
        if not rates:
            self._usd_status_label.setText("✗ Ошибка")
            QMessageBox.warning(
                self, 'Не обновлено',
                "Не удалось получить курсы с ЦБ РФ.\n"
                "Проверьте подключение к интернету.\n\n"
                "Будет использован старый курс."
            )
            return

        today = datetime.now().strftime("%Y-%m-%d")
        updated = []

        mapping = [
            ("usd_rub_rate", "USD", self.usd_rub_edit),
            ("eur_rub_rate", "EUR", self.eur_rub_edit),
            ("cny_rub_rate", "CNY", self.cny_rub_edit),
        ]

        with _write_lock:
            conn = get_connection()
            cursor = conn.cursor()
            try:
                for key, currency, edit in mapping:
                    if currency in rates:
                        new_rate = round(rates[currency], 4)
                        edit.setText(str(new_rate))
                        cursor.execute("""
                            INSERT INTO settings (setting_key, setting_value, updated_at)
                            VALUES (?, ?, ?)
                            ON CONFLICT(setting_key) DO UPDATE SET setting_value = ?, updated_at = ?
                        """, (key, str(new_rate), today, str(new_rate), today))
                        updated.append(f"{currency}: {new_rate:.4f} ₽")
                conn.commit()
                self.last_update_date_label.setText(today)
                self._usd_status_label.setText("✓ Обновлено")
                QMessageBox.information(
                    self, 'Успех', "Курсы обновлены с ЦБ РФ:\n" + "\n".join(updated))
            except Exception as e:
                conn.rollback()
                self._usd_status_label.setText("✗ Ошибка")
                QMessageBox.critical(self, 'Ошибка',
                                     f"Не удалось сохранить курсы: {e}")
            finally:
                conn.close()

        # Вне _write_lock: точка истории за текущий месяц + перерисовка графика
        if updated:
            self._record_rate_history(rates)

    def _save_all_rates(self):
        """Сохранение всех курсов (ручной ввод)."""
        mapping = [
            ("usd_rub_rate", "USD", self.usd_rub_edit),
            ("eur_rub_rate", "EUR", self.eur_rub_edit),
            ("cny_rub_rate", "CNY", self.cny_rub_edit),
        ]

        # Валидация до захвата блокировки и соединения
        validated = []
        for key, currency, edit in mapping:
            try:
                rate = float(edit.text())
                if rate <= 0:
                    QMessageBox.critical(
                        self, 'Ошибка',
                        f"Курс {currency} должен быть положительным числом")
                    return
            except ValueError:
                QMessageBox.critical(self, 'Ошибка',
                                     f"Введите корректный курс для {currency}")
                return
            validated.append((key, currency, rate))

        today = datetime.now().strftime("%Y-%m-%d")
        with _write_lock:
            conn = get_connection()
            cursor = conn.cursor()
            try:
                saved = []
                for key, currency, rate in validated:
                    cursor.execute("""
                        INSERT INTO settings (setting_key, setting_value, updated_at)
                        VALUES (?, ?, ?)
                        ON CONFLICT(setting_key) DO UPDATE SET setting_value = ?, updated_at = ?
                    """, (key, str(rate), today, str(rate), today))
                    saved.append(f"{currency}: {rate} ₽")
                conn.commit()
            except Exception as e:
                conn.rollback()
                QMessageBox.critical(self, 'Ошибка',
                                     f"Не удалось сохранить курсы: {e}")
                return
            finally:
                conn.close()

        self.last_update_date_label.setText(today)

        # Точка истории за текущий месяц + перерисовка графика
        self._record_rate_history({currency: rate for _, currency, rate in validated})

        QMessageBox.information(self, 'Сохранено',
                                "Курсы сохранены:\n" + "\n".join(saved))

    def _save_usd_rate(self):
        """Сохранение курса USD (ручной ввод, в tk не подключено к UI)."""
        self._save_rate("usd_rub_rate", "USD")

    def _save_eur_rate(self):
        """Сохранение курса EUR (ручной ввод, в tk не подключено к UI)."""
        self._save_rate("eur_rub_rate", "EUR")

    def _save_cny_rate(self):
        """Сохранение курса CNY (ручной ввод, в tk не подключено к UI)."""
        self._save_rate("cny_rub_rate", "CNY")

    def _save_rate(self, setting_key, currency_name):
        """Сохранение курса в БД (ручной ввод)."""
        if setting_key == "usd_rub_rate":
            edit = self.usd_rub_edit
        elif setting_key == "eur_rub_rate":
            edit = self.eur_rub_edit
        else:
            edit = self.cny_rub_edit

        try:
            rate = float(edit.text())
            if rate <= 0:
                QMessageBox.critical(self, 'Ошибка',
                                     "Курс должен быть положительным числом")
                return
        except ValueError:
            QMessageBox.critical(self, 'Ошибка', "Введите корректный курс")
            return

        today = datetime.now().strftime("%Y-%m-%d")
        saved = False
        with _write_lock:
            conn = get_connection()
            cursor = conn.cursor()

            try:
                cursor.execute("""
                    INSERT INTO settings (setting_key, setting_value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(setting_key) DO UPDATE SET setting_value = ?, updated_at = ?
                """, (setting_key, str(rate), today, str(rate), today))
                conn.commit()
                self.last_update_date_label.setText(today)
                saved = True
                QMessageBox.information(
                    self, 'Успех',
                    f"Курс {currency_name} сохранён: {rate} ₽ за 1 {currency_name}")
            except Exception as e:
                conn.rollback()
                QMessageBox.critical(self, 'Ошибка',
                                     f"Не удалось сохранить курс: {e}")
            finally:
                conn.close()

        if saved:
            self._record_rate_history({currency_name: rate})


# ═══════════════════════════════════════════════════════════
#  Вкладка «Хранилище»
# ═══════════════════════════════════════════════════════════

class StorageSettingsTab(QWidget):
    """Вкладка «Хранилище»: БД, архивация, импорт, сопоставление тикеров."""

    def __init__(self, parent=None, settings_view=None):
        super().__init__(parent)
        self.settings_view = settings_view
        self._broker_map = {}
        self._create_ui()
        self._populate_brokers()
        self._populate_years()

    # -- сборка ---------------------------------------------------------------

    def _create_ui(self):
        """Каркас вкладки: область с вертикальной прокруткой + панели.

        Замена tk Canvas + MouseWheel: QScrollArea сам показывает
        вертикальный скроллбар при необходимости (AsNeeded) и тянет
        контент по ширине (widgetResizable).
        """
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        outer.addWidget(self.scroll)

        self.scroll_body = QWidget()
        self.body_layout = QVBoxLayout(self.scroll_body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(8)
        self.scroll.setWidget(self.scroll_body)

        self._create_panels()
        self.body_layout.addStretch(1)

    def _create_panels(self):
        # ─── Хранилище и архивация: два столбца, как в макете ───
        top_row = QHBoxLayout()
        top_row.setSpacing(10)

        db_card = ui_kit.Card()
        db_layout = QGridLayout(db_card)
        db_layout.setContentsMargins(10, 10, 10, 10)
        db_layout.setHorizontalSpacing(8)
        db_layout.setVerticalSpacing(8)

        db_title = QLabel("Хранилище")
        db_title.setObjectName('cardTitle')
        db_layout.addWidget(db_title, 0, 0, 1, 3)

        db_layout.addWidget(QLabel("Путь к базе данных:"), 1, 0)
        self.db_path_edit = QLineEdit(get_db_path())
        self.db_path_edit.setReadOnly(True)
        db_layout.addWidget(self.db_path_edit, 1, 1)
        db_layout.addWidget(ui_kit.make_button('Обзор…', 'primary',
                                               self._browse_db), 1, 2)
        db_layout.addWidget(ui_kit.make_button('Сохранить как… (копия)',
                                               'success', self._backup_db),
                            2, 0, 1, 3)
        top_row.addWidget(db_card, 1)

        # ─── Архивация ───
        arch_card = ui_kit.Card()
        arch_layout = QGridLayout(arch_card)
        arch_layout.setContentsMargins(10, 10, 10, 10)
        arch_layout.setHorizontalSpacing(8)
        arch_layout.setVerticalSpacing(8)

        arch_title = QLabel("Архивация")
        arch_title.setObjectName('cardTitle')
        arch_layout.addWidget(arch_title, 0, 0, 1, 3)

        from app_config import get_archive_settings, get_default_archive_folder
        archive_settings = get_archive_settings()
        self.archive_check = QCheckBox("Архивировать при закрытии")
        self.archive_check.setChecked(archive_settings["enabled"])
        arch_layout.addWidget(self.archive_check, 1, 0, 1, 3)

        arch_layout.addWidget(QLabel("Количество архивов:"), 2, 0)
        self.archive_spin = QSpinBox()
        self.archive_spin.setRange(1, 99)
        self.archive_spin.setValue(int(archive_settings["count"]))
        arch_layout.addWidget(self.archive_spin, 2, 1)

        arch_layout.addWidget(QLabel("Папка для архивов:"), 3, 0)
        default_folder = archive_settings["folder"] or get_default_archive_folder()
        self.archive_folder_edit = QLineEdit(default_folder)
        arch_layout.addWidget(self.archive_folder_edit, 3, 1)
        arch_layout.addWidget(ui_kit.make_button('Обзор', 'secondary',
                                                 self._browse_archive_folder),
                              3, 2)

        arch_layout.addWidget(ui_kit.make_button('Сохранить', 'success',
                                                 self._save_archive_settings),
                              4, 0, 1, 3)
        top_row.addWidget(arch_card, 1)

        self.body_layout.addLayout(top_row)

        # ─── Импорт ───
        import_card = ui_kit.Card()
        import_layout = QVBoxLayout(import_card)
        import_layout.setContentsMargins(10, 10, 10, 10)
        import_layout.setSpacing(8)

        import_title = QLabel("Импорт")
        import_title.setObjectName('cardTitle')
        import_layout.addWidget(import_title)

        import_row = QHBoxLayout()
        import_row.setSpacing(10)
        import_row.addWidget(self._build_import_subcard(
            "Стоимость активов", asset=True), 1)
        import_row.addWidget(self._build_import_subcard(
            "Доходы", asset=False), 1)
        import_layout.addLayout(import_row)
        self.body_layout.addWidget(import_card)

        # ─── Сопоставление тикеров ───
        match_card = ui_kit.Card()
        match_layout = QVBoxLayout(match_card)
        match_layout.setContentsMargins(10, 10, 10, 10)
        match_layout.setSpacing(8)

        match_title = QLabel("Сопоставление тикеров")
        match_title.setObjectName('cardTitle')
        match_layout.addWidget(match_title)

        match_desc = ui_kit.MutedLabel(
            "После импорта CSV строки без тикера получают техническое имя "
            "(АКТИВ_1, АКТИВ_2 …).\n"
            "Кнопка сопоставит их с реестром тикеров по названию. "
            "Нужно только один раз после импорта.")
        match_desc.setWordWrap(True)
        match_layout.addWidget(match_desc)

        match_row = QHBoxLayout()
        match_row.addWidget(ui_kit.make_button(
            '🔗 Сопоставить АКТИВ_* с реестром', 'primary',
            self._convert_placeholder_tickers))
        match_row.addStretch(1)
        match_layout.addLayout(match_row)
        self.body_layout.addWidget(match_card)

    def _build_import_subcard(self, title, asset):
        """Под-карточка импорта: брокер + год + файл (+ кнопка импорта).

        asset=True — «Стоимость активов» (импорт срезов), False — «Доходы».
        """
        card = ui_kit.Card()
        grid = QGridLayout(card)
        grid.setContentsMargins(8, 8, 8, 8)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)

        title_label = QLabel(title)
        title_label.setObjectName('cardTitle')
        grid.addWidget(title_label, 0, 0, 1, 3)

        broker_combo = QComboBox()
        # Пустая первая строка: как readonly-комбобокс tk — без выбора по умолчанию
        broker_combo.addItem("")
        broker_combo.setMinimumWidth(180)
        year_combo = QComboBox()
        year_combo.setMinimumWidth(90)
        file_edit = QLineEdit()

        import_btn = ui_kit.make_button(
            'Импорт срез' if asset else 'Импорт доходов', 'primary',
            self._import_asset_values if asset else self._import_incomes)

        grid.addWidget(QLabel("Брокер:"), 1, 0)
        grid.addWidget(broker_combo, 1, 1)
        grid.addWidget(QLabel("Год:"), 2, 0)
        grid.addWidget(year_combo, 2, 1)
        grid.addWidget(import_btn, 2, 2)
        grid.addWidget(QLabel("Выберите файл:"), 3, 0)
        grid.addWidget(file_edit, 3, 1)
        grid.addWidget(ui_kit.make_button(
            'Обзор', 'secondary',
            self._browse_asset_file if asset else self._browse_income_file), 3, 2)
        grid.setColumnStretch(1, 1)

        if asset:
            self.asset_broker_combo = broker_combo
            self.asset_year_combo = year_combo
            self.asset_file_edit = file_edit
        else:
            self.income_broker_combo = broker_combo
            self.income_year_combo = year_combo
            self.income_file_edit = file_edit

        return card

    # -- БД и архивация ---------------------------------------------------------

    def _browse_db(self):
        """Выбрать существующую БД."""
        path, _ = QFileDialog.getOpenFileName(
            self, "Выберите файл базы данных", "",
            "SQLite база данных (*.db);;Все файлы (*.*)")
        if not path:
            return
        try:
            with open(path, 'rb') as f:
                header = f.read(16)
        except OSError:
            QMessageBox.critical(self, 'Ошибка',
                                 "Не удалось прочитать выбранный файл.")
            return
        if header != b"SQLite format 3\x00":
            QMessageBox.critical(self, 'Ошибка',
                                 "Выбранный файл не является базой данных SQLite.")
            return
        from app_config import set_db_path as cfg_set
        cfg_set(path)
        self.db_path_edit.setText(path)
        QMessageBox.information(
            self, 'Смена базы данных',
            "База данных изменена. Программа будет перезапущена.")
        self.settings_view.controller.relaunch_app()

    def _backup_db(self):
        """Сохранить копию текущей БД."""
        default_name = f"investments_backup_{datetime.now().strftime('%Y-%m-%d_%H%M%S')}.db"
        dest, _ = QFileDialog.getSaveFileName(
            self, "Сохранить копию базы данных", default_name,
            "SQLite база данных (*.db);;Все файлы (*.*)")
        if not dest:
            return
        # defaultextension='.db' из tk: добираем расширение, если не указано
        if not dest.lower().endswith('.db'):
            dest += '.db'
        try:
            backup_database(dest)
            QMessageBox.information(self, 'Успех',
                                    f"Копия базы данных сохранена:\n{dest}")
        except Exception as e:
            QMessageBox.critical(self, 'Ошибка',
                                 f"Не удалось сохранить копию:\n{e}")

    def _browse_archive_folder(self):
        """Выбрать папку для архивов."""
        folder = QFileDialog.getExistingDirectory(self,
                                                  "Выберите папку для архивов")
        if folder:
            self.archive_folder_edit.setText(folder)

    def _save_archive_settings(self):
        """Сохранить настройки архивации."""
        from app_config import set_archive_settings
        set_archive_settings(
            self.archive_check.isChecked(),
            int(self.archive_spin.value()),
            self.archive_folder_edit.text(),
        )
        QMessageBox.information(self, 'Сохранено',
                                "Настройки архивации сохранены.")

    # -- импорт ---------------------------------------------------------------

    def _populate_brokers(self):
        """Заполнить комбобокс брокеров."""
        self._broker_map = {}
        accounts = get_all_accounts()
        for acc in accounts:
            display = acc['name']
            if acc['account_number']:
                display += f" · {acc['account_number']}"
            for combo in (self.asset_broker_combo, self.income_broker_combo):
                combo.addItem(display)
            self._broker_map[display] = acc['id']

    def _populate_years(self):
        """Заполнить комбобоксы года из БД."""
        min_year = 2015
        max_year = datetime.now().year + 1
        generated = [str(y) for y in range(max_year, min_year - 1, -1)]
        asset_years = get_snapshot_years()
        all_years = list(dict.fromkeys(generated + asset_years))
        self.asset_year_combo.clear()
        self.asset_year_combo.addItems(all_years)
        # Как в tk: выбирается первый (максимальный) год списка.
        self.asset_year_combo.setCurrentText(all_years[0])

        income_tx_years = get_transaction_years()
        income_years = list(dict.fromkeys(generated + income_tx_years))
        self.income_year_combo.clear()
        self.income_year_combo.addItems(income_years)
        self.income_year_combo.setCurrentText(income_years[0])

    def _browse_asset_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Выберите CSV-файл", "", "CSV (*.csv);;Все файлы (*.*)")
        if path:
            self.asset_file_edit.setText(path)

    def _convert_placeholder_tickers(self):
        """Сопоставить технические тикеры АКТИВ_* с реестром по названию."""
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT COUNT(*) AS c FROM snapshot_assets WHERE ticker LIKE 'АКТИВ\\_%' ESCAPE '\\'"
        )
        sa_count = cursor.fetchone()["c"]
        cursor.execute(
            "SELECT COUNT(*) AS c FROM assets WHERE ticker LIKE 'АКТИВ\\_%' ESCAPE '\\'"
        )
        a_count = cursor.fetchone()["c"]
        conn.close()

        total = sa_count + a_count
        if total == 0:
            QMessageBox.information(
                self, 'Сопоставление',
                "Технических тикеров АКТИВ_* не найдено.\n"
                "Нечего сопоставлять."
            )
            return

        if QMessageBox.question(
                self, 'Подтверждение',
                f"Записей с тикером АКТИВ_*: {total}.\n\n"
                "Сопоставить их с реестром тикеров по названию?\n"
                "Рекомендуется сначала сделать резервную копию БД.") \
                != QMessageBox.Yes:
            return

        result = convert_placeholder_tickers()
        converted = result["converted"]
        ambiguous = result["ambiguous"]
        not_found = result["not_found"]

        lines = [f"✓ Сопоставлено: {len(converted)}"]
        for old, new, name in converted[:20]:
            lines.append(f"   {old} → {new}   «{name}»")
        if len(converted) > 20:
            lines.append(f"   …и ещё {len(converted) - 20}")

        if ambiguous:
            lines.append("")
            lines.append(f"⚠ Неоднозначно: {len(ambiguous)}")
            for old, name, tickers in ambiguous[:10]:
                lines.append(f"   {old}   «{name}»: {', '.join(tickers)}")
            if len(ambiguous) > 10:
                lines.append(f"   …и ещё {len(ambiguous) - 10}")

        if not_found:
            lines.append("")
            lines.append(f"✗ Не найдено в реестре: {len(not_found)}")
            for old, name in not_found[:10]:
                label = name if name else "(без названия)"
                lines.append(f"   {old}   «{label}»")
            if len(not_found) > 10:
                lines.append(f"   …и ещё {len(not_found) - 10}")

        QMessageBox.information(self, 'Отчёт о сопоставлении', "\n".join(lines))
        self.settings_view.tickers_tab.refresh()

    def _import_asset_values(self):
        """Импорт исторических срезов стоимости активов из CSV."""
        broker_display = self.asset_broker_combo.currentText()
        year = self.asset_year_combo.currentText()
        filepath = self.asset_file_edit.text()

        if not broker_display:
            QMessageBox.warning(self, 'Брокер не выбран',
                                "Выберите брокера из списка.")
            return
        if not year:
            QMessageBox.warning(self, 'Год не выбран', "Выберите год.")
            return
        if not filepath:
            QMessageBox.warning(self, 'Файл не выбран',
                                "Выберите CSV-файл.")
            return

        encoding = _detect_encoding(filepath)
        try:
            with open(filepath, 'r', encoding=encoding) as f:
                lines = f.readlines()
        except Exception as e:
            QMessageBox.critical(self, 'Ошибка чтения файла',
                                 f"Не удалось прочитать файл:\n{e}")
            return

        balance_row = None
        deposit_row = None
        asset_rows = []
        counter = 1
        for line in lines:
            line = line.strip()
            if not line:
                continue
            parts = line.split(';')
            if len(parts) < 4:
                continue
            if _is_header_row(parts):
                continue

            name = parts[0].strip()
            ticker = parts[1].strip()
            asset_type = parts[2].strip().lower()
            currency_code = parts[3].strip() or 'RUB'

            if asset_type == 'баланс':
                if balance_row is None:
                    mv = {}
                    for i in range(4, 16):
                        if i < len(parts):
                            val = _parse_number(parts[i])
                            if val is not None and val != 0:
                                mv[i - 3] = val
                    if mv:
                        balance_row = {'currency_code': currency_code,
                                       'month_values': mv}
                continue

            if asset_type == 'пополнил':
                if deposit_row is None:
                    mv = {}
                    for i in range(4, 16):
                        if i < len(parts):
                            val = _parse_number(parts[i])
                            if val is not None and val != 0:
                                mv[i - 3] = val
                    if mv:
                        deposit_row = {'currency_code': currency_code,
                                       'month_values': mv}
                continue

            if not ticker:
                ticker = f"АКТИВ_{counter}"
                counter += 1

            month_values = {}
            for i in range(4, 16):
                if i < len(parts):
                    val = _parse_number(parts[i])
                    if val is not None and val != 0:
                        month_values[i - 3] = val

            asset_rows.append({
                'name': name,
                'ticker': ticker,
                'asset_type': asset_type,
                'currency_code': currency_code,
                'month_values': month_values,
            })

        if not asset_rows:
            QMessageBox.information(self, 'Импорт',
                                    "Файл не содержит данных для импорта.")
            return

        broker_id = self._broker_map.get(broker_display)
        if not broker_id:
            QMessageBox.critical(self, 'Ошибка',
                                 "Не удалось определить ID брокера.")
            return

        result = import_asset_slices(broker_id, int(year), asset_rows,
                                     balance_row, deposit_row)

        if result[0] == -1:
            conflict_months = ', '.join(result[1])
            QMessageBox.warning(
                self, 'Срезы уже существуют',
                f"За следующие месяцы уже есть срезы:\n{conflict_months}\n\n"
                "Импорт отменён. Удалите существующие срезы и попробуйте снова."
            )
            return

        months, slices = result
        total_assets = len(asset_rows)

        new_tickers = 0
        for row in asset_rows:
            ticker = row['ticker'].strip()
            name = row['name'].strip() if row['name'] else ''
            if not ticker or ticker.startswith('АКТИВ_'):
                continue
            existing = get_ticker_name(ticker)
            if existing is None:
                try:
                    add_ticker_name(ticker, name)
                    new_tickers += 1
                except ValueError:
                    pass
            elif not existing and name:
                update_ticker_name(ticker, name)

        balance_info = ""
        if balance_row and balance_row.get('month_values'):
            balance_info = f"\nБаланс: {len(balance_row['month_values'])} мес."
        deposit_info = ""
        if deposit_row and deposit_row.get('month_values'):
            deposit_info = f"\nПополнения/выводы: {len(deposit_row['month_values'])} мес."
        ticker_info = f"\nТикеров добавлено: {new_tickers}" if new_tickers > 0 else ""
        QMessageBox.information(
            self, 'Импорт завершён',
            f"Импортировано:\n"
            f"Активов: {total_assets}\n"
            f"Срезов: {slices}\n"
            f"Месяцев: {months}{balance_info}{deposit_info}{ticker_info}"
        )
        self._populate_years()
        self.settings_view.tickers_tab.refresh()

    def _browse_income_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Выберите CSV-файл", "", "CSV (*.csv)")
        if path:
            self.income_file_edit.setText(path)

    def _import_incomes(self):
        """Импорт доходов (купоны, дивиденды) из CSV."""
        broker_display = self.income_broker_combo.currentText()
        year = self.income_year_combo.currentText()
        filepath = self.income_file_edit.text()

        if not broker_display:
            QMessageBox.warning(self, 'Брокер не выбран',
                                "Выберите брокера из списка.")
            return
        if not year:
            QMessageBox.warning(self, 'Год не выбран', "Выберите год.")
            return
        if not filepath:
            QMessageBox.warning(self, 'Файл не выбран',
                                "Выберите CSV-файл.")
            return

        encoding = _detect_encoding(filepath)
        try:
            with open(filepath, 'r', encoding=encoding) as f:
                lines = f.readlines()
        except Exception as e:
            QMessageBox.critical(self, 'Ошибка чтения файла',
                                 f"Не удалось прочитать файл:\n{e}")
            return

        income_rows = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            parts = line.split(';')
            if len(parts) < 4:
                continue
            if parts[0].strip().lower() == 'актив' and 'тип' in parts[2].strip().lower():
                continue

            name = parts[0].strip()
            ticker = parts[1].strip()
            income_type = parts[2].strip().lower()
            currency_code = parts[3].strip() or 'RUB'

            if income_type not in ('купон', 'дивиденд'):
                continue

            month_values = {}
            for i in range(4, 16):
                if i < len(parts):
                    val = _parse_number(parts[i])
                    if val is not None and val != 0:
                        month_values[i - 3] = val

            if month_values:
                income_rows.append({
                    'name': name,
                    'ticker': ticker,
                    'income_type': income_type,
                    'currency_code': currency_code,
                    'month_values': month_values,
                })

        if not income_rows:
            QMessageBox.information(self, 'Импорт',
                                    "Файл не содержит данных для импорта.")
            return

        broker_id = self._broker_map.get(broker_display)
        if not broker_id:
            QMessageBox.critical(self, 'Ошибка',
                                 "Не удалось определить ID брокера.")
            return

        created, without_asset = import_incomes(broker_id, int(year),
                                                income_rows)

        if created == 0:
            QMessageBox.information(self, 'Импорт',
                                    "Нет данных для импорта (все значения = 0).")
            return

        msg = f"Импортировано: {created} записей"
        if without_asset > 0:
            msg += f"\n{without_asset} без актива (нет в портфеле)"
        QMessageBox.information(self, 'Импорт завершён', msg)
        self._populate_years()


# ═══════════════════════════════════════════════════════════
#  Вкладка «Тикеры»
# ═══════════════════════════════════════════════════════════

_TYPE_MAP = {'акция': 'Акция', 'облигация': 'Облигация', 'etf': 'ETF'}
_TYPE_CHOICES = ['акция', 'облигация', 'etf']
_CURRENCY_CHOICES = ['RUB', 'USD', 'EUR', 'CNY']

# Колонка «Выкл» в таблице реестра (клик по ней переключает флаг)
_OFF_COLUMN = 5


def _ui_type(key):
    """Преобразовать хранящийся тип в отображаемый."""
    return _TYPE_MAP.get(key, key) if key else ''


class TickerRegistryTab(QWidget):
    """Вкладка управления реестром тикеров."""

    def __init__(self, parent=None):
        super().__init__(parent)
        # Debounce поиска: after(300) из tk → одноразовый QTimer,
        # перезапускаемый каждым вводом текста.
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self.refresh)
        self._sync_worker = None    # QThread-воркер синхронизации MOEX (или None)
        self._create_ui()
        self.refresh()

    # -- сборка ---------------------------------------------------------------

    def _create_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        # Поиск + статус синхронизации справа
        search_row = QHBoxLayout()
        search_row.addWidget(QLabel("Поиск:"))
        self.search_edit = QLineEdit()
        self.search_edit.setMaximumWidth(320)  # width=30 в tk
        search_row.addWidget(self.search_edit)
        search_row.addStretch(1)
        self._sync_status_label = ui_kit.MutedLabel()
        search_row.addWidget(self._sync_status_label)
        layout.addLayout(search_row)
        self.search_edit.textChanged.connect(self._on_search)

        # Кнопки
        btn_row = QHBoxLayout()
        btn_row.setSpacing(4)
        btn_row.addWidget(ui_kit.make_button('Добавить', 'success',
                                             self._add_ticker))
        btn_row.addWidget(ui_kit.make_button('Редактировать', 'info',
                                             self._edit_ticker))
        btn_row.addWidget(ui_kit.make_button('Удалить', 'danger',
                                             self._delete_ticker))
        btn_row.addWidget(ui_kit.make_button('🔄 Обновить с биржи', 'warning',
                                             self._sync_from_moex))
        btn_row.addWidget(ui_kit.make_button('↑ Импорт', 'secondary',
                                             self._import_tickers))
        btn_row.addWidget(ui_kit.make_button('↓ Экспорт', 'secondary',
                                             self._export_tickers))
        btn_row.addStretch(1)
        layout.addLayout(btn_row)

        # Таблица реестра
        table_card = ui_kit.Card()
        table_layout = QVBoxLayout(table_card)
        table_layout.setContentsMargins(10, 10, 10, 10)
        table_layout.setSpacing(6)

        title_label = QLabel("Реестр")
        title_label.setObjectName('cardTitle')
        table_layout.addWidget(title_label)

        columns = [
            {'header': 'Тикер', 'key': 'ticker'},
            {'header': 'Название', 'key': 'name'},
            {'header': 'Тип', 'key': 'type'},
            {'header': 'Лотность', 'key': 'lot_size'},
            {'header': 'Валюта', 'key': 'currency'},
            {'header': 'Выкл', 'key': 'off', 'align': 'center'},
        ]
        self.model = ui_kit.TableModel(columns, [],
                                       row_colors=self._row_colors)
        self.model.key_key = 'ticker'
        self.table = ui_kit.make_table(self.model)

        # Ширины как в tk; «Название» тянется, «Выкл» — фиксированная
        # (stretch=False в tk), поэтому stretchLastSection выключаем.
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        widths = (140, 200, 70, 60, 60, 50)
        for i, width in enumerate(widths):
            self.table.setColumnWidth(i, width)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.setSectionResizeMode(_OFF_COLUMN, QHeaderView.Fixed)

        table_layout.addWidget(self.table, 1)
        layout.addWidget(table_card, 1)

        # Клик по колонке «Выкл» — переключить флаг; двойной клик —
        # редактирование (кроме колонки «Выкл»).
        # clicked(QModelIndex) — сигнал QAbstractItemView (у QTableView
        # нет cellClicked из QTableWidget).
        self.table.clicked.connect(self._on_cell_clicked)
        self.table.doubleClicked.connect(self._on_double_click)

    def _row_colors(self, row, index):
        """Выключенные тикеры — приглушённым (tag 'disabled' в tk).

        Цвет читается в момент отрисовки: после смены темы repolish
        перерисует таблицу уже в палитре новой темы.
        """
        if row.get('disabled'):
            return None, ui_theme_qt.TEXT_2
        return None

    # -- таблица ---------------------------------------------------------------

    def _on_cell_clicked(self, index):
        """Клик по колонке «Выкл» — переключить отключение тикера."""
        if index.column() != _OFF_COLUMN:
            return
        row = index.row()
        if row < 0 or row >= len(self.model.rows):
            return
        ticker = str(self.model.rows[row]['ticker'])
        info = get_ticker_info(ticker)
        new_state = not (info and info.get("disabled"))
        set_ticker_disabled(ticker, new_state)
        self.refresh()

    def _on_double_click(self, index):
        """Двойной клик: редактирование (кроме колонки «Выкл»)."""
        if index.column() == _OFF_COLUMN:
            return
        self._edit_ticker()

    def _on_search(self):
        """Перезапустить обновление с debounce для поиска (300 мс)."""
        self._search_timer.start(300)

    def refresh(self):
        """Обновить таблицу с учётом строки поиска."""
        search = self.search_edit.text().strip().lower()
        rows = get_all_ticker_names()

        data = []
        for row in rows:
            ticker = row[0]
            name = row[1] or ''
            asset_type = row[2]
            lot_size = row[3]
            currency = row[4]
            disabled = row[5] if len(row) > 5 else 0
            if (search and search not in ticker.lower()
                    and search not in name.lower()
                    and search not in (asset_type or '').lower()):
                continue
            data.append({
                'ticker': ticker,
                'name': name,
                'type': _ui_type(asset_type),
                'lot_size': lot_size or '',
                'currency': currency or '',
                'off': '☑' if disabled else '☐',
                'disabled': bool(disabled),
            })
        self.model.set_rows(data)

    # -- CRUD -------------------------------------------------------------------

    def _add_ticker(self):
        """Добавить новый тикер."""
        dialog = _TickerDialog(self)
        if dialog.exec() == QDialog.Accepted:
            self.refresh()

    def _edit_ticker(self):
        """Редактировать выбранный тикер."""
        sel = self.table.selectionModel().selectedRows()
        if not sel:
            QMessageBox.warning(self, 'Выбор',
                                "Выберите запись для редактирования")
            return

        row = self.model.rows[sel[0].row()]
        ticker = str(row['ticker']).strip().upper()

        # Полная информация в БД (тип может быть в нижнем регистре)
        info = get_ticker_info(ticker) or {}
        data = {
            'old_ticker': ticker,
            'ticker': ticker,
            'name': row['name'],
            'type': info.get('asset_type') or 'акция',
            'lot_size': info.get('lot_size', 1),
            'currency': info.get('currency') or '',
            'disabled': bool(info.get('disabled')),
        }

        dialog = _TickerDialog(self, ticker_data=data)
        if dialog.exec() == QDialog.Accepted:
            self.refresh()

    def _delete_ticker(self):
        """Удалить выбранную запись."""
        sel = self.table.selectionModel().selectedRows()
        if not sel:
            QMessageBox.warning(self, 'Выбор',
                                "Выберите запись для удаления")
            return

        ticker = str(self.model.rows[sel[0].row()]['ticker'])

        if QMessageBox.question(
                self, 'Подтверждение',
                f"Удалить тикер {ticker} из реестра?") == QMessageBox.Yes:
            delete_ticker_name(ticker)
            self.refresh()

    # -- синхронизация с Мосбиржей -------------------------------------------------

    def _sync_from_moex(self):
        """Обновить данные тикеров с Мосбиржи (выключенные не опрашиваются).

        Этап 4: запросы и короткие записи в БД — в QThread-воркере
        (_MoexSyncWorker), статус и итог доставляются сигналами в UI-поток;
        пауза 350 мс между запросами (этикет Мосбиржи) — внутри воркера.
        """
        worker = getattr(self, '_sync_worker', None)
        if worker is not None:
            try:
                if worker.isRunning():
                    return  # синхронизация уже выполняется
            except RuntimeError:
                pass  # воркер уже удалён после finished (deleteLater)

        sel = self.table.selectionModel().selectedRows()
        if sel:
            all_tickers = [str(self.model.rows[i.row()]['ticker']) for i in sel]
        else:
            all_tickers = [str(r['ticker']) for r in self.model.rows]

        # Тикеры с флагом «Выкл» не проверяем (например, погашенные облигации)
        disabled_set = get_disabled_tickers()
        tickers = [t for t in all_tickers if t not in disabled_set]
        skipped = len(all_tickers) - len(tickers)

        if not tickers:
            QMessageBox.information(
                self, 'Информация',
                "Нет тикеров для обновления"
                + (f" (выключено: {skipped})." if skipped else "."))
            return

        self._sync_status_label.setText("Обновление...")
        self._sync_skipped = skipped

        # При уничтожении вкладки сигналы рвутся автоматически — воркер
        # довершает синхронизацию в фоне и удаляется через deleteLater.
        worker = _MoexSyncWorker(tickers)
        worker.status.connect(self._sync_status_label.setText)
        worker.done.connect(self._on_moex_sync_done)
        worker.finished.connect(worker.deleteLater)
        self._sync_worker = worker
        worker.start()

    def _on_moex_sync_done(self, result):
        """Сигнал «синхронизация завершена» (UI-поток): статус + предупреждение."""
        ok, fail, auto_disabled, failed_list = result
        skipped = getattr(self, '_sync_skipped', 0)
        msg = f"Готово: {ok} OK, {fail} ошибок"
        if auto_disabled > 0:
            msg += f", выключено: {auto_disabled}"
        if skipped > 0:
            msg += f", пропущено (выкл): {skipped}"
        self._sync_status_label.setText(msg)
        self.refresh()
        if failed_list:
            lines = [f"Не удалось обновить ({len(failed_list)}):"]
            for t, reason in failed_list:
                lines.append(f"  {t} — {reason}")
            lines.append("")
            lines.append(
                "Выключенные тикеры не участвуют в обновлении цен "
                "и синхронизации.")
            QMessageBox.warning(self, 'Необновлённые тикеры',
                                "\n".join(lines))

    # -- CSV импорт/экспорт ----------------------------------------------------------

    def _export_tickers(self):
        """Экспорт тикеров в CSV-файл (';', запятая-десятичная, UTF-8 BOM)."""
        default_name = f"tickers_export_{datetime.now().strftime('%Y-%m-%d')}.csv"
        filepath, _ = QFileDialog.getSaveFileName(
            self, "Экспорт тикеров", default_name,
            "CSV (*.csv);;Все файлы (*.*)")
        if not filepath:
            return
        # defaultextension='.csv' из tk: добираем расширение, если не указано
        if not filepath.lower().endswith('.csv'):
            filepath += '.csv'
        rows = get_all_ticker_names()
        if not rows:
            QMessageBox.information(self, 'Экспорт',
                                    "Реестр тикеров пуст.")
            return
        try:
            with open(filepath, 'w', encoding='utf-8-sig', newline='') as f:
                f.write('Тикер;Название;Тип;Лотность;Валюта;Выкл\n')
                for row in rows:
                    ticker, name, asset_type, lot_size, currency = row[:5]
                    disabled = row[5] if len(row) > 5 else 0
                    name = name or ''
                    if ';' in name:
                        name = '"' + name.replace('"', '""') + '"'
                    ui_type = _ui_type(asset_type)
                    f.write(f'{ticker};{name};{ui_type};{lot_size or ""};'
                            f'{currency or ""};{1 if disabled else 0}\n')
            QMessageBox.information(
                self, 'Успех',
                f"Экспортировано {len(rows)} тикеров.\n{filepath}")
        except Exception as e:
            QMessageBox.critical(self, 'Ошибка',
                                 f"Не удалось экспортировать:\n{e}")

    def _import_tickers(self):
        """Импорт тикеров из CSV-файла."""
        filepath, _ = QFileDialog.getOpenFileName(
            self, "Импорт тикеров", "",
            "CSV (*.csv);;Все файлы (*.*)")
        if not filepath:
            return
        encoding = _detect_encoding(filepath)
        try:
            with open(filepath, 'r', encoding=encoding) as f:
                lines = f.readlines()
        except Exception as e:
            QMessageBox.critical(self, 'Ошибка чтения',
                                 f"Не удалось прочитать файл:\n{e}")
            return
        rows = []
        for i, line in enumerate(lines):
            line = line.strip()
            if not line:
                continue
            parts = line.split(';')
            if len(parts) < 1:
                continue
            if i == 0 and parts[0].strip() in ('Тикер', 'ticker', 'TICKER'):
                continue
            ticker = parts[0].strip()
            name = parts[1].strip() if len(parts) > 1 else ''
            # Тип — обратная совместимость: если введена заглавная буква, маппим
            asset_type = ''
            if len(parts) > 2:
                raw = parts[2].strip().lower()
                if raw in _TYPE_CHOICES:
                    asset_type = raw
                elif raw == 'акции' or raw.startswith('акц'):
                    asset_type = 'акция'
                elif raw == 'бонд' or raw.startswith('обл'):
                    asset_type = 'облигация'
                elif raw in ('etf', 'птф', 'зптф', 'бптф', 'фонд'):
                    asset_type = 'etf'
            lot_size = 1
            if len(parts) > 3:
                try:
                    lot_size = float(parts[3].strip().replace(',', '.'))
                except (ValueError, TypeError):
                    pass
            currency = ''
            if len(parts) > 4:
                currency = parts[4].strip().upper()
                if currency not in _CURRENCY_CHOICES:
                    currency = ''
            disabled = 0
            if len(parts) > 5:
                raw_off = parts[5].strip().lower()
                if raw_off in ('1', 'да', 'true', 'yes', 'y', 'выкл', '☑'):
                    disabled = 1
            if not ticker:
                continue
            rows.append((ticker, name, asset_type, lot_size, currency,
                         disabled))
        if not rows:
            QMessageBox.information(self, 'Импорт',
                                    "Файл не содержит данных для импорта.")
            return
        try:
            count = import_ticker_names(rows)
            QMessageBox.information(
                self, 'Успех',
                f"Импортировано {count} тикеров.\n{filepath}")
            self.refresh()
        except Exception as e:
            QMessageBox.critical(self, 'Ошибка',
                                 f"Не удалось импортировать:\n{e}")


class _TickerDialog(QDialog):
    """Форма добавления/редактирования тикера.

    В tk это два почти одинаковых inline-Toplevel; здесь один класс:
    ticker_data=None — добавление, словарь — редактирование (с чекбоксом
    «Выключить от обновления цен»).
    """

    def __init__(self, parent=None, ticker_data=None):
        super().__init__(parent)
        self.ticker_data = ticker_data
        is_edit = ticker_data is not None
        self.setWindowTitle("Редактировать тикер" if is_edit
                            else "Добавить тикер")
        self.setMinimumWidth(380)  # geometry("380x…") из tk

        defaults = ticker_data or {}
        grid = QGridLayout(self)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        row = 0

        self.ticker_edit = QLineEdit(defaults.get('ticker', ''))
        grid.addWidget(QLabel('Тикер:'), row, 0)
        grid.addWidget(self.ticker_edit, row, 1)
        row += 1

        self.name_edit = QLineEdit(defaults.get('name', ''))
        grid.addWidget(QLabel('Название:'), row, 0)
        grid.addWidget(self.name_edit, row, 1)
        row += 1

        # Тип: readonly-комбобокс; значение вне списка (редкий случай)
        # добавляем в список, чтобы отобразить как в tk.
        self.type_combo = QComboBox()
        self.type_combo.addItems(_TYPE_CHOICES)
        init_type = defaults.get('type') or 'акция'
        if init_type not in _TYPE_CHOICES:
            self.type_combo.insertItem(0, init_type)
        self.type_combo.setCurrentText(init_type)
        grid.addWidget(QLabel('Тип:'), row, 0)
        grid.addWidget(self.type_combo, row, 1)
        row += 1

        # Лотность: как Spinbox в tk — произвольный текст, при сохранении
        # float() с fallback 1 (comma — десятичный разделитель).
        self.lot_edit = QLineEdit(str(defaults.get('lot_size', 1)))
        grid.addWidget(QLabel('Лотность:'), row, 0)
        grid.addWidget(self.lot_edit, row, 1)
        row += 1

        # Валюта: в режиме редактирования возможно пустое значение (tk ''),
        # поэтому пустой пункт добавляется только сюда.
        self.currency_combo = QComboBox()
        curr_items = list(_CURRENCY_CHOICES)
        init_curr = defaults.get('currency') or ''
        if init_curr and init_curr not in curr_items:
            curr_items.insert(0, init_curr)
        elif is_edit and not init_curr:
            curr_items.insert(0, '')
        self.currency_combo.addItems(curr_items)
        self.currency_combo.setCurrentText(init_curr)
        grid.addWidget(QLabel('Валюта:'), row, 0)
        grid.addWidget(self.currency_combo, row, 1)
        row += 1

        self.off_check = None
        if is_edit:
            self.off_check = QCheckBox(
                "Выключить от обновления цен (снята с торгов)")
            self.off_check.setChecked(bool(defaults.get('disabled')))
            grid.addWidget(self.off_check, row, 0, 1, 2)
            row += 1

        grid.addWidget(
            ui_kit.make_button_box([
                ('Сохранить', 'success', self._on_ok,
                 QDialogButtonBox.AcceptRole),
                ('Отмена', 'secondary', self.reject,
                 QDialogButtonBox.RejectRole),
            ]), row, 0, 1, 2)

    def _on_ok(self):
        ticker = self.ticker_edit.text().strip().upper()
        name = self.name_edit.text().strip()
        asset_type = self.type_combo.currentText()
        currency = self.currency_combo.currentText()
        try:
            lot_size = float(self.lot_edit.text().replace(',', '.'))
        except ValueError:
            lot_size = 1
        if not ticker:
            QMessageBox.warning(self, 'Ошибка', "Введите тикер")
            return
        if not name:
            QMessageBox.warning(self, 'Ошибка', "Введите название")
            return
        try:
            if self.ticker_data is None:
                add_ticker_name(ticker, name, asset_type=asset_type,
                                lot_size=lot_size, currency=currency)
            else:
                rename_ticker(self.ticker_data['old_ticker'], ticker, name)
                update_ticker_name(ticker, name, lot_size=lot_size,
                                   currency=currency, asset_type=asset_type)
                set_ticker_disabled(ticker,
                                    bool(self.off_check.isChecked()))
        except ValueError as e:
            if self.ticker_data is None:
                QMessageBox.warning(self, 'Ошибка',
                                    f"Тикер {ticker} уже существует")
            else:
                QMessageBox.warning(self, 'Ошибка', str(e))
            return
        self.accept()


# ═══════════════════════════════════════════════════════════
#  Вкладка «Эталонные ОФЗ»
# ═══════════════════════════════════════════════════════════

def _fmt_matdate(s):
    """'YYYY-MM-DD' → 'ДД.ММ.ГГГГ'; при разборе — как есть."""
    try:
        return datetime.strptime(s, "%Y-%m-%d").strftime("%d.%m.%Y")
    except (ValueError, TypeError):
        return s or ''


def _fmt_years_left(matdate, today):
    """Срок от сегодня до погашения: «4,8 лет» (запятая, 1 знак)."""
    try:
        mat = datetime.strptime(matdate, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return '—'
    days = (mat - today).days
    if days < 0:
        return '—'
    return f"{days / 365.25:.1f}".replace('.', ',') + ' лет'


def _fmt_ytm(value):
    """YTM, %: «16,17» (2 знака, запятая); пусто — «—»."""
    if value is None:
        return '—'
    return f"{value:.2f}".replace('.', ',')


def _fmt_updated(s):
    """'YYYY-MM-DD HH:MM' → 'ДД.ММ.ГГГГ ЧЧ:ММ'; пусто — «—»."""
    if not s:
        return '—'
    try:
        return datetime.strptime(s, "%Y-%m-%d %H:%M").strftime("%d.%m.%Y %H:%M")
    except (ValueError, TypeError):
        return s


class OfzBenchmarkTab(QWidget):
    """Вкладка «Эталонные ОФЗ»: эталонная корзина и последние YTM (только чтение).

    Корзина собирается и обновляется автоматически в цикле «Обновить цены»
    (ofz.update_ofz_data — кнопка на вкладке «Активы» и путь Обзор/срезы);
    сама вкладка сеть не трогает: refresh() только читает ofz_basket (актуальный
    YTM закэширован в строке, по образцу assets.current_price). Вкладки
    пересоздаются при каждом переключении меню — свежесть гарантируется
    контрактом refresh().
    """

    # Ширины колонок: «Тикер» тянется, остальные фиксированные
    # (по образцу TickerRegistryTab)
    _WIDTHS = (90, 160, 110, 120, 90)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._create_ui()
        self.refresh()

    # -- сборка ---------------------------------------------------------------

    def _create_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        # Строка статуса: когда корзина последний раз обновлялась
        self._status_label = ui_kit.MutedLabel()
        layout.addWidget(self._status_label)

        # Корзина: карточка с read-only таблицей (клики не обрабатываем,
        # row_colors нет — модель read-only по контракту ui_kit.TableModel)
        table_card = ui_kit.Card()
        table_layout = QVBoxLayout(table_card)
        table_layout.setContentsMargins(10, 10, 10, 10)
        table_layout.setSpacing(6)

        title_label = QLabel("Эталонная корзина")
        title_label.setObjectName('cardTitle')
        table_layout.addWidget(title_label)

        columns = [
            {'header': 'Срок, лет', 'key': 'target_term', 'align': 'right'},
            {'header': 'Тикер', 'key': 'secid'},
            {'header': 'Погашение', 'key': 'matdate_disp', 'align': 'center'},
            {'header': 'До погашения', 'key': 'left_disp', 'align': 'center'},
            {'header': 'YTM, %', 'key': 'ytm_disp', 'align': 'right'},
        ]
        self.model = ui_kit.TableModel(columns, [])
        self.table = ui_kit.make_table(self.model)

        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        for i, width in enumerate(self._WIDTHS):
            self.table.setColumnWidth(i, width)
        header.setSectionResizeMode(1, QHeaderView.Stretch)

        # Подсказка пустой корзины (цены ещё не обновляли) — вместо строк
        self._empty_label = ui_kit.MutedLabel(
            'Корзина ещё не собрана — обновите цены (вкладка "Активы")')
        self._empty_label.setVisible(False)

        table_layout.addWidget(self.table, 1)
        table_layout.addWidget(self._empty_label)
        layout.addWidget(table_card, 1)

    # -- данные ---------------------------------------------------------------

    def refresh(self):
        """Прочитать корзину из БД и пересобрать таблицу (сеть не трогает)."""
        rows = get_ofz_basket()
        today = datetime.now().date()

        data = []
        updated = ''
        for row in rows:
            # 'YYYY-MM-DD HH:MM' сравним строкой — maksimum = последняя запись
            if row["ytm_updated"] and row["ytm_updated"] > updated:
                updated = row["ytm_updated"]
            data.append({
                'target_term': row["target_term"],
                'secid': row["secid"],
                'matdate_disp': _fmt_matdate(row["matdate"]),
                'left_disp': _fmt_years_left(row["matdate"], today),
                'ytm_disp': _fmt_ytm(row["current_ytm"]),
            })
        self.model.set_rows(data)

        self._status_label.setText(
            "Корзина собирается автоматически при обновлении цен. "
            f"Обновлено: {_fmt_updated(updated)}")
        self.table.setVisible(bool(data))
        self._empty_label.setVisible(not data)
