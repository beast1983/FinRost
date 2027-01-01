"""Виджеты сайдбара ФинРост (Qt / PySide6) — сворачиваемая левая панель.

Макет — референс www/vision_themes_2026-12-31.html:
- CollapseButton — «Свернуть» наверху панели со шевроном; в свёрнутом виде
  остаётся только шеврон, развёрнутый в сторону разворачивания. Горячую
  клавишу Ctrl+B вешает на него main.py;
- NavButton — пункт меню с SVG-иконкой. Иконка рисуется в paintEvent,
  цвет обводки читается из ui_theme_qt в момент отрисовки (обычный —
  sidebar_text, активный — sidebar_active_text, наведение — sidebar_active),
  поэтому после смены темы иконки перекрашиваются сами при переотрисовке —
  устаревшего QIcon не возникает;
- AccountAvatar — круглый аватар счёта для свёрнутого сайдбара: первая
  буква имени счёта («∑» для «Все счета») на акцентном круге и зелёная
  точка внизу справа (макет .avatar). Клик открывает меню выбора счёта
  (строит main.py).

SVG-иконки — те же пути, что в макете (viewBox 24×24, stroke, без заливки);
рендер — общий ui_kit.svg_renderer (QSvgRenderer, кэш по
(иконка, цвет, толщина)).
"""

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import QAbstractButton, QPushButton

import ui_kit
import ui_theme_qt

# ---------------------------------------------------------------------------
# SVG-иконки (макет www/vision_themes_2026-12-31.html)
# ---------------------------------------------------------------------------

# Иконки пунктов меню (ключи — названия разделов main.py::menu_titles).
NAV_ICONS = {
    'Обзор': '<rect x="3" y="3" width="7" height="7" rx="1.5"/>'
             '<rect x="14" y="3" width="7" height="7" rx="1.5"/>'
             '<rect x="3" y="14" width="7" height="7" rx="1.5"/>'
             '<rect x="14" y="14" width="7" height="7" rx="1.5"/>',
    'Счета': '<rect x="3" y="7" width="18" height="13" rx="2"/>'
             '<path d="M3 11h18M8 3v4M16 3v4"/>',
    'Активы': '<path d="M3 20h18M6 16l4-6 4 3 5-8"/>',
    'Транзакции': '<path d="M4 7h16M4 12h16M4 17h10"/>',
    'Срезы': '<rect x="4" y="4" width="16" height="16" rx="2"/>'
             '<path d="M8 9h8M8 13h8M8 17h5"/>',
    'Анализ': '<path d="M5 20V10M12 20V4M19 20v-7"/>',
    'Настройки': '<circle cx="12" cy="12" r="3"/>'
                 '<path d="M12 2v3M12 19v3M2 12h3M19 12h3"/>',
}

# Шевроны кнопки сворачивания (макет: «Свернуть» — «‹», развернуть — «›»).
CHEVRON_LEFT = '<path d="M14 6l-6 6 6 6"/>'
CHEVRON_RIGHT = '<path d="M10 6l6 6-6 6"/>'

# «∑» аватара «Все счета» рисуем вектором, а не текстом: глиф U+2211 есть
# не во всех шрифтах (в offscreen-тестах текст давал tofu-квадрат).
SIGMA_PATH = '<path d="M17 6H7l6 6-6 6h10"/>'


# ---------------------------------------------------------------------------
# Виджеты
# ---------------------------------------------------------------------------

class NavButton(QPushButton):
    """Пункт меню сайдбара с SVG-иконкой (макет .navitem).

    Иконка — слева от текста (развёрнутое состояние) или по центру
    (свёрнутый: main.py ставит пустой текст и свойство 'collapsed' для QSS).
    Цвет обводки читается из темы в момент отрисовки — при смене темы
    QSS-реpolish дёргает update(), и иконка перекрашивается сама.
    """

    ICON_SIZE = 20

    def __init__(self, text='', icon_body=None, parent=None):
        super().__init__(text, parent)
        self.setObjectName('navBtn')
        self.setCheckable(True)
        self._icon_body = icon_body

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self._icon_body:
            return
        if self.isChecked():
            color = ui_theme_qt.SIDEBAR_ACTIVE_TEXT
        elif self.underMouse():
            color = ui_theme_qt.SIDEBAR_ACTIVE
        else:
            color = ui_theme_qt.SIDEBAR_TEXT
        renderer = ui_kit.svg_renderer(self._icon_body, color)
        size = self.ICON_SIZE
        if self.text():
            x = 12   # под развёрнутый padding (base.qss, QPushButton#navBtn)
        else:
            x = (self.width() - size) // 2
        y = (self.height() - size) // 2
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        renderer.render(painter, QRect(x, y, size, size))


