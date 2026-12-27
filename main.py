import tkinter as tk
import ttkbootstrap as tb
import sys
import os
import subprocess
import zipfile
import glob
import shutil
from datetime import datetime
from database import get_all_accounts, set_db_path, get_db_path
from db_schema import init_schema
from app_config import get_db_path as config_db_path
from version import APP_NAME_RU, APP_VERSION
import ui_theme
from accounts_view import AccountsView
from assets_view import AssetsView
from transactions_view import TransactionsView

from analysis_view import AnalysisView
from settings_view import SettingsView
from cuts_view import CutsView

if getattr(sys, 'frozen', False):
    _APP_DIR = os.path.dirname(sys.executable)
else:
    _APP_DIR = os.path.dirname(os.path.abspath(__file__))


# Встроенный логотип: зелёно-синий квадрат с графиком роста.
# PNG в base64, чтобы иконка работала и в собранной версии без внешних файлов.
_LOGO_IMAGE_DATA = (
    "iVBORw0KGgoAAAANSUhEUgAAACQAAAAkCAYAAADhAJiYAAAC60lEQVR42s3YS2tTQRQH8LswgcZm5n6C+wXcFosSkArqIpuC4Dru3AhSEauIG5cWxdZHasWEFm2evWmaRytJkya2aWOipq2VSuV+ha6jcDwnmofcmzTv3IE/gWzyY86ZmcwIQp1hvDRiO/3wusycDxQx8hTEyDPMNIjhGcwLzEuMHcTQLGYOeOgN5i3wFQfGiZkHHlzAvMO8x7jAPPdcMd2/IxsvjtmEZofh3Jlx5ryniNEpEKNPoFsYvuzGeDE+4AE/mF/PKobR0fGGGNPENYcYfQy9xvCAjAlggjB085ZDNxgur2DCiJpwqMo0KAyXI5hVMJw9Xy1fP3qmEYYvrYHZvqBUVtOgMXzpAyYGxrErNoGWth4w3B8H091HstDNfaYTDPcnwPzKpQh6wXB/EpMCQU8Y7ksTSD8Y7ttEUI8wUmgVrOkMZhuzA9ZUFvMJkwcpuKGJ4b4tAvUGc1wsQr1xXPyFqI8qDPdmCNT9MkmhtYYgGtaNggrDvTsE6k3PSKHYvxLlYLJwqAHaVWG4N4ugHjewJb5dKpEatKfCcG+OQK1jpDD2STjUEoY+JwtHNaB9FYZ78iC0irEkYqX+oFgSyaYxlli+VKYKKPlNheGeLwRqHVNdLYhaTzeFoQamMlVBByoM83xFUBuY8gxVUZsnYqiBpeUsfve7FCnwWYVhnl0CtY6xrKdKM1P9Dn84nmmIKTewFMjVxTD3HoFax5R7hmamFnASRqtnajHMvY+gNjHlnqGZqV3WnWCY+4BA7WPKB6Ulnq3MUCcY5vpOIO19pllM+dSms0kKbnWEYa5DAql3YNr0KntNExitU7sdDHP9AIGut1rHgRSOlE7tfmKGZ5KKQHftbv256gTDXEdgum2XBbr46wHDFn+C4cLVv48QdPEfNGZ4Oq1Ur9L4CjFIDFtU4NTI5f9fQugVYlCYoRtT2i8g9AqhG0ylfPgKQRf/fvSMqkyNBl386a5N19tu7jO0tCurSWP8AUFEKPKR7WzCAAAAAElFTkSuQmCC"
)


def bootstrap_db():
    """Определить путь к БД при запуске."""
    cfg_path = config_db_path()
    if cfg_path and os.path.exists(cfg_path):
        set_db_path(cfg_path)
    else:
        default_path = os.path.join(_APP_DIR, "investments.db")
        set_db_path(default_path)
        from app_config import set_db_path as cfg_set
        cfg_set(default_path)


def on_close(root):
    """Обработчик закрытия окна — сохранить путь к БД."""
    from app_config import set_db_path as cfg_set
    cfg_set(get_db_path())
    _do_archive()
    root.destroy()


