"""Общая палитра и стили интерфейса ФинРост."""

import tkinter as tk


BG = '#f2f5f9'
SURFACE = '#ffffff'
SURFACE_2 = '#f7f9fc'
BORDER = '#e4e9f1'
TEXT = '#0f172a'
TEXT_2 = '#64748b'
ACCENT = '#10b981'
ACCENT_STRONG = '#059669'
ACCENT_SOFT = '#d9f5e9'
DANGER = '#ef4444'
DANGER_SOFT = '#fee2e2'
WARNING = '#f59e0b'
WARNING_SOFT = '#fef3c7'
INFO = '#3b82f6'
INFO_SOFT = '#dbeafe'
PURPLE = '#8b5cf6'
SIDEBAR = '#0e1626'
SIDEBAR_2 = '#16213a'
SIDEBAR_TEXT = '#8fa1bd'

FONT = ('Segoe UI', 10)


class LabelFrame(tk.LabelFrame):
    """Классическая рамка с заголовком в общей палитре."""

    def __init__(self, parent, **kwargs):
        # ttkbootstrap иначе применяет цвета темы после инициализации.
        kwargs.setdefault('autostyle', False)
        kwargs.setdefault('background', BG)
        kwargs.setdefault('foreground', TEXT)
        kwargs.setdefault('highlightbackground', BORDER)
        kwargs.setdefault('highlightcolor', BORDER)
        kwargs.setdefault('highlightthickness', 1)
        kwargs.setdefault('borderwidth', 0)
        kwargs.setdefault('relief', tk.FLAT)
        super().__init__(parent, **kwargs)


class CardLabelFrame(LabelFrame):
    """Белая карточка внутри серой рабочей области."""

    def __init__(self, parent, **kwargs):
        kwargs.setdefault('background', SURFACE)
        super().__init__(parent, **kwargs)


def style_card(frame):
    """Применить белый фон к содержимому карточки настроек."""
    def style_widget(widget):
        widget_class = widget.winfo_class()
        if widget_class == 'Labelframe':
            widget.configure(background=SURFACE, foreground=TEXT)
        elif widget_class == 'TFrame':
            widget.configure(style='Card.TFrame')
        elif widget_class == 'Frame':
            widget.configure(background=SURFACE)
        elif widget_class == 'TLabel':
            current_style = widget.cget('style')
            foreground = widget.cget('foreground')
            muted = 'Muted' in current_style or bool(foreground)
            widget.configure(style='CardMuted.TLabel' if muted else 'Card.TLabel')
            if foreground:
                widget.configure(foreground=str(foreground))
        elif widget_class == 'Label':
            widget.configure(background=SURFACE)
        elif widget_class == 'TCheckbutton':
            widget.configure(style='Card.TCheckbutton')
        elif widget_class == 'Checkbutton':
            widget.configure(background=SURFACE)
        elif widget_class == 'TRadiobutton':
            widget.configure(style='Card.TRadiobutton')
        elif widget_class == 'Radiobutton':
            widget.configure(background=SURFACE)

        for child in widget.winfo_children():
            style_widget(child)

    style_widget(frame)


def style_cards(root):
    """Применить белый фон ко всем карточкам внутри переданного виджета."""
    for child in root.winfo_children():
        if isinstance(child, CardLabelFrame):
            style_card(child)
        else:
            style_cards(child)


