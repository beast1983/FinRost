"""Общая палитра и стили интерфейса ФинРост (Qt / PySide6).

Замена ui_theme.py (tkinter-версия удалена на этапе зачистки).
Цвета и шрифты живут в themes/*.json, структура стилей — в themes/base.qss;
QSS генерируется при запуске подстановкой токенов — один источник правды,
статические light.qss/dark.qss не плодим (обоснование — план, раздел 2.4).
Акценты accent/accent_strong/accent_soft описывают тему и фирменные элементы;
positive/positive_soft — независимый семантический зелёный для прибыли.

ВНИМАНИЕ — чтение констант: после apply_theme(...) значения BG, SURFACE, ...
обновляются в этом модуле, поэтому читать их надо через модуль
(ui_theme_qt.BG), а не «from ui_theme_qt import BG» — иначе после смены
темы останется старое значение. style_chart и цветные строки таблиц читают
имена через глобалы модуля и обновляются на лету корректно.

Если файлы тем/шаблона недоступны (например, в собранной версии без datas
в spec), используются встроенные копии: токены обеих тем и компактный
аварийный шаблон — приложение всегда запустится (тот же паттерн, что
сейчас в ui_theme.py::_DEFAULTS).
"""

import json
import os
import sys

THEME_DEFAULT = 'light'

# Ключи шрифтов, которые становятся токенами шаблона (@base_pt и т.д.)
_FONT_TOKEN_KEYS = ('base', 'small', 'title', 'metric', 'display')


def _themes_dir():
    """Каталог с файлами тем: рядом с модулем, в собранной версии —
    в каталоге данных PyInstaller."""
    base = getattr(sys, '_MEIPASS', None)
    if base:
        return os.path.join(base, 'themes')
    if getattr(sys, 'frozen', False):
        base = os.path.dirname(sys.executable)
    else:
        base = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, 'themes')


# ---------------------------------------------------------------------------
# Встроенные копии (страховка при отсутствии файлов themes/)
# ---------------------------------------------------------------------------

_EMBEDDED = {
    'light': {
        'colors': {
            'bg': '#f2f5f9',
            'surface': '#ffffff',
            'surface_2': '#f7f9fc',
            'border': '#e4e9f1',
            'text': '#0f172a',
            'text_2': '#5f6b7a',
            'accent': '#0e7490',
            'accent_strong': '#155e75',
            'accent_soft': '#d8ecf2',
            'positive': '#12805c',
            'positive_soft': '#e9f8f1',
            'on_accent': '#ffffff',
            'danger': '#c2413b',
            'danger_soft': '#fdecec',
            'warning': '#f59e0b',
            'warning_text': '#9a6b06',
            'warning_soft': '#fef8e0',
            'warning_hover': '#fde68a',
            'spread_high_soft': '#fde4d1',
            'spread_high_text': '#b45309',
            'info': '#1d5fa8',
            'info_soft': '#dbeafe',
            'purple': '#7c3aed',
            'sidebar': '#ffffff',
            'sidebar_border': '#dde4ec',
            'sidebar_text': '#33475c',
            'sidebar_hover': '#eef3f9',
            'sidebar_active': '#0e7490',
            'sidebar_active_text': '#ffffff',
            'sidebar_active_soft': '#d8ecf2',
            'sidebar_title': '#16324a',
            'sidebar_subtitle': '#71829a',
        },
        'fonts': {
            'family': 'Segoe UI',
            'base': 10,
            'small': 9,
            'title': 16,
            'metric': 22,
            'display': 12,
        },
    },
    'dark': {
        'colors': {
            'bg': '#24272e',
            'surface': '#2d313a',
            'surface_2': '#31363f',
            'border': '#3d434e',
            'text': '#e6ebf3',
            'text_2': '#8d9aac',
            'accent': '#22c1ae',
            'accent_strong': '#2dd4bf',
            'accent_soft': '#23403c',
            'positive': '#7fd6a3',
            'positive_soft': '#23402f',
            'on_accent': '#0d2430',
            'danger': '#f0948e',
            'danger_soft': '#4a2422',
            'warning': '#e8c76a',
            'warning_text': '#e8c76a',
            'warning_soft': '#453a1c',
            'warning_hover': '#3a2f14',
            'spread_high_soft': '#4a2a1c',
            'spread_high_text': '#f0a868',
            'info': '#7fb4ea',
            'info_soft': '#2a3b52',
            'purple': '#a78bfa',
            'sidebar': '#2d313a',
            'sidebar_border': '#3a3f49',
            'sidebar_text': '#b8c2d2',
            'sidebar_hover': '#3a4049',
            'sidebar_active': '#22c1ae',
            'sidebar_active_text': '#0d2430',
            'sidebar_active_soft': '#2a554e',
            'sidebar_title': '#dfe5ee',
            'sidebar_subtitle': '#8d9aac',
        },
        'fonts': {
            'family': 'Segoe UI',
            'base': 10,
            'small': 9,
            'title': 16,
            'metric': 22,
            'display': 12,
        },
    },
}

