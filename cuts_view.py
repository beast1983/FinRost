import tkinter as tk
import ttkbootstrap as tb
from tkinter import messagebox
from database import get_snapshots, get_snapshot_assets, db_write
from table_utils import apply_zebra
import ui_theme


class CutsView(tb.Frame):
    """Вкладка 'Срезы' — список снимков и детали выбранного среза."""

    def __init__(self, parent, controller=None):
        super().__init__(parent)
        self.controller = controller
        self._cuts_data = {}
        self._cut_counter = 0
        self._create_ui()
        self.refresh()

    # ── получение ID счёта ──────────────────────────────────────
    def _get_account_id_from_controller(self):
        """Получить ID счёта из главного окна."""
        if self.controller and hasattr(self.controller, 'selected_account_id'):
            aid = self.controller.selected_account_id.get()
            if aid > 0:
                return aid
        return None

    def _get_active_account_id(self):
        """Получить активный ID счёта."""
        return self._get_account_id_from_controller()

    # ── создание интерфейса ─────────────────────────────────────
    def _create_ui(self):
        """Создать верхнюю панель и две панели: снимки и детали."""
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)

        # Кнопки управления вынесены наверх, как в макете.
        header = tb.Frame(self)
        header.grid(row=0, column=0, sticky="ew", padx=5, pady=(5, 0))

        # Название раздела уже отображается в верхней панели.
        buttons = tb.Frame(header)
        buttons.pack(side=tk.RIGHT)
        tb.Button(
            buttons, text="Удалить срез", command=self._delete_cut,
            bootstyle="danger"
        ).pack(side=tk.LEFT, padx=(0, 5))
        tb.Button(
            buttons, text="Сохранить срез", command=self._save_cut,
            bootstyle="primary"
        ).pack(side=tk.LEFT)

        # Слева — список снимков, справа — детали выбранного снимка.
        content = tb.Frame(self)
        content.grid(row=1, column=0, sticky="nsew", padx=5, pady=5)
        content.rowconfigure(0, weight=1)
        content.columnconfigure(0, weight=0, minsize=360)
        content.columnconfigure(1, weight=1, minsize=300)

        snapshots_frame = ui_theme.LabelFrame(
            content, text="Снимки", padx=5, pady=5, width=360
        )
        snapshots_frame.grid(row=0, column=0, sticky="nsew", padx=(0, 5))
        snapshots_frame.grid_propagate(False)
        self.snapshots_frame = snapshots_frame

        columns = ("date", "account", "total", "cut_id")
        self.tree = tb.Treeview(
            snapshots_frame, columns=columns, show="headings", height=20,
            selectmode="browse"
        )
        self.tree.heading("date", text="Дата")
        self.tree.heading("account", text="Счёт")
        self.tree.heading("total", text="Итого (₽)")

        self.tree.column("date", width=110, anchor=tk.CENTER, stretch=False)
        self.tree.column("account", width=150)
        self.tree.column("total", width=120, anchor=tk.E, stretch=False)
        self.tree.column("cut_id", width=0, stretch=False, minwidth=0)

        scrollbar = tb.Scrollbar(
            snapshots_frame, orient=tk.VERTICAL, command=self.tree.yview
        )
        self.tree.configure(yscroll=scrollbar.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)

        details_frame = ui_theme.LabelFrame(
            content, text="Детали среза", padx=5, pady=5
        )
        details_frame.grid(row=0, column=1, sticky="nsew")

        self.detail_summary_var = tk.StringVar(value="Выберите срез")
        tb.Label(
            details_frame, textvariable=self.detail_summary_var, anchor=tk.W
        ).pack(side=tk.BOTTOM, fill=tk.X, pady=(5, 0))

        detail_columns = (
            "asset", "account", "quantity", "price", "total", "share"
        )
        self.detail_tree = tb.Treeview(
            details_frame, columns=detail_columns, show="headings", height=20,
            selectmode="browse"
        )
        self.detail_tree.heading("asset", text="Бумага")
        self.detail_tree.heading("account", text="Счёт")
        self.detail_tree.heading("quantity", text="Кол-во")
        self.detail_tree.heading("price", text="Цена на срез")
        self.detail_tree.heading("total", text="Стоимость")
        self.detail_tree.heading("share", text="Доля")

        self.detail_tree.column("asset", width=170, minwidth=120)
        self.detail_tree.column("account", width=130, minwidth=100)
        self.detail_tree.column("quantity", width=90, anchor=tk.CENTER, stretch=False)
        self.detail_tree.column("price", width=110, anchor=tk.E, stretch=False)
        self.detail_tree.column("total", width=120, anchor=tk.E, stretch=False)
        self.detail_tree.column("share", width=70, anchor=tk.E, stretch=False)

        detail_yscroll = tb.Scrollbar(
            details_frame, orient=tk.VERTICAL, command=self.detail_tree.yview
        )
        detail_xscroll = tb.Scrollbar(
            details_frame, orient=tk.HORIZONTAL, command=self.detail_tree.xview
        )
        self.detail_tree.configure(
            yscroll=detail_yscroll.set, xscroll=detail_xscroll.set
        )
        detail_xscroll.pack(side=tk.BOTTOM, fill=tk.X)
        self.detail_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        detail_yscroll.pack(side=tk.RIGHT, fill=tk.Y)

        # Статус-бар
        self.status_var = tk.StringVar(value="Готово")
        status_bar = tb.Label(
            self, textvariable=self.status_var, style='Muted.TLabel', anchor=tk.W
        )
        status_bar.grid(row=2, column=0, sticky="ew", padx=5, pady=(0, 5))

    # ── данные ──────────────────────────────────────────────────
    def _get_all_cuts(self):
        """Получить список срезов из базы данных."""
        return get_snapshots()

    # ── обновление таблицы ──────────────────────────────────────
    def refresh(self):
        """Обновить список срезов и детали выбранного среза."""
        try:
            children = self.tree.get_children()
        except Exception:
            return

        for item in children:
            self.tree.delete(item)

        # Очищаем кэш данных и таблицу деталей.
        self._cuts_data = {}
        self._cut_counter = 0
        self._clear_details()

        cuts = self._get_all_cuts()
        aid = self._get_active_account_id()
        if aid is not None:
            cuts = [c for c in cuts if c["account_id"] == aid]

        if not cuts:
            self.snapshots_frame.configure(text="Снимки (0)")
            self.status_var.set("Срезов нет")
            return

        for cut in cuts:
            cut_id = self._cut_counter
            self._cuts_data[str(cut_id)] = dict(cut)
            self._cut_counter += 1

            self.tree.insert('', tk.END, values=(
                cut["date"],
                cut["account_name"] or "Не указан",
                f"{cut['portfolio_total_rub']:.2f}",
                cut_id,
            ), tags=(str(cut_id),))

        self.snapshots_frame.configure(text=f"Снимки ({len(cuts)})")
        self.status_var.set(f"Срезов: {len(cuts)}")
        apply_zebra(self.tree)

        # Сразу показываем детали первого среза, как в макете.
        first_item = self.tree.get_children()[0]
        self.tree.selection_set(first_item)
        self.tree.focus(first_item)
        self._on_select()

    def _clear_details(self):
        """Очистить таблицу деталей."""
        try:
            children = self.detail_tree.get_children()
        except Exception:
            return
        for item in children:
            self.detail_tree.delete(item)
        self.detail_summary_var.set("Выберите срез")

    # ── выбор среза ─────────────────────────────────────────────
    def _on_select(self, event=None):
        """При выборе среза — показать его детали."""
        selected = self.tree.selection()
        if not selected:
            self._clear_details()
            return

        values = self.tree.item(selected[0], "values")
        cut_id = str(values[-1]) if values else None
        cut_data = self._cuts_data.get(cut_id) if cut_id is not None else None
        if cut_data is None:
            self._clear_details()
            return

        self._clear_details()
        snapshot_id = cut_data["id"]
        assets = get_snapshot_assets(snapshot_id)
        account_name = cut_data.get("account_name") or "Не указан"
        portfolio_total = cut_data.get("portfolio_total_rub") or 0.0

        for asset in assets:
            name = asset["name"] or asset["ticker"]
            quantity = asset["quantity"] or 0
            price = asset["current_price"] or 0
            value = asset["value_rub"] or 0
            share = value / portfolio_total * 100 if portfolio_total else 0
            self.detail_tree.insert('', tk.END, values=(
                name,
                account_name,
                f"{quantity:.4f}",
                f"{price:.2f}",
                f"{value:.2f}",
                f"{share:.1f}%",
            ))

        apply_zebra(self.detail_tree)
        self.detail_summary_var.set(
            f"Позиций: {len(assets)} · Итого: {portfolio_total:.2f} ₽"
        )

    # ── сохранение среза ────────────────────────────────────────
    def _save_cut(self):
        """Сохранить срез портфеля."""
        from snapshot_guard import save_snapshot_full
        result = save_snapshot_full(self, self.status_var)
        if result is None:
            return  # отменено
        self.refresh()

    # ── удаление среза ──────────────────────────────────────────
    def _delete_cut(self):
        """Удалить выбранный срез."""
        selected = self.tree.selection()
        if not selected:
            messagebox.showwarning("Внимание", "Выберите срез для удаления")
            return

        values = self.tree.item(selected[0], "values")
        cut_id = str(values[-1]) if values else None
        cut_data = self._cuts_data.get(cut_id)
        if cut_data is None:
            messagebox.showerror("Ошибка", "Не удалось определить срез для удаления")
            return

        snapshot_id = cut_data.get("id")
        if not snapshot_id:
            messagebox.showerror("Ошибка", "Не удалось определить срез для удаления")
            return

        if not messagebox.askyesno(
                "Подтверждение",
                f"Удалить срез\n{cut_data['account_name']} от {cut_data['date']}?"):
            return

        self._remove_cut_from_db(snapshot_id, cut_data)
        messagebox.showinfo("Успех", "Срез удалён")
        self.refresh()

    def _remove_cut_from_db(self, snapshot_id, cut_data):
        """Удалить срез и все его детали из БД (ON DELETE CASCADE)."""
        with db_write() as conn:
            conn.execute("DELETE FROM snapshots WHERE id = ?", (snapshot_id,))