def configure_styles(style):
    """Применить единый визуальный стиль ко всем виджетам приложения."""
    # Основной фон и текст.
    style.configure('App.TFrame', background=BG)
    style.configure('TFrame', background=BG)
    style.configure('TLabel', background=BG, foreground=TEXT, font=FONT)
    style.configure('Muted.TLabel', background=BG, foreground=TEXT_2, font=FONT)

    # Панели и карточки.
    style.configure('Topbar.TFrame', background=SURFACE)
    style.configure('Topbar.TLabel', background=SURFACE, foreground=TEXT, font=FONT)
    style.configure('TopbarMuted.TLabel', background=SURFACE, foreground=TEXT_2, font=FONT)
    style.configure('PageTitle.TLabel', background=SURFACE, foreground=TEXT,
                    font=('Segoe UI', 16, 'bold'))
    style.configure('TLabelframe', background=BG, bordercolor=BORDER, relief='solid')
    style.configure('TLabelframe.Label', background=BG, foreground=TEXT,
                    font=('Segoe UI', 10, 'bold'))
    # Белые карточки настроек на серой рабочей области.
    style.configure('Card.TFrame', background=SURFACE)
    style.configure('Card.TLabel', background=SURFACE, foreground=TEXT, font=FONT)
    style.configure('CardMuted.TLabel', background=SURFACE, foreground=TEXT_2, font=FONT)
    style.configure('Card.TCheckbutton', background=SURFACE, foreground=TEXT, font=FONT)
    style.configure('Card.TRadiobutton', background=SURFACE, foreground=TEXT, font=FONT)
    style.configure('TSeparator', background=BORDER)

    # Кнопки: сохраняем смысловые цвета, но делаем их спокойнее и единообразнее.
    style.configure('TButton', background=SURFACE, foreground=TEXT,
                    bordercolor=BORDER, font=FONT, padding=6,
                    relief='flat', borderwidth=1)
    style.map('TButton',
              background=[('active', SURFACE_2)],
              foreground=[('active', TEXT)])

    button_styles = {
        'primary': (ACCENT, '#ffffff', ACCENT_STRONG, ACCENT),
        'success': (ACCENT_STRONG, '#ffffff', ACCENT, ACCENT_STRONG),
        'info': (SURFACE, INFO, INFO_SOFT, INFO),
        'warning': (WARNING_SOFT, '#92400e', '#fde68a', WARNING),
        'danger': (SURFACE, DANGER, DANGER_SOFT, DANGER),
        'secondary': (SURFACE, TEXT, SURFACE_2, BORDER),
    }
    for name, (background, foreground, active_background, border) in button_styles.items():
        style_name = f'{name}.TButton'
        style.configure(style_name, background=background, foreground=foreground,
                        bordercolor=border, font=('Segoe UI', 10, 'bold'), padding=6,
                        relief='flat', borderwidth=0 if name in ('primary', 'success') else 1)
        style.map(style_name,
                  background=[('active', active_background)],
                  foreground=[('active', foreground)])

    # Тёмное боковое меню.
    style.configure('Sidebar.TFrame', background=SIDEBAR)
    style.configure('Sidebar.TLabel', background=SIDEBAR, foreground=SIDEBAR_TEXT, font=FONT)
    style.configure('SidebarTitle.TLabel', background=SIDEBAR, foreground='#f1f5f9',
                    font=('Segoe UI', 16, 'bold'))
    style.configure('SidebarSubtitle.TLabel', background=SIDEBAR, foreground=SIDEBAR_TEXT,
                    font=('Segoe UI', 9))
    style.configure('SidebarSection.TLabel', background=SIDEBAR, foreground=SIDEBAR_TEXT,
                    font=('Segoe UI', 9, 'bold'))
    style.configure('Nav.TButton', background=SIDEBAR, foreground=SIDEBAR_TEXT,
                    bordercolor=SIDEBAR, font=('Segoe UI', 10, 'bold'), padding=8,
                    relief='flat', borderwidth=0, anchor='w')
    style.map('Nav.TButton',
              background=[('active', SIDEBAR_2)],
              foreground=[('active', '#e2e8f0')])
    style.configure('NavActive.TButton', background=SIDEBAR_2, foreground='#ffffff',
                    bordercolor=SIDEBAR_2, font=('Segoe UI', 10, 'bold'), padding=8,
                    relief='flat', borderwidth=0, anchor='w')
    style.map('NavActive.TButton',
              background=[('active', SIDEBAR_2)],
              foreground=[('active', '#ffffff')])

    # Поля ввода и списки.
    style.configure('TEntry', fieldbackground=SURFACE, foreground=TEXT,
                    bordercolor=BORDER, insertcolor=TEXT, font=FONT)
    style.configure('TCombobox', background=SURFACE, fieldbackground=SURFACE,
                    foreground=TEXT, bordercolor=BORDER, font=FONT)
    style.configure('TSpinbox', fieldbackground=SURFACE, foreground=TEXT,
                    bordercolor=BORDER, font=FONT)
    style.configure('TCheckbutton', background=BG, foreground=TEXT, font=FONT)
    style.configure('TRadiobutton', background=BG, foreground=TEXT, font=FONT)

    # Таблицы и вкладки.
    style.configure('Treeview', background=SURFACE, fieldbackground=SURFACE,
                    foreground=TEXT, bordercolor=BORDER, rowheight=26, font=FONT)
    style.map('Treeview',
              background=[('selected', ACCENT_SOFT)],
              foreground=[('selected', TEXT)])
    style.configure('Treeview.Heading', background=SURFACE_2, foreground=TEXT_2,
                    relief='flat', borderwidth=0,
                    font=('Segoe UI', 9, 'bold'))
    style.map('Treeview.Heading',
              background=[('active', SURFACE_2)],
              foreground=[('active', TEXT_2)])
    style.configure('TNotebook', background=BG, bordercolor=BORDER)
    style.configure('TNotebook.Tab', background=SURFACE_2, foreground=TEXT_2,
                    font=FONT, padding=10)
    style.map('TNotebook.Tab',
              background=[('selected', SURFACE), ('active', ACCENT_SOFT)],
              foreground=[('selected', ACCENT_STRONG), ('active', TEXT)])

    # Спокойные подписи метрик и полосы прокрутки.
    style.configure('Metric.TLabel', background=BG, foreground=TEXT,
                    font=('Segoe UI', 22, 'bold'))
    style.configure('MetricMuted.TLabel', background=BG, foreground=TEXT_2,
                    font=FONT)
    style.configure('MetricSuccess.TLabel', background=BG, foreground=ACCENT_STRONG,
                    font=('Segoe UI', 22, 'bold'))
    style.configure('MetricDanger.TLabel', background=BG, foreground=DANGER,
                    font=('Segoe UI', 22, 'bold'))
    for scrollbar_style in ('Vertical.TScrollbar', 'Horizontal.TScrollbar'):
        style.configure(scrollbar_style, background=SURFACE_2, troughcolor=BG,
                        bordercolor=BORDER, arrowcolor=TEXT_2)


def style_chart(figure, ax):
    """Применить палитру FinRost к графику matplotlib."""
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