# Аварийный компактный шаблон: используется, только если themes/base.qss
# недоступен. Специально короткий — полная структура живёт в base.qss,
# здесь лишь бы приложение осталось оформленным и читабельным.
_FALLBACK_TEMPLATE = """
QMainWindow, QDialog, QMessageBox { background-color: @bg; }
QWidget { color: @text; font-size: @base_pt; }
QFrame#sidebar { background-color: @sidebar; border-right: 1px solid @sidebar_border; }
QFrame#card { background-color: @surface; border: 1px solid @border; border-radius: 8px; }
QLabel#sidebarTitle { color: @sidebar_title; font-size: @title_pt; font-weight: bold; }
QLabel#sidebarSubtitle { color: @sidebar_subtitle; font-size: @small_pt; }
QPushButton#navBtn {
    background-color: @sidebar; color: @sidebar_text; text-align: left;
    border: none; padding: 10px 12px 10px 42px; font-weight: bold; border-radius: 0;
}
QPushButton#navBtn[collapsed="true"] { padding: 11px 0; }
QPushButton#navBtn:hover { background-color: @sidebar_hover; color: @sidebar_active; }
QPushButton#navBtn:checked { background-color: @sidebar_active; color: @sidebar_active_text; }
QPushButton#collapseBtn {
    background-color: transparent; color: @sidebar_text; border: none;
    padding: 7px 9px; font-weight: bold; text-align: left;
}
QPushButton#collapseBtn:hover { background-color: @sidebar_hover; color: @sidebar_title; }
QPushButton#gearBtn { background-color: @surface; border: 1px solid @border; border-radius: 6px; }
QPushButton#gearBtn:hover { background-color: @surface_2; }
QPushButton {
    background-color: @surface; color: @text;
    border: 1px solid @border; border-radius: 6px; padding: 6px 12px;
}
QPushButton:hover { background-color: @surface_2; }
QPushButton[variant="primary"] {
    background-color: @accent; color: @on_accent; border: none; font-weight: bold;
}
QPushButton[variant="primary"]:hover { background-color: @accent_strong; }
QPushButton[variant="danger"] { background-color: @surface; color: @danger; border: 1px solid @danger; }
QPushButton[variant="danger"]:hover { background-color: @danger_soft; }
QLineEdit, QSpinBox, QDoubleSpinBox, QDateEdit, QTextEdit {
    background-color: @surface; color: @text;
    border: 1px solid @border; border-radius: 6px; padding: 5px 8px;
}
QComboBox {
    background-color: @surface; color: @text;
    border: 1px solid @border; border-radius: 6px; padding: 5px 8px;
}
QComboBox QAbstractItemView {
    background-color: @surface; color: @text; border: 1px solid @border;
    selection-background-color: @accent_soft; selection-color: @text;
}
QTableView {
    background-color: @surface; color: @text;
    border: 1px solid @border; selection-background-color: @accent_soft;
    selection-color: @text;
}
QHeaderView::section {
    background-color: @surface_2; color: @text_2; font-weight: bold;
    padding: 6px 8px; border-bottom: 1px solid @border;
}
QTabBar::tab { background-color: @surface_2; color: @text_2; padding: 8px 16px; }
QTabBar::tab:selected { background-color: @surface; color: @sidebar_active; }
QProgressBar {
    background-color: @surface_2; border: 1px solid @border;
    border-radius: 6px; text-align: center;
}
QProgressBar::chunk { background-color: @accent; border-radius: 5px; }
QMenu { background-color: @surface; color: @text; border: 1px solid @border; }
QMenu::item:selected { background-color: @accent_soft; color: @text; }
QLabel#metric { color: @text; font-size: @metric_pt; font-weight: bold; }
QLabel[metric="success"] { color: @positive; }
QLabel[metric="danger"] { color: @danger; }
QLabel[class="muted"] { color: @text_2; }
"""


