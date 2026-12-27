import tkinter as tk
import ttkbootstrap as tb
from tkinter import messagebox
import threading
import queue
import webbrowser
from urllib.parse import quote
from database import (
    get_all_assets, add_asset, sell_asset, remove_asset, update_asset,
    update_asset_price, get_all_accounts, get_account, get_exchange_rates,
    get_asset, calculate_total_in_rubles, buy_more_asset,
    credit_coupon_or_dividend, get_currencies, get_currency_id,
    get_ticker_name, get_ticker_info, search_ticker_names,
    update_ticker_name, update_ticker_from_moex,
    get_disabled_tickers, set_ticker_disabled,
    get_drawdown_settings,
)
from datetime import datetime
from api_client import (
    fetch_price, is_connected, _fetch_bond_static, _fetch_share_static,
    fetch_ticker_static
)
from calendar_utils import create_date_entry
from table_utils import apply_zebra, reveal_row_colors
import ui_theme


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


def _bind_entry_context_menu(widget):
    def do_copy():
        widget.event_generate('<<Copy>>')
    def do_paste(event=None):
        try:
            clipboard = widget.winfo_toplevel().clipboard_get()
            cursor_pos = widget.index(tk.INSERT)
            widget.insert(cursor_pos, clipboard)
        except tk.TclError:
            pass
    def do_cut():
        widget.event_generate('<<Cut>>')
    def show_menu(event):
        menu = tk.Menu(widget, tearoff=0)
        menu.add_command(label="Копировать", command=do_copy)
        menu.add_command(label="Вставить", command=do_paste)
        menu.add_command(label="Вырезать", command=do_cut)
        menu.post(event.x_root, event.y_root)
    widget.bind("<Button-3>", show_menu)


def _bind_comma_to_dot(entry):
    """Заменить запятую на точку при вводе и при вставке из буфера в числовых полях."""
    def on_comma(_event):
        entry.insert(tk.INSERT, '.')
        return 'break'
    entry.bind('<Key-comma>', on_comma)
    _orig_insert = entry.insert
    def _insert_with_dot(*args, **kwargs):
        return _orig_insert(*args, **kwargs)
    def _fix_on_insert(_event=None):
        try:
            val = entry.get()
            if ',' in val:
                entry.delete(0, tk.END)
                entry.insert(0, val.replace(',', '.'))
        except Exception:
            pass
    entry.bind('<KeyRelease>', _fix_on_insert)


def _center_dialog(dialog, width, height):
    """Задать размер диалога и открыть его по центру экрана."""
    x = (dialog.winfo_screenwidth() - width) // 2
    y = (dialog.winfo_screenheight() - height) // 2
    dialog.geometry(f"{width}x{height}+{x}+{y}")