def _do_archive():
    """Создать архив БД и удалить лишние (по настройкам app_config.json)."""
    from app_config import get_archive_settings
    settings = get_archive_settings()
    if not settings.get("enabled"):
        return
    folder = settings.get("folder")
    count = settings.get("count", 3)
    if not folder:
        return
    db_path = get_db_path()
    if not os.path.exists(db_path):
        return
    os.makedirs(folder, exist_ok=True)
    ts = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    zip_path = os.path.join(folder, f"investments_{ts}.zip")
    try:
        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zf:
            zf.write(db_path, arcname=os.path.basename(db_path))
    except Exception:
        return
    archives = sorted(glob.glob(os.path.join(folder, "investments_*.zip")), key=os.path.getmtime)
    while len(archives) > count:
        try:
            os.remove(archives.pop(0))
        except OSError:
            break


class InvestmentApp:
    """Главное приложение для учёта инвестиций."""

    def __init__(self, root):
        self.root = root
        self.root.title(f"{APP_NAME_RU} {APP_VERSION}")
        self.root.geometry("1300x700")

        # Текущий выбранный счёт (0 = все)
        self.selected_account_id = tk.IntVar(value=0)

        # Направления изменения цен после ручного обновления.
        # Хранятся в главном окне, чтобы переживать пересоздание вкладок.
        self.price_directions = {}

        # Настройка стилей
        self.setup_styles()

        # Создание макета
        self.create_layout()

    def setup_styles(self):
        """Настройка стилей tb."""
        style = tb.Style()
        ui_theme.configure_styles(style)

        style.configure('Title.TLabel', font=('Arial', 16, 'bold'))
        style.configure('Menu.TLabel', font=('Arial', 12, 'bold'))

        # Серая шапка таблиц. Рамку не рисуем (relief=flat) — иначе её дублируют
        # сразу два элемента (border + padding) и линии получаются толстыми.
        style.configure('Treeview.Heading',
                        background=ui_theme.SURFACE_2,
                        foreground=ui_theme.TEXT_2,
                        relief='flat',
                        borderwidth=0,
                        font=('Segoe UI', 9, 'bold'))
        # Шапка не меняет цвет при наведении — остаётся спокойной.
        style.map('Treeview.Heading',
                  background=[('active', ui_theme.SURFACE_2)],
                  foreground=[('active', ui_theme.TEXT_2)])
        # Тонкие (1px) линии-разделители в шапке: снизу и между колонками.
        # Вертикальную линию делаем через image-элемент 1×1: штатные сепаратор-
        # элементы Tk всегда горизонтальны вне виджета Separator, а изображение,
        # растянутое по вертикали, даёт ровный 1px-разделитель нужного цвета.
        self._vline_img = tk.PhotoImage(width=1, height=1)
        self._vline_img.put("{" + ui_theme.BORDER + "}", (0, 0))
        style.element_create('Heading.vline', 'image', self._vline_img)
        style.layout('Treeview.Heading', [
            ('Treeheading.cell', {'sticky': 'nswe'}),
            ('Treeheading.border', {
                'sticky': 'nswe',
                'children': [('Treeheading.padding', {
                    'sticky': 'nswe',
                    'children': [
                        ('Treeheading.image', {'side': 'right', 'sticky': ''}),
                        ('Treeheading.text', {'sticky': 'we'}),
                    ]
                })]
            }),
            ('Separator.separator', {'side': 'bottom', 'sticky': 'ew'}),
            ('Heading.vline', {'side': 'right', 'sticky': 'ns'}),
        ])

        # Светлое тело таблиц с мягкой сеткой.
        style.configure('Treeview',
                        background=ui_theme.SURFACE,
                        fieldbackground=ui_theme.SURFACE,
                        foreground=ui_theme.TEXT,
                        bordercolor=ui_theme.BORDER,
                        rowheight=26, font=ui_theme.FONT)

    def create_layout(self):
        """Создание макета окна."""
        main_frame = tb.Frame(self.root, style='App.TFrame')
        main_frame.pack(fill=tk.BOTH, expand=True)

        # Тёмное боковое меню с логотипом и всеми существующими разделами.
        left_menu = tb.Frame(main_frame, width=236, padding=18, style='Sidebar.TFrame')
        left_menu.pack(side=tk.LEFT, fill=tk.BOTH)

        logo_frame = tb.Frame(left_menu, style='Sidebar.TFrame')
        logo_frame.pack(fill=tk.X, pady=(0, 24))

        self.logo_image = tk.PhotoImage(data=_LOGO_IMAGE_DATA)
        logo_icon = tb.Label(logo_frame, image=self.logo_image, style='Sidebar.TLabel')
        logo_icon.pack(side=tk.LEFT, padx=(0, 10))

        logo_text = tb.Frame(logo_frame, style='Sidebar.TFrame')
        logo_text.pack(side=tk.LEFT, fill=tk.X, expand=True)

        title_label = tb.Label(logo_text, text=APP_NAME_RU, style='SidebarTitle.TLabel')
        title_label.pack(anchor=tk.W)

        subtitle_label = tb.Label(logo_text, text="учёт инвестиций",
                                   style='SidebarSubtitle.TLabel')
        subtitle_label.pack(anchor=tk.W, pady=(2, 0))

        section_label = tb.Label(left_menu, text="РАЗДЕЛЫ", style='SidebarSection.TLabel')
        section_label.pack(anchor=tk.W, pady=(0, 8))

        self.menu_buttons = []
        menu_items = [
            ("Счета", self.show_accounts),
            ("Активы", self.show_assets),
            ("Транзакции", self.show_transactions),
            ("Срезы", self.show_cuts),
            ("Анализ", self.show_analysis),
            ("Настройки", self.show_settings),
        ]
        self.menu_titles = [text for text, _ in menu_items]

        self.menu_indicators = []
        for text, command in menu_items:
            row = tb.Frame(left_menu, style='Sidebar.TFrame')
            row.pack(fill=tk.X, pady=2)
            indicator = tk.Frame(row, width=3, bg=ui_theme.SIDEBAR)
            indicator.pack(side=tk.LEFT, fill=tk.Y, padx=(0, 8))
            btn = tb.Button(row, text=text, command=command, style='Nav.TButton')
            btn.pack(side=tk.LEFT, fill=tk.X, expand=True)
            self.menu_buttons.append(btn)
            self.menu_indicators.append(indicator)

        # Правая часть: верхняя панель и рабочая область.
        main_area = tb.Frame(main_frame, style='App.TFrame')
        main_area.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        topbar = tb.Frame(main_area, height=64, style='Topbar.TFrame')
        topbar.pack(fill=tk.X)
        topbar.pack_propagate(False)
        topbar.rowconfigure(0, weight=1)
        topbar.columnconfigure(0, weight=1)

        self.page_title_var = tk.StringVar(value="Счета")
        page_title = tb.Label(topbar, textvariable=self.page_title_var,
                              style='PageTitle.TLabel')
        page_title.grid(row=0, column=0, sticky='w', padx=24)

        account_frame = tb.Frame(topbar, style='Topbar.TFrame')
        account_frame.grid(row=0, column=1, sticky='e', padx=20)
        tb.Label(account_frame, text="Счёт", style='TopbarMuted.TLabel').pack(
            side=tk.LEFT, padx=(0, 8)
        )

        self.account_combo_var = tk.StringVar(value="Все")
        self.account_combo = tb.Combobox(account_frame, textvariable=self.account_combo_var,
                                          state="readonly", width=24)
        self.account_combo.pack(side=tk.LEFT)
        self.account_combo.bind('<<ComboboxSelected>>', self._on_account_change)
        self._update_account_combo()

        self.content_frame = tb.Frame(main_area, style='App.TFrame', padding=18)
        self.content_frame.pack(fill=tk.BOTH, expand=True)

        # Показываем счета по умолчанию.
        self.show_accounts()

    def _update_account_combo(self):
        """Обновить список счетов в combobox."""
        accounts = get_all_accounts()
        values = ["Все"]
        for a in accounts:
            acct_num = a["account_number"] if "account_number" in a.keys() else ""
            if acct_num:
                values.append(f'{a["name"]} · {acct_num}')
            else:
                values.append(a["name"])
        self.account_combo['values'] = values

    def _on_account_change(self, event=None):
        """Обработчик смены счёта."""
        selected = self.account_combo_var.get()
        if selected == "Все":
            self.selected_account_id.set(0)
        else:
            accounts = get_all_accounts()
            for a in accounts:
                acct_num = a["account_number"] if "account_number" in a.keys() else ""
                if acct_num:
                    display = f'{a["name"]} · {acct_num}'
                else:
                    display = a["name"]
                if display == selected:
                    self.selected_account_id.set(a["id"])
                    break

        account_id = self.selected_account_id.get()
        account_id = account_id if account_id > 0 else None

        # Обновляем активы/транзакции если на соответствующих вкладках.
        # Проверяем и существование атрибута (он обнуляется в clear_content),
        # и живость виджета (winfo_exists) — защита от уничтоженных вкладок.
        assets_view = getattr(self, 'assets_view', None)
        if assets_view is not None and assets_view.winfo_exists():
            assets_view.set_broker(account_id)
            assets_view.refresh()

        transactions_view = getattr(self, 'transactions_view', None)
        if transactions_view is not None and transactions_view.winfo_exists():
            transactions_view.refresh()

        cuts_view = getattr(self, 'cuts_view', None)
        if cuts_view is not None and cuts_view.winfo_exists():
            cuts_view.refresh()

        analysis_view = getattr(self, 'analysis_view', None)
        if analysis_view is not None and analysis_view.winfo_exists():
            analysis_view.refresh()

    def clear_content(self):
        """Очистка правой части."""
        for widget in self.content_frame.winfo_children():
            widget.destroy()
        # Обнуляем ссылки на представления, чтобы обработчики смены счёта
        # не пытались обновить уже уничтоженные (TclError: invalid command name).
        for name in ('accounts_view', 'assets_view', 'transactions_view',
                     'cuts_view', 'analysis_view', 'settings_view'):
            if hasattr(self, name):
                setattr(self, name, None)

    def show_accounts(self):
        """Показать вкладку счетов."""
        self.clear_content()
        self.accounts_view = AccountsView(self.content_frame, controller=self)
        self.accounts_view.pack(fill=tk.BOTH, expand=True)
        self.update_menu_highlight(0)

    def show_assets(self):
        """Показать вкладку активов."""
        self.clear_content()
        account_id = self.selected_account_id.get()
        account_id = account_id if account_id > 0 else None
        self.assets_view = AssetsView(self.content_frame, controller=self)
        self.assets_view.pack(fill=tk.BOTH, expand=True)
        self.assets_view.set_broker(account_id)
        self.assets_view.refresh()
        self.update_menu_highlight(1)

    def show_transactions(self):
        """Показать вкладку транзакций."""
        self.clear_content()
        self.transactions_view = TransactionsView(self.content_frame, controller=self)
        self.transactions_view.pack(fill=tk.BOTH, expand=True)
        self.update_menu_highlight(2)

    def show_cuts(self):
        """Показать вкладку срезов."""
        self.clear_content()
        self.cuts_view = CutsView(self.content_frame, controller=self)
        self.cuts_view.pack(fill=tk.BOTH, expand=True)
        self.update_menu_highlight(3)

    def show_analysis(self):
        """Показать вкладку анализа."""
        self.clear_content()
        self.analysis_view = AnalysisView(self.content_frame, controller=self)
        self.analysis_view.pack(fill=tk.BOTH, expand=True)
        self.update_menu_highlight(4)

    def show_settings(self):
        """Показать вкладку настроек."""
        self.clear_content()
        self.settings_view = SettingsView(self.content_frame, controller=self)
        self.settings_view.pack(fill=tk.BOTH, expand=True)
        self.update_menu_highlight(5)

    def update_menu_highlight(self, active_index):
        """Подсветка активного раздела и название в верхней панели."""
        for i, btn in enumerate(self.menu_buttons):
            if i == active_index:
                btn.config(style='NavActive.TButton')
                self.menu_indicators[i].configure(bg=ui_theme.ACCENT)
            else:
                btn.config(style='Nav.TButton')
                self.menu_indicators[i].configure(bg=ui_theme.SIDEBAR)
        if hasattr(self, 'page_title_var') and active_index < len(self.menu_titles):
            self.page_title_var.set(self.menu_titles[active_index])

    def relaunch_app(self):
        """Перезапустить приложение."""
        if getattr(sys, 'frozen', False):
            subprocess.Popen([sys.executable])
        else:
            subprocess.Popen([sys.executable, os.path.abspath(__file__)])
        self.root.destroy()


def main():
    root = tb.Window(themename="cosmo")
    app = InvestmentApp(root)
    root.protocol("WM_DELETE_WINDOW", lambda: on_close(root))
    root.mainloop()


if __name__ == "__main__":
    bootstrap_db()
    init_schema()
    main()
