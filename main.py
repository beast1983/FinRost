"""ФинРост — точка входа и главное окно (Qt / PySide6).

Каркас окна — сайдбар с навигацией и селектором счёта, область
контента. View перенесены на этапах 2.1–2.5 (Счета, Активы,
Транзакции, Срезы, Анализ), этапе 3 (Настройки) и этапе В (Обзор).

Брендинг живёт только в заголовке окна: setWindowTitle («ФинРост X.Y.Z —
Учёт инвестиций») + setWindowIcon (логотип из base64); в сайдбаре
заголовка и логотипа нет. Выбранный счёт хранится в app_config.json
(selected_account_id) и переживает перезапуск.

Сайдбар сворачивается (макет www/vision_themes_2026-12-31.html): кнопка
«Свернуть» наверху панели и горячая клавиша Ctrl+B; состояние —
app_config.json (sidebar_collapsed). В свёрнутом виде (68 px) у пунктов
меню остаются SVG-иконки (виджеты — sidebar.py), а селектор счёта
превращается в круглый аватар: первая буква имени счёта («∑» для
«Все счета»), клик — меню выбора счёта.

Отличия от tkinter-версии:
- InvestmentApp -> MainWindow(QMainWindow);
- enable_high_dpi()/apply_dpi_scaling() УДАЛЕНЫ: Qt6 сам делает
  per-monitor DPI (старые DPI-хаки Tk больше не нужны);
- комбобокс счетов: строковый матчинг заменён на userData(id) +
  currentData(); «Все» = id 0;
- WM_DELETE_WINDOW -> closeEvent (сохранение пути БД + архив);
- тема применяется до создания окна (ui_theme_qt.apply_theme); имя темы
  читается из app_config.json («theme»), по умолчанию light;
  переключатель — в разделе «Настройки» (этап 3), применяется
  без перезапуска.
"""

import base64
import glob
import os
import subprocess
import sys
import zipfile
from datetime import datetime

from PySide6.QtCore import Qt, QSettings, QPoint
from PySide6.QtGui import QIcon, QPixmap, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QButtonGroup, QFrame,
                                QHBoxLayout, QMainWindow, QMenu,
                                QVBoxLayout, QWidget)

import app_config
import ui_kit
import ui_theme_qt
from accounts_view import AccountsView
from analysis_view import AnalysisView
from assets_view import AssetsView
from cuts_view import CutsView
from overview_view import OverviewView
from settings_view import SettingsView
from sidebar import NAV_ICONS, AccountAvatar, CollapseButton, NavButton
from transactions_view import TransactionsView
from app_config import get_db_path as config_db_path
from database import get_all_accounts, get_db_path, set_db_path
from db_schema import init_schema
from version import APP_NAME, APP_NAME_RU, APP_VERSION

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


def _logo_pixmap():
    """PNG-логотип из base64 (работает и в собранном exe)."""
    pix = QPixmap()
    pix.loadFromData(base64.b64decode(_LOGO_IMAGE_DATA))
    return pix