# ---------------------------------------------------------------------------
# Загрузка тем и генерация QSS
# ---------------------------------------------------------------------------

def available_themes():
    """Имена доступных тем: файлы themes/*.json плюс встроенный минимум
    (light и dark есть всегда). Отсортированы по имени."""
    names = set(_EMBEDDED)
    try:
        directory = _themes_dir()
        for filename in os.listdir(directory):
            if filename.endswith('.json'):
                names.add(filename[:-len('.json')])
    except OSError:
        pass  # каталога нет — остаётся встроенный минимум
    return sorted(names)


def load_theme(name=THEME_DEFAULT):
    """Прочитать тему: значения из themes/<name>.json поверх встроенной
    копии. Если файла нет или он битый — остаёмся на встроенной копии
    (для неизвестного имени берётся light). Возвращает
    {'name', 'colors', 'fonts'}."""
    embedded = _EMBEDDED.get(name) or _EMBEDDED[THEME_DEFAULT]
    data = {
        'name': name,
        'colors': dict(embedded['colors']),
        'fonts': dict(embedded['fonts']),
    }
    try:
        path = os.path.join(_themes_dir(), name + '.json')
        with open(path, encoding='utf-8') as fh:
            loaded = json.load(fh)
        for section in ('colors', 'fonts'):
            values = loaded.get(section)
            if isinstance(values, dict):
                data[section].update(values)
    except Exception:
        pass  # файла нет или он битый — остаёмся на встроенных значениях
    return data


def _load_template():
    """Шаблон QSS: themes/base.qss; при недоступности — аварийный
    встроенный компактный шаблон."""
    try:
        path = os.path.join(_themes_dir(), 'base.qss')
        with open(path, encoding='utf-8') as fh:
            text = fh.read()
        if text.strip():
            return text
    except Exception:
        pass
    return _FALLBACK_TEMPLATE


def _font_tokens(fonts):
    """Шрифтовые токены шаблона: base -> '10pt', small -> '9pt' и т.д."""
    tokens = {}
    for key in _FONT_TOKEN_KEYS:
        value = fonts.get(key)
        if value is not None:
            tokens[key + '_pt'] = '%dpt' % int(value)
    return tokens


def _render_qss(template, theme):
    """Подставить токены темы в шаблон.

    Подстановка идёт от длинных имён к коротким (@sidebar_active_text раньше
    @sidebar_active, @warning_text раньше @warning) — иначе короткий токен
    «съест» префикс длинного и оставит мусор в результате."""
    mapping = dict(theme['colors'])
    mapping.update(_font_tokens(theme['fonts']))
    result = template
    for token in sorted(mapping, key=len, reverse=True):
        result = result.replace('@' + token, str(mapping[token]))
    return result


def generate_qss(name=THEME_DEFAULT):
    """Сгенерировать QSS для темы (шаблон base.qss + токены темы)."""
    return _render_qss(_load_template(), load_theme(name))


# ---------------------------------------------------------------------------
# Текущая тема и константы-псевдонимы
# ---------------------------------------------------------------------------

_APPLIED_THEME = load_theme(THEME_DEFAULT)


def _bind_constants(theme):
    """Обновить константы-псевдонимы (BG, SURFACE, SIDEBAR_ACTIVE_TEXT, ...)
    значениями темы. Вызывается при импорте и в apply_theme; style_chart
    и код окраски строк читают эти имена через глобалы модуля."""
    namespace = globals()
    for key, value in theme['colors'].items():
        name = key.upper()
        if name.isidentifier():
            namespace[name] = value


def current_theme():
    """Имя темы, значения которой сейчас зашиты в константы модуля."""
    return _APPLIED_THEME['name']


def colors():
    """Копия цветовой палитры текущей темы (для кода: роли таблиц, виджеты)."""
    return dict(_APPLIED_THEME['colors'])


def fonts():
    """Копия шрифтовой палитры текущей темы (family/base/small/title/...)."""
    return dict(_APPLIED_THEME['fonts'])