class CollapseButton(QPushButton):
    """Кнопка «Свернуть / развернуть» наверху сайдбара (макет .collapse-btn).

    В развёрнутом виде — текст «Свернуть» и шеврон «‹» у правого края;
    в свёрнутом — только шеврон «›» (направление разворачивания). Шеврон
    рисуется в paintEvent (цвет обводки — из палитры темы), поэтому при
    смене темы не устаревает.
    """

    ICON_SIZE = 16

    def __init__(self, parent=None):
        super().__init__('Свернуть', parent)
        self.setObjectName('collapseBtn')
        self.setToolTip('Свернуть / развернуть панель (Ctrl+B)')
        self._collapsed = False

    def set_collapsed(self, collapsed):
        """Состояние панели: текст кнопки и направление шеврона."""
        self._collapsed = bool(collapsed)
        self.setText('' if collapsed else 'Свернуть')
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        color = (ui_theme_qt.SIDEBAR_TITLE if self.underMouse()
                 else ui_theme_qt.SIDEBAR_TEXT)
        body = CHEVRON_RIGHT if self._collapsed else CHEVRON_LEFT
        renderer = ui_kit.svg_renderer(body, color, stroke_width=2.2)
        size = self.ICON_SIZE
        if self._collapsed:
            x = (self.width() - size) // 2
        else:
            x = self.width() - size - 9   # правый край (отступ макета 9px)
        y = (self.height() - size) // 2
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        renderer.render(painter, QRect(x, y, size, size))


class AccountAvatar(QAbstractButton):
    """Круглый аватар счёта в свёрнутом сайдбаре (макет .avatar).

    Акцентный круг (ACCENT темы) с первой буквой имени счёта («∑» для
    «Все счета») и зелёной точкой (POSITIVE) с обводкой в цвет сайдбара
    внизу справа. Клик открывает меню выбора счёта (в main.py); тултип —
    полное имя счёта (буквы могут повторяться — «В» у ВТБ и у другого
    счёта на «В», различает именно подсказка).
    """

    SIZE = 40

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(self.SIZE, self.SIZE)
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.PointingHandCursor)
        self._letter = '∑'

    def set_account(self, letter, tooltip=''):
        """Буква на аватаре + тултип; перерисовать."""
        self._letter = letter or '∑'
        self.setToolTip(tooltip)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        side = self.SIZE
        # Круг — акцент темы.
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(ui_theme_qt.ACCENT))
        painter.drawEllipse(1, 1, side - 2, side - 2)
        # Буква — контрастный цвет (ON_ACCENT). «∑» рисуется вектором
        # (SIGMA_PATH): глиф U+2211 есть не во всех шрифтах, а остальные
        # буквы — любые имена счетов, их текст надёжнее отрисовки шрифтом
        # темы (Segoe UI на Windows).
        if self._letter == '∑':
            renderer = ui_kit.svg_renderer(SIGMA_PATH, ui_theme_qt.ON_ACCENT,
                                           stroke_width=2.4)
            size = 18
            renderer.render(painter,
                            QRect((side - size) // 2, (side - size) // 2,
                                  size, size))
        else:
            font = QFont(painter.font().family())
            font.setPixelSize(16)
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(QColor(ui_theme_qt.ON_ACCENT))
            painter.drawText(self.rect(), Qt.AlignCenter, self._letter)
        # Зелёная точка внизу справа с обводкой в цвет сайдбара (макет ::after).
        painter.setBrush(QColor(ui_theme_qt.SIDEBAR))
        painter.drawEllipse(float(side - 13), float(side - 13), 12.0, 12.0)
        painter.setBrush(QColor(ui_theme_qt.POSITIVE))
        painter.drawEllipse(float(side - 11), float(side - 11), 8.0, 8.0)