class AssetsView(tb.Frame):
    """Вкладка управления активами."""

    def __init__(self, parent, controller=None):
        super().__init__(parent)
        self.controller = controller
        self.current_broker_id = None  # None = все брокеры
        self._refresh_btn = None
        self._refresh_cancel = threading.Event()
        self._refresh_queue = None
        self._refresh_in_progress = False
        self._pending_selection = set()
        # Запасное состояние для использования вкладки без контроллера.
        self._local_price_directions = {}
        self._create_ui()
        self.bind('<Destroy>', self._on_destroy, add='+')
        self.refresh()

    def _on_destroy(self, event):
        """Снять биндинги с окна приложения при закрытии вкладки."""
        self._refresh_cancel.set()
        if event.widget is not self:
            return
        try:
            if getattr(self, '_top_key_bindid', None):
                self._toplevel.unbind('<Key>', self._top_key_bindid)
        except (tk.TclError, AttributeError):
            pass

    def set_broker(self, broker_id):
        """Установить текущего выбранного брокера."""
        self.current_broker_id = broker_id

    def _create_ui(self):
        """Создание интерфейса."""
        # Поисковый запрос фильтра — набирается прямо в таблице (см. _on_tree_key)
        self.search_var = tk.StringVar()

        # Рамка таблицы
        table_frame = tb.Frame(self)
        table_frame.pack(fill=tk.BOTH, expand=True, pady=5)

        # Treeview для отображения активов
        columns = ('name', 'portfolio_pct', 'coupon_percent', 'asset_type', 'list_level', 'quantity', 'lot_value', 'avg_price', 'current_price', 'total_value', 'aci_value', 'last_update', 'purchase_date', 'currency')
        self.tree = tb.Treeview(table_frame, columns=columns, show='headings', height=20)

        style = tb.Style()
        style.configure('Assets.Treeview.Heading', font=('Arial', 8, 'bold'))

        # Настройка колонок
        self.tree.heading('name', text='Название бумаги')
        self.tree.heading('portfolio_pct', text='% портф.')
        self.tree.heading('coupon_percent', text='Ставка %')
        self.tree.heading('asset_type', text='Тип')
        self.tree.heading('list_level', text='Уровень')
        self.tree.heading('quantity', text='Кол-во')
        self.tree.heading('lot_value', text='Лот')
        self.tree.heading('avg_price', text='Средняя цена')
        self.tree.heading('current_price', text='Текущая цена')
        self.tree.heading('total_value', text='Стоимость')
        self.tree.heading('aci_value', text='НКД, ₽')
        self.tree.heading('last_update', text='Дата обновления')
        self.tree.heading('purchase_date', text='Дата покупки')
        self.tree.heading('currency', text='Валюта')

        self.tree.column('name', width=105)
        self.tree.column('portfolio_pct', width=60, anchor=tk.CENTER)
        self.tree.column('coupon_percent', width=80, anchor=tk.CENTER)
        self.tree.column('asset_type', width=60)
        self.tree.column('list_level', width=60, anchor=tk.CENTER)
        self.tree.column('quantity', width=60, anchor=tk.CENTER)
        self.tree.column('lot_value', width=65, anchor=tk.E)
        self.tree.column('avg_price', width=80, anchor=tk.E)
        self.tree.column('current_price', width=85, anchor=tk.E)
        self.tree.column('total_value', width=75, anchor=tk.E)
        self.tree.column('aci_value', width=70, anchor=tk.E)
        self.tree.column('last_update', width=95, anchor=tk.CENTER)
        self.tree.column('purchase_date', width=90, anchor=tk.CENTER)
        self.tree.column('currency', width=60, anchor=tk.CENTER)

        self.tree.configure(style='Assets.Treeview')

        # Подсветка сравнения текущей цены со средней ценой покупки.
        self.tree.tag_configure('cmp_up', background=ui_theme.ACCENT_SOFT,
                                foreground=ui_theme.ACCENT_STRONG)
        self.tree.tag_configure('cmp_down', background=ui_theme.DANGER_SOFT,
                                foreground=ui_theme.DANGER)
        # Кандидат на продажу: мягкая жёлтая заливка и тёмный текст.
        self.tree.tag_configure('drawdown_alert', background=ui_theme.WARNING_SOFT,
                                foreground='#92400e')
        # Заголовок группы (счёт/биржа) — как шапка таблицы.
        self.tree.tag_configure('group_header', background=ui_theme.SURFACE_2,
                                foreground=ui_theme.TEXT_2)

        # Скроллбар
        scrollbar = tb.Scrollbar(table_frame, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscroll=scrollbar.set)

        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        # Кнопки управления
        btn_frame = tb.Frame(self)
        btn_frame.pack(fill=tk.X, pady=5)

        tb.Button(btn_frame, text="Купить", command=self._buy_asset, bootstyle="success").pack(side=tk.LEFT, padx=2)
        tb.Button(btn_frame, text="Продать", command=self._sell_asset, bootstyle="warning").pack(side=tk.LEFT, padx=2)
        tb.Button(btn_frame, text="Купон/Дивиденд", command=self._credit, bootstyle="primary").pack(side=tk.LEFT, padx=2)
        tb.Button(btn_frame, text="Изменить", command=self._edit_asset, bootstyle="info").pack(side=tk.LEFT, padx=2)
        self._refresh_btn = tb.Button(btn_frame, text="Обновить цены", command=self._refresh_prices, bootstyle="info")
        self._refresh_btn.pack(side=tk.LEFT, padx=2)
        self.refresh_mode_var = tk.StringVar(value="Все цены")
        self._refresh_mode_combo = tb.Combobox(btn_frame, textvariable=self.refresh_mode_var,
                                               values=["Все цены", "Выделенные"],
                                               state="readonly", width=13)
        self._refresh_mode_combo.pack(side=tk.LEFT, padx=(0, 8))
        tb.Button(btn_frame, text="Сохранить срез", command=self._save_snapshot, bootstyle="primary").pack(side=tk.LEFT, padx=2)
        tb.Button(btn_frame, text="Перечитать", command=self.refresh, bootstyle="info").pack(side=tk.LEFT, padx=2)
        tb.Button(btn_frame, text="Удалить", command=self._remove_asset, bootstyle="danger").pack(side=tk.LEFT, padx=2)

        # Переключатель сравнения текущей цены со средней ценой покупки
        self.compare_avg_var = tk.BooleanVar(value=True)
        tb.Checkbutton(
            btn_frame, text=_drawdown_label(get_drawdown_settings()),
            variable=self.compare_avg_var, command=self.refresh,
        ).pack(side=tk.LEFT, padx=8)

        # Статус бар
        self.status_var = tk.StringVar(value="Готово")
        status_bar = tb.Label(self, textvariable=self.status_var, style='Muted.TLabel', anchor=tk.W)
        status_bar.pack(fill=tk.X, side=tk.BOTTOM)

        # Привязываем двойной клик
        self.tree.bind('<Double-1>', lambda e: self._sell_asset())
        # Клик по активу при включённом поиске — сбросить фильтр и перейти к активу
        self.tree.bind('<ButtonRelease-1>', self._on_tree_click)
        # Контекстное меню доступно только для строк с реальным активом
        self.tree.bind('<Button-3>', self._on_tree_right_click)

        # Набор текста — живой фильтр. Вешаем на окно приложения, а не только
        # на таблицу: фильтр срабатывает и когда фокус остался на кнопке меню.
        self._toplevel = self.winfo_toplevel()
        self._top_key_bindid = self._toplevel.bind('<Key>', self._on_tree_key, add='+')

        # Плавающая подсказка с набираемым текстом (правый верхний угол таблицы)
        self._search_hint = tk.Label(
            table_frame, text="", font=('Arial', 9),
            bg=ui_theme.WARNING_SOFT, fg=ui_theme.TEXT,
            relief='solid', borderwidth=1, padx=8, pady=2,
        )
        self.search_var.trace_add("write", lambda *_: self._on_search_changed())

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

    _FUNC_TAGS = ('cmp_up', 'cmp_down', 'drawdown_alert', 'group_header', 'zebra_odd', 'zebra_even', 'colored')

    def _extract_asset_id(self, item):
        """Достать числовой ID актива из тэгов строки, пропуская служебные тэги."""
        for t in item.get('tags') or ():
            if t in self._FUNC_TAGS:
                continue
            try:
                return int(t)
            except (ValueError, TypeError):
                continue
        return None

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

    @staticmethod
    def _moex_url(asset):
        """Построить ссылку на страницу инструмента на сайте MOEX."""
        ticker = str(asset["ticker"] or "").strip()
        isin = asset["isin"] if "isin" in asset.keys() else None
        code = str(isin or ticker).strip()
        if not code:
            return None
        return "https://www.moex.com/ru/issue.aspx?code=" + quote(code, safe="")

    def _copy_asset_text(self, text):
        """Скопировать текст актива в буфер обмена."""
        try:
            self.clipboard_clear()
            self.clipboard_append(str(text))
        except tk.TclError:
            pass

    def _open_asset_on_moex(self, asset):
        """Открыть страницу актива на сайте MOEX."""
        url = self._moex_url(asset)
        if not url:
            messagebox.showwarning("Внимание", "Не удалось определить код инструмента")
            return
        webbrowser.open(url)

    def _on_tree_right_click(self, event):
        """Показать контекстное меню для строки под курсором."""
        item_id = self.tree.identify_row(event.y)
        if not item_id:
            return
        item = self.tree.item(item_id)
        asset_id = self._extract_asset_id(item)
        if not asset_id:
            return  # заголовок группы или служебная строка

        # Правый клик должен работать с строкой под курсором,
        # даже если раньше была выбрана другая строка.
        self.tree.selection_set(item_id)
        self.tree.focus(item_id)
        asset = get_asset(asset_id)
        if not asset:
            return

        menu = tk.Menu(self.tree, tearoff=0)
        menu.add_command(
            label="Копировать название",
            command=lambda: self._copy_asset_text(asset["name"] or ""),
        )
        menu.add_command(
            label="Копировать тикер",
            command=lambda: self._copy_asset_text(asset["ticker"]),
        )
        menu.add_command(
            label="Открыть на MOEX",
            command=lambda: self._open_asset_on_moex(asset),
        )
        # Сохраняем ссылку, чтобы меню не удалялось сборщиком мусора.
        self._context_menu = menu
        menu.post(event.x_root, event.y_root)

    def _on_tree_click(self, event):
        """Клик по активу при включённом поиске: сбросить фильтр и перейти к активу."""
        # Клик по таблице — фокус клавиатуры должен быть на ней,
        # иначе последующий набор текста не запустит фильтр
        try:
            self.tree.focus_set()
        except tk.TclError:
            pass
        if not self.search_var.get().strip():
            return
        item_id = self.tree.identify_row(event.y)
        if not item_id:
            return
        asset_id = self._extract_asset_id(self.tree.item(item_id))
        if not asset_id:
            return  # заголовок группы или служебная строка
        self.search_var.set("")  # сбрасывает фильтр (trace -> refresh)
        self._focus_asset_row(asset_id)

    def _on_search_return(self, event=None):
        """Enter в поле поиска — выделить первое совпадение в таблице."""
        for item_id in self.tree.get_children():
            asset_id = self._extract_asset_id(self.tree.item(item_id))
            if asset_id:
                self._focus_asset_row(asset_id)
                break

    def _focus_asset_row(self, asset_id):
        """Выделить строку актива и прокрутить таблицу к ней."""
        for item_id in self.tree.get_children():
            if self._extract_asset_id(self.tree.item(item_id)) == asset_id:
                self.tree.selection_set(item_id)
                self.tree.focus(item_id)
                self.tree.see(item_id)
                break

    def _on_search_changed(self):
        """Изменение запроса: показать/скрыть подсказку и обновить таблицу."""
        try:
            text = self.search_var.get()
            if text:
                self._search_hint.config(text=f"Поиск: {text}   Esc — сброс")
                self._search_hint.place(in_=self.tree, relx=1.0, x=-16, y=3, anchor='ne')
                self._search_hint.lift()
            else:
                self._search_hint.place_forget()
        except tk.TclError:
            return  # виджет уже удалён
        self.refresh()

    # Виджеты, где клавиатура нужна для ввода — фильтр там не перехватываем
    _EDITABLE_CLASSES = {'Entry', 'TEntry', 'TCombobox', 'Combobox', 'Text',
                         'Spinbox', 'TSpinbox', 'Listbox', 'TSpinbox'}

    # Запасное сопоставление кириллических keysym -> символ (если event.char пуст)
    _CYR_SUFFIX = {
        'a': 'а', 'be': 'б', 've': 'в', 'ghe': 'г', 'de': 'д', 'ie': 'е',
        'io': 'ё', 'zhe': 'ж', 'ze': 'з', 'i': 'и', 'short_i': 'й', 'ka': 'к',
        'el': 'л', 'em': 'м', 'en': 'н', 'o': 'о', 'pe': 'п', 'er': 'р',
        'es': 'с', 'te': 'т', 'u': 'у', 'ef': 'ф', 'ha': 'х', 'tse': 'ц',
        'che': 'ч', 'sha': 'ш', 'shcha': 'щ', 'hardsign': 'ъ', 'yeru': 'ы',
        'softsign': 'ь', 'e': 'э', 'yu': 'ю', 'ya': 'я',
    }

    def _on_tree_key(self, event):
        """Набор текста: живой фильтр; BackSpace — стереть; Esc — сброс.

        Enter выделяет первое совпадение. Стрелки, PgUp/PgDn и Ctrl-комбинации
        не перехватываются — обычная навигация сохраняется.
        Биндинг висит на окне приложения: событие приходит к виджету в фокусе,
        поэтому поля ввода (счётчики, комбобоксы) пропускаем.
        """
        if event.state & 0x0004:  # только Ctrl (Alt может «залипать» после Alt+Tab)
            return None
        widget = event.widget
        if widget is not self.tree:
            try:
                if widget.winfo_class() in self._EDITABLE_CLASSES:
                    return None
            except tk.TclError:
                return None
        keysym = event.keysym or ''
        if keysym == 'Escape':
            if self.search_var.get():
                self.search_var.set("")
                return 'break'
            return None
        if keysym == 'Return':
            if self.search_var.get():
                self._on_search_return()
                return 'break'
            return None
        if keysym == 'BackSpace':
            cur = self.search_var.get()
            if cur:
                self.search_var.set(cur[:-1])
                return 'break'
            return None
        char = event.char or ''
        if not char and keysym.startswith('Cyrillic_'):
            # Запасной путь: Tk иногда отдаёт пустой %A при русской раскладке
            name = keysym.split('_', 1)[1]
            low = self._CYR_SUFFIX.get(name) or self._CYR_SUFFIX.get(name.lower())
            if low:
                char = low.upper() if name[:1].isupper() else low
        if len(char) == 1 and char.isprintable():
            self.search_var.set(self.search_var.get() + char)
            return 'break'
        return None

    def _refresh_prices(self):
        """Асинхронное обновление цен в фоновом потоке."""
        if self._refresh_in_progress:
            return

        if self.refresh_mode_var.get() == "Выделенные":
            assets = []
            for item_id in self.tree.selection():
                asset_id = self._extract_asset_id(self.tree.item(item_id))
                if asset_id:
                    asset = get_asset(asset_id)
                    if asset:
                        assets.append(asset)
            if not assets:
                messagebox.showwarning("Внимание", "Выберите актив(ы) для обновления цен")
                return
        else:
            assets = get_all_assets(self.current_broker_id)
            if not assets:
                messagebox.showinfo("Информация", "Нет активов для обновления цен")
                return

        self._pending_selection = {
            aid for aid in (
                self._extract_asset_id(self.tree.item(item_id))
                for item_id in self.tree.selection()
            ) if aid
        }

        # Сохраняем старые цены для сравнения после записи нового значения.
        old_prices = {
            asset["id"]: asset["current_price"] or 0.0
            for asset in assets
        }

        self._refresh_in_progress = True
        self._refresh_queue = queue.Queue()
        self._refresh_cancel.clear()

        if self._refresh_btn:
            self._refresh_btn.config(state=tk.DISABLED)
        self.status_var.set("Подготовка обновления...")

        threading.Thread(
            target=self._refresh_worker,
            args=(assets, old_prices),
            daemon=True,
        ).start()

        self._poll_refresh_queue()

    def _poll_refresh_queue(self):
        """Опрос очереди обновлений в главном потоке (tkinter-safe)."""
        if not self.winfo_exists():
            self._refresh_in_progress = False
            return

        msgs = []
        while True:
            try:
                msg = self._refresh_queue.get_nowait()
                msgs.append(msg)
            except queue.Empty:
                break

        for msg in msgs:
            kind = msg[0] if isinstance(msg, (list, tuple)) and len(msg) >= 1 else None

            if kind == "status":
                self.status_var.set(msg[1])
            elif kind == "nointernet":
                self.status_var.set("Нет интернета. Используются сохранённые цены.")
                self.refresh()
                self._restore_selection()
                self._refresh_in_progress = False
                if self._refresh_btn:
                    self._refresh_btn.config(state=tk.NORMAL)
                messagebox.showwarning("Нет интернета",
                    "Подключение к интернету отсутствует. Будут показаны последние сохранённые цены.")
                return
            elif kind == "done":
                success, not_found, failed, skipped, auto_disabled, failed_names, not_found_names = (
                    msg[1], msg[2], msg[3], msg[4], msg[5], msg[6], msg[7])
                self.refresh()
                self._restore_selection()
                self._refresh_in_progress = False
                if self._refresh_btn:
                    self._refresh_btn.config(state=tk.NORMAL)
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
                messagebox.showinfo("Результат", result_msg)
                return

        self.after(100, self._poll_refresh_queue)

    def _restore_selection(self):
        """Восстановить выделение строк таблицы после пересборки."""
        if not self._pending_selection:
            return
        try:
            for item_id in self.tree.get_children():
                asset_id = self._extract_asset_id(self.tree.item(item_id))
                if asset_id in self._pending_selection:
                    self.tree.selection_add(item_id)
        except Exception:
            pass

    @staticmethod
    def _asset_label(asset):
        """Подпись актива для списков результатов: «TICKER (Название)»."""
        ticker = asset["ticker"]
        name = asset["name"] if "name" in asset.keys() else None
        return f"{ticker} ({name})" if name else str(ticker)

    def _refresh_worker(self, assets, old_prices=None):
        """Фоновый поток: fetch + update_db (без tkinter-вызовов)."""
        old_prices = old_prices or {}
        total = len(assets)
        success = failed = not_found = skipped = auto_disabled = 0
        failed_names = []
        not_found_names = []
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        try:
            if not is_connected():
                self._refresh_queue.put(("nointernet",))
                return
        except Exception:
            self._refresh_queue.put(("nointernet",))
            return

        disabled_set = get_disabled_tickers()

        for i, asset in enumerate(assets, 1):
            if self._refresh_cancel.is_set():
                self._refresh_queue.put(("cancel",))
                return

            asset_id = asset["id"]
            ticker = asset["ticker"]
            asset_type = asset["asset_type"]

            # Тикеры с флагом «Выкл» не запрашиваем (например, погашенные облигации)
            if ticker in disabled_set:
                skipped += 1
                self._refresh_queue.put(("status",
                    f"Обновление... {i} из {total} — {ticker}: пропущен (выкл)"))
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
                        ll = static_data.get("list_level")
                        cp = static_data.get("coupon_percent")
                        aci = static_data.get("aci")
                        update_asset_price(asset_id, price, now,
                                         face_value=fv, lot_size=ls, lot_value=lv,
                                         list_level=ll, coupon_percent=cp, aci=aci)
                    else:
                        update_asset_price(asset_id, price, now)
                    success += 1
                    # Изменяем только общий словарь; таблица перерисуется
                    # в главном потоке после завершения обновления.
                    direction = self._calculate_price_direction(
                        old_prices.get(asset_id), price
                    )
                    self._set_price_direction(asset_id, direction)
                    _msg = f"{ticker}: {price:.2f} ✓"
                elif error == "network":
                    failed += 1
                    failed_names.append(self._asset_label(asset))
                    _msg = f"{ticker}: нет связи с биржей"
                elif error == "not_found":
                    not_found += 1
                    not_found_names.append(self._asset_label(asset))
                    # Бумага снята с торгов — исключаем из дальнейших обновлений
                    set_ticker_disabled(ticker, True)
                    auto_disabled += 1
                    _msg = f"{ticker}: не найдено на бирже — выключен"
                else:
                    failed += 1
                    failed_names.append(self._asset_label(asset))
                    _msg = f"{ticker}: ошибка - неизвестный тип актива"

            except Exception as e:
                failed += 1
                failed_names.append(self._asset_label(asset))
                _msg = f"{ticker}: ошибка - {str(e)}"

            self._refresh_queue.put(("status",
                f"Обновление... {i} из {total} — {_msg}"))

        self._refresh_queue.put(
            ("done", success, not_found, failed, skipped, auto_disabled,
             failed_names, not_found_names))

    def _is_price_stale(self, last_update_str):
        """
        Проверить, устарела ли цена.
        Цена считается устаревшей, если ей больше 1 дня или её нет вообще.
        """
        if not last_update_str:
            return True
        
        try:
            last_dt = datetime.strptime(last_update_str, "%Y-%m-%d %H:%M:%S")
            now = datetime.now()
            diff = now - last_dt
            # Если прошло больше 1 дня — считаем устаревшей
            return diff.total_seconds() > 86400
        except (ValueError, TypeError):
            return True

    def _is_drawdown_alert(self, asset, avg, curr, currency, rates):
        """Проверить лимиты просадки: срабатывание любого включённого (>0) критерия.

        Акции/ETF: падение % от цены покупки ИЛИ падение ₽ за одну бумагу
        (в валюте цены, переведённой в рубли). Облигации: те же два ИЛИ
        критическая цена — текущая цена (% номинала) ≤ заданной.
        """
        dd = self._dd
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

    def refresh(self):
        """Обновление таблицы."""
        self._dd = get_drawdown_settings()
        try:
            children = self.tree.tk.call(self.tree._w, "children", "")
        except Exception:
            return  # виджет уже удалён
        # Очистка
        for item in children:
            self.tree.delete(item)

        # Загрузка данных.
        # При активном поиске — всегда по всем счетам (без учёта фильтра слева),
        # совпадение по вхождению подстроки в название или тикер.
        search_text = self.search_var.get().strip().lower()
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

        if not assets:
            self.status_var.set("Ничего не найдено" if search_text else "Нет активов")
            return

        # Получаем курсы валют
        rates = get_exchange_rates()
        price_directions = self._get_price_directions()

        # Группировка по брокерам
        grouped = {}
        for asset in assets:
            bid = asset["broker_id"]
            if bid not in grouped:
                grouped[bid] = []
            grouped[bid].append(asset)

        # Отображение с группировкой (сортировка: None/0 в начало, потом по ID)
        def sort_key(x):
            if x is None or x == 0:
                return ""
            return str(x)
        
        sorted_broker_ids = sorted(grouped.keys(), key=sort_key)
        
        _TYPE_ORDER = {"etf": 0, "акция": 1, "облигация": 2}

        for broker_id in sorted_broker_ids:
            broker_assets = grouped[broker_id]
            broker_assets = sorted(
                broker_assets,
                key=lambda a: (
                    _TYPE_ORDER.get(a["asset_type"], 99),
                    (a["name"] or a["ticker"] or "").lower()
                )
            )
            broker_name = self._get_account_name(broker_id)

            # Баланс счёта в рублях — для расчёта % портфеля (активы + кэш по счету)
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

            # Первый проход: считаем total_rub каждого актива и собираем поля отображения
            rendered = []
            group_assets_total = 0.0
            for asset in broker_assets:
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

                # Название бумаги
                name = asset["name"] or "—"

                # Текущая цена и дата обновления
                current_price = asset["current_price"] or 0
                last_update = asset["last_update"]

                # Проверяем актуальность цены
                is_stale = self._is_price_stale(last_update)

                if current_price > 0:
                    price_str = f"{current_price:.2f}"
                    update_display = last_update[:10] if last_update else "never"
                    if is_stale:
                        update_display += " [старая]"
                else:
                    price_str = "нет данных"
                    update_display = "never"

                # Стрелка показывается только рядом с реальной текущей ценой.
                direction = price_directions.get(asset["id"])
                if current_price > 0 and direction:
                    price_str = f"{price_str} {direction}"

                # Уровень листинга
                list_level = asset["list_level"]
                list_level_display = str(list_level) if list_level is not None else "—"

                # Лот: для облигаций — стоимость (номинал × размер), для акций/ETF — размер лота (штук)
                if asset["asset_type"] == "облигация":
                    lot_value = asset["lot_value"] or 1000
                    lot_display = f"{lot_value:.2f}" if lot_value > 0 else "—"
                else:
                    lot_size = asset["lot_size"]
                    lot_display = str(lot_size) if lot_size is not None else "—"

                # Купонная ставка
                cp = asset["coupon_percent"]
                coupon_display = f"{cp:.2f}" if cp is not None else "—"

                # НКД: сумма = НКД на одну бумагу × количество.
                # MOEX ISS отдаёт НКД в рублях (валюта торгов рынка облигаций)
                # даже для облигаций с долларовым/евро номиналом — без конвертации.
                aci = asset["aci_value"] if "aci_value" in asset.keys() else None
                if asset["asset_type"] == "облигация" and aci:
                    aci_str = f"{aci * asset['quantity']:.2f}"
                else:
                    aci_str = "—"

                # Сравнение текущей цены со средней ценой покупки (доходность после покупки).
                # Цены в одном масштабе (валюта бумаги; облигации — % от номинала),
                # поэтому сравниваем напрямую. Зелёный — выросла, красный — упала.
                # Кандидат на продажу — срабатывание любого включённого лимита просадки.
                cmp_tag = ()
                if self.compare_avg_var.get():
                    avg = asset["avg_price"] or 0
                    curr = asset["current_price"] or 0
                    if avg > 0 and curr > 0:
                        diff_pct = (curr - avg) / avg * 100.0
                        # 1) Кандидат на продажу — срабатывание лимита просадки
                        if self._is_drawdown_alert(asset, avg, curr, currency, rates):
                            cmp_tag = ('drawdown_alert',)
                        # 2) Обычная подсветка роста/падения
                        elif diff_pct > 1.0:
                            cmp_tag = ('cmp_up',)
                        elif diff_pct < -1.0:
                            cmp_tag = ('cmp_down',)

                rendered.append({
                    "id": asset["id"],
                    "name": name,
                    "total_rub": total_rub,
                    "coupon_display": coupon_display,
                    "display_type": display_type,
                    "list_level_display": list_level_display,
                    "quantity": asset["quantity"],
                    "lot_display": lot_display,
                    "avg_price_str": f"{asset['avg_price']:.2f}",
                    "price_str": price_str,
                    "total_str": f"{total_rub:.2f}",
                    "aci_str": aci_str,
                    "purchase_date": asset["purchase_date"],
                    "update_display": update_display,
                    "currency": currency,
                    "cmp_tag": cmp_tag,
                })
                group_assets_total += total_rub

            # Итого по портфелю счета = стоимость активов + кэш на счету
            portfolio_total = group_assets_total + balance_rub

            # Заголовок группы (счёт) с итогом по портфелю
            group_label = f"── {broker_name} ──" if broker_name != "—" else "── Не указан ──"
            if portfolio_total > 0:
                group_label += f"   Итого: {portfolio_total:.0f} ₽"
            self.tree.insert('', tk.END, values=group_label, tag='group_header')

            # Второй проход: вставка строк с % портфеля
            for r in rendered:
                if portfolio_total > 0:
                    pct = r["total_rub"] / portfolio_total * 100.0
                    pct_str = f"{pct:.1f}%"
                else:
                    pct_str = "—"
                self.tree.insert('', tk.END, values=(
                    r["name"],
                    pct_str,
                    r["coupon_display"],
                    r["display_type"],
                    r["list_level_display"],
                    r["quantity"],
                    r["lot_display"],
                    r["avg_price_str"],
                    r["price_str"],
                    r["total_str"],
                    r["aci_str"],
                    r["update_display"],
                    r["purchase_date"],
                    r["currency"]
                ), tags=(str(r["id"]),) + r["cmp_tag"])

        if search_text:
            self.status_var.set(f"Найдено: {len(assets)} из {total_all} (поиск по всем счетам)")
        else:
            self.status_var.set(f"Всего активов: {len(assets)}")
        apply_zebra(self.tree)
        reveal_row_colors(self.tree)

    def _edit_asset(self):
        """Открытие формы редактирования актива."""
        selected = self.tree.selection()
        if not selected:
            messagebox.showwarning("Внимание", "Выберите актив для редактирования")
            return

        item = self.tree.item(selected[0])
        values = item['values']
        asset_id = self._extract_asset_id(item)
        if not asset_id:
            messagebox.showerror("Ошибка", "Не удалось определить актив")
            return

        asset = get_asset(asset_id)
        if not asset:
            messagebox.showerror("Ошибка", "Актив не найден")
            return

        # Получаем список счетов
        accounts = get_all_accounts()
        account_options = {}
        for a in accounts:
            acct_num = a["account_number"] if "account_number" in a.keys() else ""
            if acct_num:
                display = f'{a["name"]} · {acct_num}'
            else:
                display = a["name"]
            account_options[display] = a["id"]

        dialog = tb.Toplevel(self.master)
        dialog.title(f"Редактировать {asset['ticker']}")
        _center_dialog(dialog, 400, 420)
        dialog.transient(self.master)
        dialog.grab_set()


        # Поля формы с предзаполленными данными
        row = 0
        entries = []

        # Название
        tb.Label(dialog, text="Название").grid(row=row, column=0, sticky=tk.W, padx=10, pady=5)
        name_val = asset["name"] if "name" in asset.keys() else ""
        name_var = tk.StringVar(value=name_val or "")
        e = tb.Entry(dialog, textvariable=name_var)
        e.grid(row=row, column=1, padx=10, pady=5)
        entries.append(e)
        row += 1

        # Код ценной бумаги
        tb.Label(dialog, text="Код ценной бумаги").grid(row=row, column=0, sticky=tk.W, padx=10, pady=5)
        var = tk.StringVar(value=asset["ticker"])
        e = tb.Entry(dialog, textvariable=var)
        e.grid(row=row, column=1, padx=10, pady=5)
        entries.append(e)
        row += 1

        # Тип
        tb.Label(dialog, text="Тип").grid(row=row, column=0, sticky=tk.W, padx=10, pady=5)
        type_var = tk.StringVar(value=asset["asset_type"])
        combo = tb.Combobox(dialog, textvariable=type_var, values=["акция", "облигация", "etf"], state="readonly")
        combo.grid(row=row, column=1, padx=10, pady=5)
        row += 1

        # Валюта
        tb.Label(dialog, text="Валюта").grid(row=row, column=0, sticky=tk.W, padx=10, pady=5)
        currency = self._get_currency_from_asset(asset)
        currencies = get_currencies()
        currency_codes = [c["code"] for c in currencies]
        currency_var = tk.StringVar(value=currency)
        currency_combo = tb.Combobox(dialog, textvariable=currency_var, values=currency_codes, state="readonly", width=28)
        currency_combo.grid(row=row, column=1, padx=10, pady=5)
        row += 1

        # Счёт
        tb.Label(dialog, text="Счёт").grid(row=row, column=0, sticky=tk.W, padx=10, pady=5)
        current_account_name = "Не указан"
        account_id_val = asset["broker_id"] if "broker_id" in asset.keys() else None
        if account_id_val:
            a = get_account(account_id_val)
            if a:
                acct_num = a["account_number"] if "account_number" in a.keys() else ""
                if acct_num:
                    current_account_name = f'{a["name"]} · {acct_num}'
                else:
                    current_account_name = a["name"]
        account_var = tk.StringVar(value=current_account_name)
        account_values = ["Не указан"] + list(account_options.keys())
        account_combo = tb.Combobox(dialog, textvariable=account_var, values=account_values, state="readonly")
        account_combo.grid(row=row, column=1, padx=10, pady=5)
        row += 1

        tb.Label(dialog, text="Количество").grid(row=row, column=0, sticky=tk.W, padx=10, pady=5)
        qty_var = tk.StringVar(value=str(asset["quantity"]))
        e = tb.Entry(dialog, textvariable=qty_var)
        e.grid(row=row, column=1, padx=10, pady=5)
        entries.append(e)
        row += 1

        tb.Label(dialog, text="Цена покупки").grid(row=row, column=0, sticky=tk.W, padx=10, pady=5)
        price_var = tk.StringVar(value=str(asset["avg_price"]))
        e = tb.Entry(dialog, textvariable=price_var)
        e.grid(row=row, column=1, padx=10, pady=5)
        entries.append(e)
        row += 1

        tb.Label(dialog, text="Дата покупки").grid(row=row, column=0, sticky=tk.W, padx=10, pady=5)
        purchase_date_display = asset["purchase_date"]
        initial_date = None
        if purchase_date_display:
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
                try:
                    initial_date = datetime.strptime(purchase_date_display, fmt).date()
                    break
                except (ValueError, TypeError):
                    continue
        if not initial_date and len(purchase_date_display) >= 10:
            try:
                initial_date = datetime.strptime(purchase_date_display[:10], "%Y-%m-%d").date()
            except (ValueError, TypeError):
                pass
        if not initial_date:
            initial_date = datetime.now().date()
        date_entry = create_date_entry(dialog, initial_date=initial_date, width=28)
        date_entry.grid(row=row, column=1, padx=10, pady=5)
        entries.append(date_entry)
        row += 1

        for entry in entries:
            if isinstance(entry, tb.Entry):
                _bind_entry_context_menu(entry)

        def on_save():
            try:
                ticker_new = var.get().strip()
                name = name_var.get().strip()
                asset_type = type_var.get()
                currency = currency_var.get()
                account_name = account_var.get()
                quantity = float(qty_var.get())
                price = float(price_var.get())
                purchase_date = date_entry.get_date()
                purchase_date = purchase_date.strftime("%Y-%m-%d")

                if not ticker_new or not name or quantity <= 0 or price <= 0:
                    messagebox.showerror("Ошибка", "Заполните все поля корректно (название обязательно)")
                    return

                # Определяем account_id
                account_id = None
                if account_name != "Не указан":
                    account_id = account_options.get(account_name)

                update_asset(asset_id, ticker_new, asset_type, quantity, price, purchase_date, broker_id=account_id, name=name, currency_code=currency)
                messagebox.showinfo("Успех", f"Актив {ticker_new} обновлён")
                dialog.destroy()
                self.refresh()
            except ValueError:
                messagebox.showerror("Ошибка", "Некорректный ввод чисел")

        btn_frame = tb.Frame(dialog)
        btn_frame.grid(row=row, column=0, columnspan=2, pady=10)

        tb.Button(btn_frame, text="Сохранить", command=on_save, bootstyle="success").pack(side=tk.LEFT, padx=5)
        tb.Button(btn_frame, text="Отмена", command=dialog.destroy, bootstyle="secondary").pack(side=tk.LEFT, padx=5)

    def _remove_asset(self):
        """Удаление актива."""
        selected = self.tree.selection()
        if not selected:
            messagebox.showwarning("Внимание", "Выберите актив для удаления")
            return

        item = self.tree.item(selected[0])
        asset_id = self._extract_asset_id(item)
        if not asset_id:
            messagebox.showerror("Ошибка", "Не удалось определить актив для удаления")
            return
        asset = get_asset(asset_id)
        ticker = asset["ticker"] if asset else "Неизвестно"

        if messagebox.askyesno("Подтверждение", f"Удалить актив {ticker}?"):
            remove_asset(asset_id)
            messagebox.showinfo("Успех", f"Актив {ticker} удалён")
            self.refresh()

    def _save_snapshot(self):
        """Сохранить срез портфеля."""
        from snapshot_guard import save_snapshot_full
        result = save_snapshot_full(self, self.status_var)
        if result is None:
            return  # отменено
        self.refresh()

    def _sell_asset(self):
        """Открытие формы продажи актива."""
        selected = self.tree.selection()
        if not selected:
            messagebox.showwarning("Внимание", "Выберите актив для продажи")
            return

        item = self.tree.item(selected[0])
        values = item['values']
        asset_id = self._extract_asset_id(item)
        if not asset_id:
            messagebox.showerror("Ошибка", "Не удалось определить актив для продажи")
            return
        asset = get_asset(asset_id)
        if not asset:
            messagebox.showerror("Ошибка", "Актив не найден")
            return
        ticker = asset["ticker"]
        currency = asset["currency_code"] or "RUB"
        asset_type = asset["asset_type"]
        quantity = asset["quantity"]
        avg_price = asset["avg_price"]
        account_id = asset["broker_id"]
        account_name = self._get_account_name(account_id) if account_id else "—"

        dialog = tb.Toplevel(self.master)
        dialog.title(f"Продать {ticker}")
        _center_dialog(dialog, 420, 400)
        dialog.transient(self.master)
        dialog.grab_set()


        # Информация
        info_frame = tb.Frame(dialog, padding=10)
        info_frame.pack(fill=tk.X)

        tb.Label(info_frame, text=f"Код: {ticker}").pack(anchor=tk.W)
        tb.Label(info_frame, text=f"Название: {values[0]}").pack(anchor=tk.W)
        tb.Label(info_frame, text=f"Количество: {quantity}").pack(anchor=tk.W)
        tb.Label(info_frame, text=f"Счёт: {account_name}").pack(anchor=tk.W)
        tb.Label(info_frame, text=f"Валюта: {currency}").pack(anchor=tk.W)
        tb.Label(info_frame, text=f"Средняя цена: {avg_price:.2f}").pack(anchor=tk.W)

        # Получаем курсы для расчёта стоимости в рублях
        rates = get_exchange_rates()
        current_price = asset["current_price"] or avg_price
        ls = asset["lot_size"] if asset["lot_size"] and asset["lot_size"] > 0 else 1
        if asset_type == "облигация":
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
        tb.Label(info_frame, text=f"Стоимость: {total_rub:.2f} ₽").pack(anchor=tk.W)

        # Цена продажи
        tb.Label(dialog, text="Цена продажи:").pack(pady=(10, 0))
        sell_price_var = tk.StringVar()
        sell_price_entry = tb.Entry(dialog, textvariable=sell_price_var)
        sell_price_entry.pack(pady=5)
        _bind_entry_context_menu(sell_price_entry)
        _bind_comma_to_dot(sell_price_entry)

        # Дата продажи
        tb.Label(dialog, text="Дата продажи:").pack()
        sell_date_entry = create_date_entry(dialog, initial_date=datetime.now().date())
        sell_date_entry.pack(pady=5)

        # Количество и кнопка "Все"
        tb.Label(dialog, text="Количество:").pack(pady=(5, 0))
        sell_qty_frame = tb.Frame(dialog)
        sell_qty_frame.pack(pady=5, fill=tk.X, padx=10)

        sell_qty_var = tk.StringVar()
        sell_qty_entry = tb.Entry(sell_qty_frame, textvariable=sell_qty_var)
        sell_qty_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 5))
        _bind_entry_context_menu(sell_qty_entry)

        sell_all_btn = tb.Button(sell_qty_frame, text="Все", width=8)
        sell_all_btn.pack(side=tk.RIGHT)

        def on_sell_all():
            sell_qty_var.set(str(quantity))

        sell_all_btn.config(command=on_sell_all)

        def on_sell():
            try:
                sell_price = float(sell_price_var.get().replace(',', '.'))
                sell_date = sell_date_entry.get_date().strftime("%Y-%m-%d")

                qty_text = sell_qty_var.get().strip()
                if not qty_text:
                    messagebox.showerror("Ошибка", "Введите количество для продажи")
                    return
                sold_qty = float(qty_text)
                if sold_qty <= 0:
                    messagebox.showerror("Ошибка", "Количество должно быть больше 0")
                    return
                if sold_qty > quantity + 0.0001:
                    messagebox.showerror("Ошибка", f"Недостаточно: доступно {quantity}")
                    return

                result, success, msg = sell_asset(asset_id, sell_price, sell_date, quantity=sold_qty)
                if success:
                    messagebox.showinfo("Успех", f"{msg}")
                    dialog.destroy()
                    self.refresh()
            except ValueError:
                messagebox.showerror("Ошибка", "Некорректный ввод")

        # Кнопки
        btn_frame = tb.Frame(dialog)
        btn_frame.pack(pady=10)

        tb.Button(btn_frame, text="Продать", command=on_sell, bootstyle="warning").pack(side=tk.LEFT, padx=5)
        tb.Button(btn_frame, text="Отмена", command=dialog.destroy, bootstyle="secondary").pack(side=tk.LEFT, padx=5)

    def _credit(self):
        """Зачисление купона или дивиденда по активу."""
        selected = self.tree.selection()
        if not selected:
            messagebox.showwarning("Внимание", "Выберите актив")
            return

        item = self.tree.item(selected[0])
        asset_id = self._extract_asset_id(item)
        if not asset_id:
            messagebox.showerror("Ошибка", "Не удалось определить актив")
            return
        asset = get_asset(asset_id)
        if not asset:
            messagebox.showerror("Ошибка", "Актив не найден")
            return

        account_id = asset["broker_id"]
        account_name = self._get_account_name(account_id) if account_id else None
        if not account_id:
            messagebox.showwarning("Внимание", "Сначала привяжите актив к счёту через форму редактирования")
            return

        account = get_account(account_id)
        ticker = asset["ticker"]
        name = asset["name"] if "name" in asset.keys() else ticker
        asset_type = asset["asset_type"]

        dialog = tb.Toplevel(self.master)
        dialog.title(f"Купон/Дивиденд: {ticker}")
        _center_dialog(dialog, 380, 430)
        dialog.transient(self.master)
        dialog.grab_set()


        # Информация об активе
        info_frame = tb.Frame(dialog, padding=10)
        info_frame.pack(fill=tk.X)

        tb.Label(info_frame, text=f"Актив: {ticker}").pack(anchor=tk.W)
        tb.Label(info_frame, text=f"Название: {name}").pack(anchor=tk.W)
        tb.Label(info_frame, text=f"Счёт: {account_name}").pack(anchor=tk.W)
        curr = asset["currency_code"] or (account["currency_code"] if "currency_code" in account.keys() else "RUB")
        tb.Label(info_frame, text=f"Валюта: {curr}").pack(anchor=tk.W)

        # Тип
        tb.Label(dialog, text="Тип").pack(pady=(10, 0))
        kind_var = tk.StringVar(value="купон" if asset_type == "облигация" else "дивиденд")
        tb.Combobox(dialog, textvariable=kind_var,
                      values=["купон", "дивиденд"],
                      state="readonly", width=28).pack(pady=5)

        # Сумма
        tb.Label(dialog, text="Сумма").pack()
        amount_var = tk.StringVar()
        amount_entry = tb.Entry(dialog, textvariable=amount_var)
        amount_entry.pack(pady=5)
        _bind_entry_context_menu(amount_entry)
        _bind_comma_to_dot(amount_entry)

        # Дата
        tb.Label(dialog, text="Дата").pack()
        date_entry = create_date_entry(dialog, initial_date=datetime.now().date(), width=28)
        date_entry.pack(pady=5)

        # Примечание
        tb.Label(dialog, text="Примечание").pack()
        notes_var = tk.StringVar()
        notes_entry = tb.Entry(dialog, textvariable=notes_var)
        notes_entry.pack(pady=5)
        _bind_entry_context_menu(notes_entry)

        def on_save():
            try:
                amount = float(amount_var.get().replace(',', '.'))
                if amount <= 0:
                    messagebox.showerror("Ошибка", "Сумма должна быть больше 0")
                    return
            except ValueError:
                messagebox.showerror("Ошибка", "Некорректная сумма")
                return

            tx_date = date_entry.get_date().strftime("%Y-%m-%d")
            notes = notes_var.get().strip()

            try:
                success, msg = credit_coupon_or_dividend(
                    account_id, amount, kind_var.get(), notes, ticker=ticker, tx_date=tx_date
                )
            except Exception as e:
                messagebox.showerror("Ошибка базы данных", f"Не удалось сохранить:\n{e}")
                return
            if success:
                messagebox.showinfo("Успех", msg)
                dialog.destroy()
                self.refresh()
            else:
                messagebox.showerror("Ошибка", msg)

        btn_frame = tb.Frame(dialog)
        btn_frame.pack(pady=10)
        tb.Button(btn_frame, text="Зачислить", command=on_save, bootstyle="primary").pack(side=tk.LEFT, padx=5)
        tb.Button(btn_frame, text="Отмена", command=dialog.destroy, bootstyle="secondary").pack(side=tk.LEFT, padx=5)

    def _buy_asset(self):
        """Открытие формы покупки нового или докупки существующего актива."""
        selected = self.tree.selection()
        account_var = tk.StringVar(value="Не указан")
        asset_var = tk.StringVar()  # "Новый" или "ticker · name"
        asset_id_var = tk.StringVar()  # asset_id при выборе существующего актива

        # Get account data
        accounts = get_all_accounts()
        account_options = {}
        for a in accounts:
            acct_num = a["account_number"] if "account_number" in a.keys() else ""
            display = f'{a["name"]} · {acct_num}' if acct_num else a["name"]
            account_options[display] = a["id"]
        account_values = ["Не указан"] + list(account_options.keys())

        dialog = tb.Toplevel(self.master)
        dialog.title("Купить актив")
        _center_dialog(dialog, 520, 380)
        dialog.transient(self.master)
        dialog.grab_set()

        # Account selector row
        acct_frame = tb.Frame(dialog, padding=10)
        acct_frame.pack(fill=tk.X)
        tb.Label(acct_frame, text="Счёт:").grid(row=0, column=0, sticky=tk.W, padx=(0, 5))
        account_combo = tb.Combobox(acct_frame, textvariable=account_var,
                                      values=account_values, state="readonly", width=35)
        account_combo.grid(row=0, column=1, sticky=tk.W)

        # Asset picker row (всегда виден)
        asset_picker_row = tb.Frame(dialog, padding=(10, 0))
        asset_picker_row.pack(fill=tk.X)
        tb.Label(asset_picker_row, text="Актив:").pack(anchor=tk.W)
        asset_combo = tb.Combobox(asset_picker_row, textvariable=asset_var,
                                    values=[], state="readonly", width=50)
        asset_combo.pack(fill=tk.X, pady=(2, 0))

        # Info fields frame (grid: label | value, label | value)
        info_frame = tb.Frame(dialog)
        info_frame.pack(fill=tk.X, padx=10, pady=5)

        info_fields = {}
        info_entries = {}
        labels_data = [
            ("Код:", 0, 0), ("Название:", 0, 2),
            ("Тип:", 1, 0), ("Валюта:", 1, 2),
        ]
        field_keys = ["ticker", "name", "asset_type", "currency"]
        for i, (label_text, row, col) in enumerate(labels_data):
            tb.Label(info_frame, text=label_text).grid(row=row, column=col, sticky=tk.W, padx=(0, 5), pady=3)
            v = tk.StringVar()
            e = tb.Entry(info_frame, textvariable=v, width=22)
            e.grid(row=row, column=col + 1, sticky=tk.EW, pady=3)
            info_fields[field_keys[i]] = v
            info_entries[field_keys[i]] = e

        info_frame.columnconfigure(1, weight=1)
        info_frame.columnconfigure(3, weight=1)

        # Listbox для подсказок тикеров (под полем «Код», изначально скрыт)
        suggestion_lb = tk.Listbox(info_frame, height=3,
                                   activestyle='dotbox', font=('Segoe UI', 9),
                                   exportselection=False)

        # Type combobox
        type_combo_var = tk.StringVar(value="акция")
        type_combo = tb.Combobox(info_frame, textvariable=type_combo_var,
                                   values=["акция", "облигация", "etf"], width=19, state="readonly")
        type_combo.grid(row=1, column=1, sticky=tk.EW, pady=3)

        # Currency combobox
        currencies = get_currencies()
        currency_codes = [c["code"] for c in currencies]
        currency_combo_var = tk.StringVar(value=currency_codes[0] if currency_codes else "RUB")
        currency_combo = tb.Combobox(info_frame, textvariable=currency_combo_var,
                                       values=currency_codes, width=19, state="readonly")
        currency_combo.grid(row=1, column=3, sticky=tk.EW, pady=3)

        # Balance label
        balance_label = tb.Label(dialog, text="Доступно: —")
        balance_label.pack(pady=(2, 2))

        # Input fields: quantity, price, lot, date
        input_frame = tb.Frame(dialog, padding=(10, 0))
        input_frame.pack(fill=tk.X)

        tb.Label(input_frame, text="Количество:").grid(row=0, column=0, sticky=tk.W, padx=(0, 5), pady=5)
        qty_var = tk.StringVar()
        qty_entry = tb.Entry(input_frame, textvariable=qty_var)
        qty_entry.grid(row=0, column=1, sticky=tk.EW, pady=5)

        tb.Label(input_frame, text="Цена:").grid(row=0, column=2, sticky=tk.W, padx=(10, 5), pady=5)
        price_var = tk.StringVar()
        price_entry = tb.Entry(input_frame, textvariable=price_var)
        price_entry.grid(row=0, column=3, sticky=tk.EW, pady=5)

        tb.Label(input_frame, text="Лотность:").grid(row=1, column=0, sticky=tk.W, padx=(0, 5), pady=5)
        lot_var = tk.StringVar()
        lot_entry = tb.Entry(input_frame, textvariable=lot_var)
        lot_entry.grid(row=1, column=1, sticky=tk.EW, pady=5)
        refresh_btn = tb.Button(input_frame, text="Обновить", command=lambda: None, bootstyle="info")
        refresh_btn.grid(row=1, column=3, sticky=tk.E, pady=5)

        tb.Label(input_frame, text="Дата покупки:").grid(row=2, column=0, sticky=tk.W, padx=(0, 5), pady=5)
        date_entry = create_date_entry(input_frame, initial_date=datetime.now().date())
        date_entry.grid(row=2, column=1, columnspan=3, sticky=tk.EW, pady=5)

        input_frame.columnconfigure(1, weight=1)
        input_frame.columnconfigure(3, weight=1)

        for w in [qty_entry, price_entry, lot_entry]:
            _bind_entry_context_menu(w)
        _bind_comma_to_dot(price_entry)

        # ---- Helpers ----
        def _set_fields_editable(edit: bool):
            """Включить/отключить поля ввода информации об активе."""
            info_entries["ticker"].config(state="normal" if edit else "disabled")
            info_entries["name"].config(state="normal" if edit else "disabled")
            type_combo.config(state="readonly" if edit else "disabled")
            currency_combo.config(state="readonly" if edit else "disabled")

        def _update_balance():
            name = account_var.get()
            if name == "Не указан":
                balance_label.config(text="Доступно: —")
                return
            acct_id = account_options.get(name)
            if acct_id:
                acc = get_account(acct_id)
                if acc:
                    bal = acc["balance"] if "balance" in acc.keys() else 0
                    curr = acc["currency_code"] if "currency_code" in acc.keys() else "RUB"
                    balance_label.config(text=f"Доступно: {bal:,.2f} {curr}")

        def _refresh_asset_list():
            """Обновить список активов для выбранного счёта. Первый элемент — «Новый»."""
            acct_name = account_var.get()
            if acct_name == "Не указан":
                all_assets = get_all_assets()
            else:
                acct_id = account_options.get(acct_name)
                all_assets = get_all_assets(broker_id=acct_id) if acct_id else []
            items = ["Новый"]
            for a in all_assets:
                a = dict(a)
                display = f'{a["name"] or ""} · {a["ticker"]}'
                items.append(display)
            asset_combo.config(values=items)
            asset_var.set("Новый")
            asset_id_var.set("")

        def _on_asset_select(*_):
            sel = asset_var.get()
            if sel == "Новый":
                _set_fields_editable(True)
                for k in info_fields:
                    info_fields[k].set("")
                type_combo_var.set("акция")
                currency_combo_var.set("RUB")
                asset_id_var.set("")
                lot_var.set("")
            else:
                _set_fields_editable(False)
                broker = None
                acct_name = account_var.get()
                if acct_name != "Не указан":
                    broker = account_options.get(acct_name)
                for a in get_all_assets(broker_id=broker):
                    a = dict(a)
                    display = f'{a["name"] or ""} · {a["ticker"]}'
                    if display == sel:
                        asset_id_var.set(str(a["id"]))
                        info_fields["ticker"].set(a["ticker"])
                        info_fields["name"].set(a["name"] or "")
                        info_fields["asset_type"].set(a["asset_type"])
                        info_fields["currency"].set(a["currency_code"] or "RUB")
                        type_combo_var.set(a["asset_type"])
                        currency_combo_var.set(a["currency_code"] or "RUB")
                        # Лотность из реестра
                        info = get_ticker_info(a["ticker"])
                        lot_var.set(str(info["lot_size"]) if info and info.get("lot_size") else "")
                        break

        _TYPE_UI_MAP = {'акция': 'акция', 'облигация': 'облигация', 'etf': 'etf'}

        def _on_ticker_autofill(*_):
            """Автоподстановка name / asset_type / currency / lot из реестра тикеров."""
            ticker = info_fields["ticker"].get().strip()
            if not ticker:
                return
            info = get_ticker_info(ticker)
            if not info:
                return
            # name — только если пусто
            if not info_fields["name"].get().strip():
                if info.get("name"):
                    info_fields["name"].set(info["name"])
            # asset_type — только если ещё не выбран
            if not type_combo_var.get():
                at = info.get("asset_type", '')
                if at in _TYPE_UI_MAP:
                    type_combo_var.set(at)
            # currency — только если ещё не выбран
            if not currency_combo_var.get():
                cur = info.get("currency", '')
                if cur:
                    currency_combo_var.set(cur)
            # lot_size — из реестра
            lot_size = info.get("lot_size")
            if lot_size:
                lot_var.set(str(lot_size))

        info_fields["ticker"].trace_add("write", _on_ticker_autofill)

        def _persist_ticker_registry():
            """Сохранить актуальные поля тикера в реестр (ticker_names)."""
            ticker = info_fields["ticker"].get().strip()
            if not ticker:
                return
            name = info_fields["name"].get().strip()
            asset_type = type_combo_var.get()
            currency = currency_combo_var.get()
            lot_val = lot_var.get().strip().replace(',', '.')
            try:
                lot_size = float(lot_val) if lot_val else 1
            except (ValueError, TypeError):
                lot_size = 1
            try:
                update_ticker_name(ticker, name, lot_size=lot_size,
                                   currency=currency, asset_type=asset_type)
            except Exception:
                pass

        def _on_refresh_moex():
            """Загрузить данные тикера с Мосбиржи: название, лотность, валюта, цена."""
            ticker = info_fields["ticker"].get().strip()
            asset_type = type_combo_var.get()
            if not ticker or not asset_type:
                messagebox.showwarning("Не выбрано", "Код и тип не выбраны")
                return
            if not is_connected():
                messagebox.showwarning("Нет интернета", "Нет подключения к интернету")
                return
            try:
                static = fetch_ticker_static(ticker)
                price, _ = fetch_price(ticker, asset_type)
            except Exception as e:
                messagebox.showerror("Ошибка", f"Не удалось получить данные:\n{e}")
                return
            if not static and price is None:
                messagebox.showwarning("Не найдено", f"Данные для {ticker} не найдены на бирже")
                return
            if static:
                shortname = static.get("shortname") or ""
                if shortname:
                    info_fields["name"].set(shortname)
                lot_size = static.get("lot_size")
                if lot_size:
                    lot_var.set(str(lot_size))
                cur = static.get("currency")
                if cur:
                    currency_combo_var.set(cur)
                at = static.get("asset_type")
                if at and at in _TYPE_UI_MAP:
                    type_combo_var.set(at)
                try:
                    update_ticker_from_moex(ticker, shortname, cur or '',
                                            lot_size or 1, at or '')
                except Exception:
                    pass
            if price is not None:
                price_var.set(str(price))
            messagebox.showinfo("Обновлено", f"Данные для {ticker} загружены с биржи")

        refresh_btn.config(command=_on_refresh_moex)

        # --- Тикер: подсказки из реестра (inline Listbox) ---
        _search_timer_ref = [None]
        _hide_timer_ref = [None]
        _last_results = [None]

        def _hide_suggestions():
            if _search_timer_ref[0] is not None:
                try:
                    dialog.after_cancel(_search_timer_ref[0])
                except Exception:
                    pass
                _search_timer_ref[0] = None
            if _hide_timer_ref[0] is not None:
                try:
                    dialog.after_cancel(_hide_timer_ref[0])
                except Exception:
                    pass
                _hide_timer_ref[0] = None
            suggestion_lb.place_forget()

        def _select_suggestion(event=None):
            if _hide_timer_ref[0] is not None:
                dialog.after_cancel(_hide_timer_ref[0])
                _hide_timer_ref[0] = None
            try:
                idx = suggestion_lb.curselection()[0]
            except IndexError:
                return
            results = _last_results[0]
            if results and idx < len(results):
                info = results[idx]
                info_fields["ticker"].set(info[0])
                if info[1]:
                    info_fields["name"].set(info[1])
                at = info[2]
                lot_sz = info[3]
                cur = info[4]
                if at and at in _TYPE_UI_MAP:
                    type_combo_var.set(at)
                if lot_sz:
                    lot_var.set(str(lot_sz))
                if cur:
                    currency_combo_var.set(cur)
            _hide_suggestions()

        def _on_listbox_press(event):
            if _hide_timer_ref[0] is not None:
                dialog.after_cancel(_hide_timer_ref[0])
                _hide_timer_ref[0] = None

        def _on_listbox_release(event):
            idx = suggestion_lb.nearest(event.y)
            if 0 <= idx < suggestion_lb.size():
                suggestion_lb.selection_clear(0, tk.END)
                suggestion_lb.selection_set(idx)
                _select_suggestion()

        def _show_suggestions(event=None):
            ticker_val = info_fields["ticker"].get().strip()
            if not ticker_val:
                _hide_suggestions()
                return
            if _search_timer_ref[0] is not None:
                try:
                    dialog.after_cancel(_search_timer_ref[0])
                except Exception:
                    pass
            _search_timer_ref[0] = dialog.after(250, lambda: _do_search(ticker_val))

        def _do_search(query):
            _search_timer_ref[0] = None
            results = search_ticker_names(query, limit=3)
            if not results:
                _hide_suggestions()
                return
            _last_results[0] = results

            suggestion_lb.delete(0, tk.END)
            for ticker, name, asset_type, lot_size, currency in results:
                display = f"{ticker} · {name}" if name else ticker
                suggestion_lb.insert(tk.END, display)

            info_frame.update_idletasks()
            entry = info_entries["ticker"]
            x = entry.winfo_x()
            y = entry.winfo_y() + entry.winfo_height()
            width = info_frame.winfo_width() - x
            suggestion_lb.place(x=x, y=y, width=width, bordermode=tk.OUTSIDE)
            suggestion_lb.lift()

            if suggestion_lb.size() > 0:
                suggestion_lb.selection_clear(0, tk.END)
                suggestion_lb.selection_set(0)

        def _on_entry_key(event):
            if not suggestion_lb.winfo_ismapped():
                return
            if event.keysym in ('Up', 'Down', 'Return', 'Escape'):
                if event.keysym == 'Up':
                    cur = suggestion_lb.curselection()
                    new_idx = max(0, (cur[0] - 1) if cur else 0)
                    suggestion_lb.selection_clear(0, tk.END)
                    suggestion_lb.selection_set(new_idx)
                    suggestion_lb.see(new_idx)
                elif event.keysym == 'Down':
                    cur = suggestion_lb.curselection()
                    new_idx = min(suggestion_lb.size() - 1, (cur[0] + 1) if cur else 0)
                    suggestion_lb.selection_clear(0, tk.END)
                    suggestion_lb.selection_set(new_idx)
                    suggestion_lb.see(new_idx)
                elif event.keysym == 'Return':
                    _select_suggestion()
                elif event.keysym == 'Escape':
                    _hide_suggestions()
                return 'break'

        def _on_entry_focusout(event=None):
            _hide_timer_ref[0] = dialog.after(250, _hide_suggestions)

        suggestion_lb.bind('<ButtonPress-1>', _on_listbox_press)
        suggestion_lb.bind('<ButtonRelease-1>', _on_listbox_release)
        info_entries["ticker"].bind('<KeyRelease>', _show_suggestions)
        info_entries["ticker"].bind('<Key>', _on_entry_key)
        info_entries["ticker"].bind('<FocusOut>', _on_entry_focusout)

        # ---- Initial state ----
        _refresh_asset_list()
        _update_balance()

        # Pre-select asset if a row was selected in the tree
        if selected:
            try:
                item = self.tree.item(selected[0])
                sel_asset_id = self._extract_asset_id(item)
                if sel_asset_id:
                    asset = get_asset(sel_asset_id)
                    if asset:
                        asset = dict(asset)
                        if asset["broker_id"]:
                            for an in account_values:
                                aid_check = account_options.get(an)
                                if aid_check == asset["broker_id"]:
                                    account_var.set(an)
                                    break
                        _refresh_asset_list()
                        display = f'{asset["name"] or ""} · {asset["ticker"]}'
                        asset_var.set(display)
                        _on_asset_select()
            except (ValueError, TypeError):
                pass

        # ---- Bindings ----
        account_var.trace_add("write", lambda *_: (_refresh_asset_list(), _update_balance()))
        asset_var.trace_add("write", _on_asset_select)

        # ---- Save handler ----
        def on_buy():
            try:
                qty = float(qty_var.get())
                price = float(price_var.get().replace(',', '.'))
                buy_date = date_entry.get_date().strftime("%Y-%m-%d")
            except ValueError:
                messagebox.showerror("Ошибка", "Некорректный ввод чисел")
                return

            try:
                lot_val = lot_var.get().strip().replace(',', '.')
                lot_size = float(lot_val) if lot_val else 1
            except (ValueError, TypeError):
                lot_size = 1

            acct_name = account_var.get()
            if not acct_name or acct_name == "Не указан":
                messagebox.showerror("Ошибка", "Выберите счёт")
                return

            if qty <= 0:
                messagebox.showerror("Ошибка", "Количество должно быть больше 0")
                return

            if price <= 0:
                messagebox.showerror("Ошибка", "Цена должна быть больше 0")
                return

            if asset_id_var.get():
                # Существующий актив — докупка
                aid = int(asset_id_var.get())
                account_id = account_options.get(acct_name)
                result, success, msg = buy_more_asset(aid, qty, price, buy_date, account_id=account_id, lot_size=lot_size)
                if success:
                    _persist_ticker_registry()
                    messagebox.showinfo("Успех",
                                        f"{result['ticker']}: докуплено.\n"
                                        f"Новое количество: {result['new_qty']:.2f}\n"
                                        f"Новая средняя цена: {result['new_avg_price']:.2f}\n"
                                        f"{msg}")
                    dialog.destroy()
                    self.refresh()
                else:
                    messagebox.showerror("Ошибка", msg)
            else:
                # Новый актив
                ticker = info_fields["ticker"].get().strip()
                name = info_fields["name"].get().strip()
                asset_type = type_combo_var.get()
                currency = currency_combo_var.get()
                account_id = account_options.get(acct_name)

                if not name:
                    messagebox.showerror("Ошибка", "Введите название")
                    return

                # Проверка дубликата тикера
                all_assets = get_all_assets()
                for a in all_assets:
                    a = dict(a)
                    if a["ticker"] == ticker:
                        r = messagebox.askyesnocancel(
                            "Дубликат тикера",
                            f"Актив с тикером {ticker} уже существует.\n"
                            "Переключиться на докупку?",
                            icon="warning"
                        )
                        if r is True:  # Yes — переключиться на докупку
                            if a["broker_id"]:
                                for an in account_values:
                                    aid_check = account_options.get(an)
                                    if aid_check == a["broker_id"]:
                                        account_var.set(an)
                                        break
                                _refresh_asset_list()
                            asset_id_var.set(str(a["id"]))
                            _set_fields_editable(False)
                            info_fields["ticker"].set(a["ticker"])
                            info_fields["name"].set(a["name"] or "")
                            info_fields["asset_type"].set(a["asset_type"])
                            info_fields["currency"].set(a["currency_code"] or "RUB")
                            type_combo_var.set(a["asset_type"])
                            currency_combo_var.set(a["currency_code"] or "RUB")
                        elif r is False:  # No — создать дубликат
                            break
                        else:
                            return  # Cancel
                        break

                # Для облигаций поле «Лотность» содержит номинал
                fv = lot_size if asset_type == "облигация" else None
                result, success, msg = add_asset(ticker, asset_type, qty, price, buy_date,
                                                  account_id=account_id, name=name, currency_code=currency,
                                                  lot_size=lot_size, face_value=fv)
                if success:
                    _persist_ticker_registry()
                    messagebox.showinfo("Успех", f"Актив {ticker} добавлен\n{msg}")
                else:
                    messagebox.showerror("Ошибка", msg)
                    return
                dialog.destroy()
                self.refresh()

        # ---- Buttons ----
        btn_frame = tb.Frame(dialog)
        btn_frame.pack(pady=10)
        tb.Button(btn_frame, text="Купить", command=on_buy, bootstyle="success").pack(side=tk.LEFT, padx=5)
        tb.Button(btn_frame, text="Отмена", command=dialog.destroy, bootstyle="secondary").pack(side=tk.LEFT, padx=5)