# Константы-псевдонимы — те же имена, что были в ui_theme.py (tkinter-версия).
# Читать через модуль (ui_theme_qt.BG), см. docstring выше.
BG = _APPLIED_THEME['colors']['bg']
SURFACE = _APPLIED_THEME['colors']['surface']
SURFACE_2 = _APPLIED_THEME['colors']['surface_2']
BORDER = _APPLIED_THEME['colors']['border']
TEXT = _APPLIED_THEME['colors']['text']
TEXT_2 = _APPLIED_THEME['colors']['text_2']
ACCENT = _APPLIED_THEME['colors']['accent']
ACCENT_STRONG = _APPLIED_THEME['colors']['accent_strong']
ACCENT_SOFT = _APPLIED_THEME['colors']['accent_soft']
POSITIVE = _APPLIED_THEME['colors']['positive']
POSITIVE_SOFT = _APPLIED_THEME['colors']['positive_soft']
ON_ACCENT = _APPLIED_THEME['colors']['on_accent']
DANGER = _APPLIED_THEME['colors']['danger']
DANGER_SOFT = _APPLIED_THEME['colors']['danger_soft']
WARNING = _APPLIED_THEME['colors']['warning']
WARNING_TEXT = _APPLIED_THEME['colors']['warning_text']
WARNING_SOFT = _APPLIED_THEME['colors']['warning_soft']
WARNING_HOVER = _APPLIED_THEME['colors']['warning_hover']
INFO = _APPLIED_THEME['colors']['info']
INFO_SOFT = _APPLIED_THEME['colors']['info_soft']
PURPLE = _APPLIED_THEME['colors']['purple']
SIDEBAR = _APPLIED_THEME['colors']['sidebar']
SIDEBAR_BORDER = _APPLIED_THEME['colors']['sidebar_border']
SIDEBAR_TEXT = _APPLIED_THEME['colors']['sidebar_text']
SIDEBAR_HOVER = _APPLIED_THEME['colors']['sidebar_hover']
SIDEBAR_ACTIVE = _APPLIED_THEME['colors']['sidebar_active']
SIDEBAR_ACTIVE_TEXT = _APPLIED_THEME['colors']['sidebar_active_text']
SIDEBAR_ACTIVE_SOFT = _APPLIED_THEME['colors']['sidebar_active_soft']
SIDEBAR_TITLE = _APPLIED_THEME['colors']['sidebar_title']
SIDEBAR_SUBTITLE = _APPLIED_THEME['colors']['sidebar_subtitle']

_bind_constants(_APPLIED_THEME)


# ---------------------------------------------------------------------------
# Применение темы к QApplication
# ---------------------------------------------------------------------------

def _repolish(widget):
    """Полная переотрисовка виджета и его потомков после смены QSS."""
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()
    for child in widget.children():
        if child.isWidgetType():
            _repolish(child)


def apply_theme(app, name=THEME_DEFAULT):
    """Применить тему к QApplication.

    Порядок: стиль Fusion (windowsvista игнорирует большинство QSS-правил),
    шрифт из токенов family/base (setFont — один раз на приложение),
    QSS через setStyleSheet, затем рекурсивный repolish уже созданных
    виджетов (иначе старые останутся в старой палитре).
    """
    global _APPLIED_THEME
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication

    theme = load_theme(name)
    app.setStyle('Fusion')
    fonts = theme['fonts']
    app.setFont(QFont(str(fonts.get('family', 'Segoe UI')),
                      int(fonts.get('base', 10))))
    app.setStyleSheet(_render_qss(_load_template(), theme))
    for widget in QApplication.topLevelWidgets():
        _repolish(widget)
    _APPLIED_THEME = theme
    _bind_constants(theme)


# ---------------------------------------------------------------------------
# matplotlib
# ---------------------------------------------------------------------------

def style_chart(figure, ax):
    """Применить палитру FinRost к графику matplotlib.

    Константы читаются через глобалы модуля, поэтому после apply_theme(...)
    следующий вызов красит график уже в цветах новой темы."""
    figure.patch.set_facecolor(SURFACE)
    ax.set_facecolor(SURFACE)
    ax.tick_params(axis='both', colors=TEXT_2, labelsize=8)
    ax.title.set_color(TEXT)
    ax.xaxis.label.set_color(TEXT_2)
    ax.yaxis.label.set_color(TEXT_2)
    for spine in ax.spines.values():
        spine.set_color(BORDER)
    ax.grid(True, color=BORDER, linewidth=0.8, alpha=0.8)
    legend = ax.get_legend()
    if legend is not None:
        legend.get_frame().set_facecolor(SURFACE)
        legend.get_frame().set_edgecolor(BORDER)
        for text in legend.get_texts():
            text.set_color(TEXT)