class MainWindow(QMainWindow):
    """Главное приложение для учёта инвестиций (каркас, этап 1)."""

    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME_RU} {APP_VERSION} — Учёт инвестиций")
        # Брендинг живёт в заголовке окна: иконка (бывший логотип сайдбара)
        # показывается в заголовке и на панели задач.
        self.setWindowIcon(QIcon(_logo_pixmap()))
        # Геометрия окна сохраняется в QSettings при закрытии и
        # восстанавливается при запуске; при первом запуске (настроек
        # ещё нет) — базовый размер 1400×800. Qt6 масштабирует окно
        # per-monitor сам.
        self._settings = QSettings(APP_NAME, APP_NAME)
        saved_geometry = self._settings.value('window/geometry')
        if saved_geometry is not None:
            self.restoreGeometry(saved_geometry)
        else:
            self.resize(1400, 800)

        # Текущий выбранный счёт (0 = все); сохранён в app_config.json
        # и восстанавливается при запуске.
        self.selected_account_id = app_config.get_selected_account_id()

        # Сайдбар свёрнут (иконки вместо текста)? Состояние переживает
        # перезапуск (app_config.json, sidebar_collapsed).
        self._sidebar_collapsed = app_config.get_sidebar_collapsed()

        # Направления изменения цен после ручного обновления.
        # Хранятся в главном окне, чтобы переживать пересоздание вкладок.
        self.price_directions = {}

        self._build_layout()
        self._update_account_combo()

        # Показываем «Обзор» по умолчанию (первый пункт навигации).
        self.show_section(0)

    # -- сборка макета --------------------------------------------------------

    def _build_layout(self):
        """Каркас окна: сайдбар + контент (топбара больше нет)."""
        central = QFrame()
        central.setObjectName('appRoot')
        self.setCentralWidget(central)

        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        root.addWidget(self._build_sidebar())

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)

        # Область контента: виджеты разделов добавляются сюда;
        # clear_content() уничтожает их при переключении разделов.
        self.content_frame = QWidget()
        self.content_layout = QVBoxLayout(self.content_frame)
        self.content_layout.setContentsMargins(18, 18, 18, 18)
        right_layout.addWidget(self.content_frame, 1)

        root.addWidget(right, 1)

    def _build_sidebar(self):
        """Сворачиваемый сайдбар (макет 31.12.2026): кнопка сворачивания,
        селектор счёта (комбобокс в развёрнутом виде / круглый аватар в
        свёрнутом), 7 пунктов меню с SVG-иконками; «Настройки» прижаты
        к низу панели.

        Логотип и подпись «ФинРост — учёт инвестиций» убраны: брендинг
        живёт только в заголовке окна (setWindowTitle + setWindowIcon).
        Виджеты — sidebar.py; состояние свёрнутости переживает
        перезапуск (app_config.json, sidebar_collapsed).
        """
        panel = QFrame()
        panel.setObjectName('sidebar')
        self._sidebar = panel
        side = QVBoxLayout(panel)
        side.setSpacing(4)

        # Кнопка «Свернуть / развернуть» + горячая клавиша Ctrl+B (макет
        # .collapse-btn; шеврон кнопка рисует сама — sidebar.py).
        self.collapse_btn = CollapseButton()
        self.collapse_btn.clicked.connect(self.toggle_sidebar)
        side.addWidget(self.collapse_btn)
        shortcut = QShortcut(QKeySequence('Ctrl+B'), self)
        shortcut.activated.connect(self.toggle_sidebar)

        # Селектор счёта — две реализации на одном месте: комбобокс
        # (развёрнутый вид; длинные имена обрезаются многоточием) и
        # круглый аватар (свёрнутый вид; клик — меню выбора счёта).
        self.account_caption = ui_kit.MutedLabel('Счёт', caption=True)
        side.addWidget(self.account_caption)
        self.account_combo = ui_kit.ElidedComboBox()
        self.account_combo.currentIndexChanged.connect(self._on_account_change)
        side.addWidget(self.account_combo)
        self.account_avatar = AccountAvatar()
        self.account_avatar.clicked.connect(self._show_account_menu)
        side.addWidget(self.account_avatar, alignment=Qt.AlignHCenter)
        side.addSpacing(14)

        # Пункты меню: иконка + название; в свёрнутом виде — только
        # иконка (тултип с названием — всегда).
        self.menu_titles = ['Обзор', 'Счета', 'Активы', 'Транзакции',
                            'Срезы', 'Анализ', 'Настройки']
        self.menu_buttons = []
        group = QButtonGroup(self)
        for index, text in enumerate(self.menu_titles):
            if index == len(self.menu_titles) - 1:
                # Распорка: «Настройки» прижата к низу панели, как в макете.
                side.addStretch(1)
            btn = NavButton(text, NAV_ICONS.get(text))
            btn.setToolTip(text)
            group.addButton(btn)
            btn.clicked.connect(lambda _=False, i=index: self.show_section(i))
            side.addWidget(btn)
            self.menu_buttons.append(btn)

        # Привести виджеты в соответствие сохранённому состоянию.
        self._apply_sidebar_mode()
        return panel

    # -- сворачивание сайдбара --------------------------------------------------

    def toggle_sidebar(self):
        """Свернуть / развернуть сайдбар (кнопка или Ctrl+B); состояние
        сохраняется в app_config.json."""
        self._sidebar_collapsed = not self._sidebar_collapsed
        app_config.set_sidebar_collapsed(self._sidebar_collapsed)
        self._apply_sidebar_mode()

    def _apply_sidebar_mode(self):
        """Привести сайдбар в соответствие состоянию свёрнутости: ширина
        (220 / 68 px), видимость селектора счёта, текст пунктов меню и
        отступ под иконку (свойство 'collapsed' — см. base.qss; смена
        динамического свойства требует repolish, как в ui_kit.set_variant).
        """
        collapsed = self._sidebar_collapsed
        self._sidebar.setFixedWidth(68 if collapsed else 220)
        self._sidebar.layout().setContentsMargins(
            8 if collapsed else 12, 16, 8 if collapsed else 12, 12)
        self.collapse_btn.set_collapsed(collapsed)
        self.account_caption.setVisible(not collapsed)
        self.account_combo.setVisible(not collapsed)
        self.account_avatar.setVisible(collapsed)
        for i, btn in enumerate(self.menu_buttons):
            btn.setText('' if collapsed else self.menu_titles[i])
            btn.setProperty('collapsed', collapsed)
            style = btn.style()
            style.unpolish(btn)
            style.polish(btn)
            btn.update()
        self._update_avatar()

    def _show_account_menu(self):
        """Меню выбора счёта по клику на аватар свёрнутого сайдбара
        (макет .account-pop): «Все счета» + список счетов, выбранный
        отмечен галочкой."""
        menu = QMenu(self)
        all_action = menu.addAction('Все счета')
        all_action.setCheckable(True)
        all_action.setChecked(self.selected_account_id == 0)
        all_action.triggered.connect(lambda: self._apply_account_selection(0))
        menu.addSeparator()
        for account in get_all_accounts():
            action = menu.addAction(self._account_display(account))
            action.setCheckable(True)
            action.setChecked(int(account['id']) == self.selected_account_id)
            action.triggered.connect(
                lambda _=False, aid=int(account['id']):
                self._apply_account_selection(aid))
        # Попап справа от аватара (как в макете: left: 76px).
        pos = self.account_avatar.mapToGlobal(
            QPoint(self.account_avatar.width() + 4, 0))
        menu.exec(pos)

    def _update_avatar(self):
        """Буква аватара свёрнутого сайдбара: первая заглавная буква имени
        счёта («Сбербанк» → «С», «ВТБ» → «В»); для «Все счета» — «∑»
        (решение пользователя, 01.01.2027). Полное имя — в тултипе:
        первые буквы у счетов могут повторяться."""
        letter, tooltip = '∑', 'Все счета — сменить счёт'
        if self.selected_account_id:
            for account in get_all_accounts():
                if int(account['id']) == self.selected_account_id:
                    name = (account['name'] or '').strip()
                    letter = name[0].upper() if name else '∑'
                    tooltip = f'{self._account_display(account)} — сменить счёт'
                    break
        self.account_avatar.set_account(letter, tooltip)

    # -- счёт в комбобоксе ------------------------------------------------------

    def _account_display(self, account):
        """'Имя · номер' либо просто имя (как в tkinter-версии)."""
        acct_num = account['account_number'] if 'account_number' in account.keys() else ''
        return f'{account["name"]} · {acct_num}' if acct_num else account['name']

    def _update_account_combo(self):
        """Обновить список счетов в комбобоксе (выбор по id сохраняется)."""
        current_id = self.selected_account_id
        self.account_combo.clear()
        self.account_combo.addItem('Все', 0)
        for account in get_all_accounts():
            self.account_combo.addItem(self._account_display(account),
                                       int(account['id']))
        index = self.account_combo.findData(current_id)
        self.account_combo.setCurrentIndex(index if index >= 0 else 0)
        # Попап шире комбобокса: длинные имена видны в списке целиком.
        view = self.account_combo.view()
        if view is not None:
            fm = self.account_combo.fontMetrics()
            longest = 0
            for i in range(self.account_combo.count()):
                longest = max(longest,
                              fm.horizontalAdvance(self.account_combo.itemText(i)))
            view.setMinimumWidth(min(longest + 40, 480))
        # Аватар свёрнутого сайдбара — из того же списка (имя/буква счёта).
        self._update_avatar()

    def _on_account_change(self, index):
        """Смена счёта в комбобоксе: id из currentData()."""
        if index < 0:
            return
        self._apply_account_selection(
            int(self.account_combo.currentData() or 0))

    def _apply_account_selection(self, account_id):
        """Общая логика выбора счёта (комбобокс или меню аватара в
        свёрнутом сайдбаре): запись в настройки, синхронизация комбобокса
        и refresh живых view."""
        self.selected_account_id = int(account_id or 0)
        # Выбор счёта сохраняется между запусками (app_config.json).
        app_config.set_selected_account_id(self.selected_account_id)
        # Комбобокс синхронизируем, чтобы оба селектора показывали один
        # счёт; сигналы блокируем — иначе обработчик отработал бы дважды.
        index = self.account_combo.findData(self.selected_account_id)
        if index >= 0 and index != self.account_combo.currentIndex():
            self.account_combo.blockSignals(True)
            self.account_combo.setCurrentIndex(index)
            self.account_combo.blockSignals(False)
        self._update_avatar()
        account_id = self.selected_account_id if self.selected_account_id > 0 else None

        # Обновляем активы/транзакции и т.п. если они на экране.
        # Виджет считается живым по isVisible() (аналог winfo_exists в tk);
        # ссылки обнуляются в clear_content().
        assets_view = getattr(self, 'assets_view', None)
        if (assets_view is not None and assets_view.isVisible()
                and hasattr(assets_view, 'set_broker')):
            assets_view.set_broker(account_id)
            assets_view.refresh()

        for name in ('transactions_view', 'cuts_view', 'analysis_view'):
            view = getattr(self, name, None)
            if view is not None and view.isVisible() and hasattr(view, 'refresh'):
                view.refresh()

    # -- разделы ----------------------------------------------------------------

    def clear_content(self):
        """Очистка правой части (контракт как в tk: view не переживают
        переключение разделов)."""
        for child in self.content_frame.children():
            if child.isWidgetType():
                child.deleteLater()
        # Обнуляем ссылки на представления, чтобы обработчики смены счёта
        # не пытались обновить уже уничтоженные.
        for name in ('overview_view', 'accounts_view', 'assets_view',
                     'transactions_view', 'cuts_view', 'analysis_view',
                     'settings_view'):
            if hasattr(self, name):
                setattr(self, name, None)

    def show_section(self, index):
        """Показать раздел. View: Обзор (В), Счета (2.1), Активы (2.4),
        Транзакции (2.2), Срезы (2.3), Анализ (2.5), Настройки (3)."""
        self.clear_content()
        if index == 0:
            self.overview_view = OverviewView(self.content_frame, controller=self)
            self.content_layout.addWidget(self.overview_view)
        elif index == 1:
            self.accounts_view = AccountsView(self.content_frame, controller=self)
            self.content_layout.addWidget(self.accounts_view)
        elif index == 2:
            self.assets_view = AssetsView(self.content_frame, controller=self)
            self.content_layout.addWidget(self.assets_view)
        elif index == 3:
            self.transactions_view = TransactionsView(self.content_frame,
                                                      controller=self)
            self.content_layout.addWidget(self.transactions_view)
        elif index == 4:
            self.cuts_view = CutsView(self.content_frame, controller=self)
            self.content_layout.addWidget(self.cuts_view)
        elif index == 5:
            self.analysis_view = AnalysisView(self.content_frame,
                                              controller=self)
            self.content_layout.addWidget(self.analysis_view)
        elif index == 6:
            self.settings_view = SettingsView(self.content_frame,
                                              controller=self)
            self.content_layout.addWidget(self.settings_view)
        else:
            stub = ui_kit.MutedLabel(f'Раздел «{self.menu_titles[index]}» в разработке')
            stub.setAlignment(Qt.AlignCenter)
            self.content_layout.addWidget(stub, alignment=Qt.AlignCenter)
        self.update_menu_highlight(index)

    def update_menu_highlight(self, active_index):
        """Подсветка активного раздела (только пункты меню).

        Активный пункт рисует QSS (QPushButton#navBtn:checked) — вручную
        перекрашивать ничего не нужно, достаточно setChecked()
        (QButtonGroup exclusive снимает Others). Заголовка раздела в
        интерфейсе больше нет: активный пункт меню и так подсвечен."""
        for i, btn in enumerate(self.menu_buttons):
            btn.setChecked(i == active_index)

    # -- закрытие / перезапуск ----------------------------------------------------

    def closeEvent(self, event):
        """Сохранить геометрию окна, путь к БД и сделать архив
        (аналог on_close в tk)."""
        self._settings.setValue('window/geometry', self.saveGeometry())
        from app_config import set_db_path as cfg_set
        cfg_set(get_db_path())
        _do_archive()
        super().closeEvent(event)

    def relaunch_app(self):
        """Перезапустить приложение."""
        if getattr(sys, 'frozen', False):
            subprocess.Popen([sys.executable])
        else:
            subprocess.Popen([sys.executable, os.path.abspath(__file__)])
        self.close()


def main():
    app = QApplication(sys.argv)
    # Тема до создания окна: из app_config.json («theme»), иначе light.
    # Переключатель light/dark — на вкладке «Основные» в «Настройках».
    theme = app_config.load_config().get('theme')
    if theme not in ui_theme_qt.available_themes():
        theme = 'light'
    ui_theme_qt.apply_theme(app, theme)
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    bootstrap_db()
    init_schema()
    sys.exit(main())