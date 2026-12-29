"""Проверка актуальности данных и сохранение среза портфеля.

UI-часть перенесена на PySide6 (этапы 2.3 и 4 плана): прогресс обновления
цен — QDialog + QProgressBar + QThread-воркер с сигналами progress /
asset_error / done (прямых вызовов UI из потока нет, доставка queued);
диалог пропущенного месяца — QDialog; сообщения — QMessageBox. Бизнес-код
(проверки актуальности, _refresh_rates, цепочка save_snapshot_full) — без
изменений; в save_snapshot_full заменена только UI-обвязка:
messagebox -> QMessageBox, tk.StringVar -> статус-колбэк.
"""
from datetime import datetime, timedelta

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QMessageBox,
                               QProgressBar, QVBoxLayout)

import ofz
import ui_kit
from database import (
    get_connection, get_all_assets, update_asset_price, save_snapshot,
    get_latest_snapshot_month, _MONTH_NAMES, upsert_rate_history,
    get_disabled_tickers, set_ticker_disabled,
)
from api_client import (fetch_cbr_exchange_rates, fetch_price, is_connected,
                        _fetch_bond_static)

STALE_DAYS = 1


# ── Проверки актуальности ───────────────────────────────────────────

def _parse_date(s):
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(s.strip(), fmt)
        except (ValueError, TypeError):
            continue
    return None


def _is_stale(date_str):
    dt = _parse_date(date_str)
    if dt is None:
        return True
    return (datetime.now() - dt) > timedelta(days=STALE_DAYS)


def get_assets_update_date():
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT MAX(last_update) as mx FROM assets")
    row = cursor.fetchone()
    conn.close()
    return row["mx"] if row else None


def get_rates_update_date():
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT updated_at FROM settings WHERE setting_key = 'usd_rub_rate'")
    row = cursor.fetchone()
    conn.close()
    return row["updated_at"] if row else None


# ── Обновление данных ──────────────────────────────────────────────

def _refresh_rates():
    rates = fetch_cbr_exchange_rates()
    if not rates:
        return False
    today = datetime.now().strftime("%Y-%m-%d")
    conn = get_connection()
    cursor = conn.cursor()
    for key, cur in (("usd_rub_rate", "USD"), ("eur_rub_rate", "EUR"), ("cny_rub_rate", "CNY")):
        if cur in rates:
            val = str(round(rates[cur], 4))
            cursor.execute("""
                INSERT INTO settings (setting_key, setting_value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(setting_key) DO UPDATE SET setting_value = ?, updated_at = ?
            """, (key, val, today, val, today))
    conn.commit()
    conn.close()
    # Точка истории за текущий месяц (перезапись точки того же месяца)
    for cur in ("USD", "EUR", "CNY"):
        if cur in rates:
            try:
                upsert_rate_history(cur, rates[cur])
            except Exception:
                pass
    return True


# ── Окно прогресса обновления цен ──────────────────────────────────

class _PriceRefreshDialog(QDialog):
    """Всплывающее окно с прогресс-баром для обновления цен (Qt).

    Аналог tk-Toplevel: фиксированный размер, модальное; закрытие крестиком,
    Alt+F4 и Esc запрещено до завершения обновления (closeEvent/reject
    игнорируются — в tk то же делал protocol("WM_DELETE_WINDOW")).
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Обновление цен активов")
        self.setFixedSize(450, 120)
        self.setWindowModality(Qt.ApplicationModal)
        # Запретить закрытие окна крестиком во время обновления
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowCloseButtonHint)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        layout.addWidget(QLabel("Обновление текущих цен с Московской биржи..."))

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)  # как у ttkbootstrap Progressbar
        layout.addWidget(self.progress)

        self.status_label = ui_kit.MutedLabel("Ожидание...")
        layout.addWidget(self.status_label)

        self.total = 0
        self.count = 0

    def set_range(self, total):
        self.total = total
        self.count = 0

    def set_progress(self, ticker, price):
        # В tk метод назывался update(); в Qt имя update() занято
        # QWidget.update() (перерисовка) — переименован, чтобы не затенять.
        self.count += 1
        if self.total > 0:
            self.progress.setValue(int(self.count / self.total * 100))
        self.status_label.setText(f"[{self.count}/{self.total}] {ticker}: {price:.2f}")

    def set_error(self, ticker):
        self.count += 1
        if self.total > 0:
            self.progress.setValue(int(self.count / self.total * 100))
        self.status_label.setText(f"[{self.count}/{self.total}] {ticker}: не найдено")

    def closeEvent(self, event):
        event.ignore()  # во время обновления окно не закрывается (как в tk)

    def reject(self):
        pass  # Esc не закрывает окно во время обновления


# ── Обновление цен с прогрессом (QThread-воркер, этап 4) ───────────


class _SnapshotPriceWorker(QThread):
    """Фоновый поток обновления цен для прогресс-диалога (этап 4).

    Сетевые запросы и запись цен — в потоке; UI не трогается: результаты
    доставляются только сигналами (queued-доставка в главный поток).
    Прерывание — requestInterruption(), проверяется перед каждым активом.
    """

    progress = Signal(str, float)   # (тикер, цена) — успешно обновлён
    asset_error = Signal(str)       # тикер — не найден / ошибка запроса
    done = Signal(int, int)         # (success, not_found)

    def __init__(self, assets, disabled_set, parent=None):
        super().__init__(parent)
        self._assets = assets
        self._disabled_set = disabled_set

    def run(self):
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        success = not_found = 0
        for asset in self._assets:
            if self.isInterruptionRequested():
                return
            # Тикеры с флагом «Выкл» не запрашиваем (например, погашенные облигации)
            if asset["ticker"] in self._disabled_set:
                continue
            try:
                price, error = fetch_price(asset["ticker"], asset["asset_type"])
                if price is not None:
                    # YTM и дата погашения для «Спреда к ОФЗ» (часть 2 плана):
                    # на этом пути статика облигации запрашивается дополнительно
                    # (+1 запрос на облигацию); ошибки тихие — try/except ниже,
                    # на счётчики success/not_found и прогресс не влияют.
                    ytm = matdate = None
                    if asset["asset_type"] == "облигация":
                        try:
                            static = _fetch_bond_static(asset["ticker"])
                            if static:
                                ytm = static.get("ytm")
                                matdate = static.get("matdate")
                        except Exception:
                            pass
                    update_asset_price(asset["id"], price, now,
                                       ytm=ytm, matdate=matdate)
                    success += 1
                    self.progress.emit(asset["ticker"], price)
                else:
                    if error == "not_found":
                        # Бумага снята с торгов — исключаем из дальнейших обновлений
                        set_ticker_disabled(asset["ticker"], True)
                    not_found += 1
                    self.asset_error.emit(asset["ticker"])
            except Exception:
                not_found += 1
                self.asset_error.emit(asset["ticker"])
        # Эталонные ОФЗ (часть 1 плана «Спред к ОФЗ»): тот же тихий вызов,
        # что и в assets_view._PriceFetchWorker; ошибки — только в консоль
        ofz.update_ofz_data()
        self.done.emit(success, not_found)


def _refresh_prices_with_progress(parent, set_status=None):
    """Асинхронно обновить цены всех активов с модальным прогресс-баром.

    Паттерн (этап 4): QThread-воркер с сигналами progress / asset_error /
    done. dialog.exec() даёт вложенный цикл событий — сигналы доставляются
    в UI-поток, UI отзывчив, окно можно перетаскивать; прямых вызовов UI
    из потока нет (аналог wait_window() в tk).

    Args:
        parent: родительский виджет Qt для диалога.
        set_status: вызываемый статус-колбэк text -> None (опционально).

    Returns:
        (success, not_found, completed: bool)
    """
    if not is_connected():
        if set_status:
            set_status("Нет интернета. Цены не обновлены.")
        return 0, 0, False

    assets = get_all_assets()
    if not assets:
        return 0, 0, True

    total = len(assets)
    progress_dialog = _PriceRefreshDialog(parent)
    progress_dialog.set_range(total)

    result = {'done': False, 'success': 0, 'not_found': 0}

    def on_progress(ticker, price):
        progress_dialog.set_progress(ticker, price)

    def on_error(ticker):
        progress_dialog.set_error(ticker)

    def on_done(success, not_found):
        result['done'] = True
        result['success'] = success
        result['not_found'] = not_found
        progress_dialog.accept()

    worker = _SnapshotPriceWorker(assets, get_disabled_tickers())
    worker.progress.connect(on_progress)
    worker.asset_error.connect(on_error)
    worker.done.connect(on_done)
    worker.finished.connect(worker.deleteLater)
    worker.start()

    # exec() крутит вложенный цикл событий до accept() в on_done —
    # UI отзывчив, сигналы воркера доставляются в главный поток (queued).
    progress_dialog.exec()

    success = result['success']
    not_found = result['not_found']
    if set_status:
        set_status(f"Цены обновлены: {success} успешно, {not_found} не найдено")

    return success, not_found, True


# ── Диалог пропуска предыдущего месяца ────────────────────────────


class _MissingMonthDialog(QDialog):
    """Диалог «Нет среза за {месяц}. Создать его сейчас?» (Qt).

    choice: 'previous' (создать за прошлый месяц), 'current' (пропустить —
    создать за текущий), 'cancel' (Отмена) или None (закрыт крестиком —
    в tk то же самое трактуется как пропуск).
    """

    def __init__(self, parent, month_name):
        super().__init__(parent)
        self.choice = None
        current_month = _MONTH_NAMES[datetime.now().month - 1]

        self.setWindowTitle("Пропущен срез")
        self.setWindowModality(Qt.ApplicationModal)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 15, 20, 12)
        layout.setSpacing(8)

        layout.addWidget(QLabel(f"Нет среза за {month_name}. Создать его сейчас?"))

        hint = ui_kit.MutedLabel(
            "(Сохранится текущее состояние портфеля с датой конца месяца.)")
        hint.setWordWrap(True)
        hint.setMaximumWidth(370)  # аналог wraplength=370 в tk
        layout.addWidget(hint)

        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        prev_btn = ui_kit.make_button(
            f"Да, за {month_name}", 'success',
            lambda: self._choose('previous'))
        prev_btn.setMinimumWidth(160)  # ~width=20 символов в tk
        cur_btn = ui_kit.make_button(
            f"За текущий ({current_month})", 'info',
            lambda: self._choose('current'))
        cur_btn.setMinimumWidth(160)
        cancel_btn = ui_kit.make_button(
            "Отмена", 'danger', lambda: self._choose('cancel'))
        cancel_btn.setMinimumWidth(100)  # ~width=12 символов в tk
        buttons.addWidget(prev_btn)
        buttons.addWidget(cur_btn)
        buttons.addWidget(cancel_btn)
        buttons.addStretch(1)
        layout.addLayout(buttons)

    def _choose(self, value):
        self.choice = value
        self.accept()


def _ask_missing_month_dialog(parent, month_name):
    """Диалог «Нет среза за {month_name}. Создать?».

    Возвращает 'previous' (создать за прошлый месяц),
    'current' (пропустить — создать за текущий) или 'cancel' (отмена).
    """
    dialog = _MissingMonthDialog(parent, month_name)
    dialog.exec()
    return dialog.choice


# ── Основная функция ──────────────────────────────────────────────

def save_snapshot_full(parent, set_status=None):
    """
    Проверить актуальность данных, обновить если нужно, сохранить срез.

    Args:
        parent: родительский виджет Qt для диалогов.
        set_status: вызываемый статус-колбэк text -> None (опционально;
                    в tk передавали tk.StringVar — здесь callable).

    Returns:
        (accounts_count, total_portfolio) при успехе,
        None если отменено пользователем.
    """
    # 0) Проверка пропущенного предыдущего месяца
    today = datetime.now().date()
    prev_year = today.year - 1 if today.month == 1 else today.year
    prev_month = 12 if today.month == 1 else today.month - 1
    prev_ym = f"{prev_year:04d}-{prev_month:02d}"

    latest_ym = get_latest_snapshot_month()
    target_ym = None
    if latest_ym is None or latest_ym < prev_ym:
        month_name = _MONTH_NAMES[prev_month - 1]
        choice = _ask_missing_month_dialog(parent, month_name)
        if choice == 'cancel':
            return None
        if choice == 'previous':
            target_ym = prev_ym

    # Проверки актуальности — только для текущего месяца (не для бэкфилла)
    if not target_ym:
        # 1) Цены активов
        assets_date = get_assets_update_date()
        if _is_stale(assets_date):
            date_display = assets_date[:10] if assets_date else "никогда"
            if QMessageBox.question(
                parent,
                "Устаревшие цены",
                f"Цены активов не обновлялись более {STALE_DAYS} дней\n"
                f"(последнее обновление: {date_display}).\n\n"
                f"Обновить цены перед сохранением среза?",
            ) != QMessageBox.Yes:
                return None

            _refresh_prices_with_progress(parent, set_status)
            # Обновить таблицу активов сразу после обновления цен
            if hasattr(parent, 'refresh'):
                try:
                    parent.refresh()
                except Exception:
                    pass

        # 2) Курсы валют — авто-обновление без диалога (один быстрый запрос к ЦБ РФ)
        rates_date = get_rates_update_date()
        if _is_stale(rates_date):
            _refresh_rates()

        # 2b) Эталонные ОФЗ — свежий YTM на момент месячного среза (нужен
        # части 2 плана «Спред к ОФЗ»); тихий вызов без диалога, по образцу
        # _refresh_rates(): ошибки только в консоль, сохранение среза не мешает
        ofz.update_ofz_data()

    # 3) Сохранение
    try:
        accounts_count, total_portfolio = save_snapshot(target_ym=target_ym)
        if accounts_count == 0:
            return 0, 0.0

        if target_ym:
            try:
                yr, mo = int(target_ym[:4]), int(target_ym[5:7])
            except ValueError:
                yr, mo = datetime.now().year, datetime.now().month
            display_month_name = _MONTH_NAMES[mo - 1]
            display_ym = target_ym
        else:
            display_month_name = _MONTH_NAMES[datetime.now().month - 1]
            display_ym = datetime.now().strftime("%Y-%m")

        QMessageBox.information(
            parent,
            "Успех",
            f"Срез на {display_month_name} сохранён\n"
            f"Счетов: {accounts_count}\n"
            f"Итого портфель: {total_portfolio:.2f} ₽",
        )

        if set_status:
            set_status(f"Срез на {display_ym}: {accounts_count} счетов, {total_portfolio:.2f} ₽")

        return accounts_count, total_portfolio
    except Exception as e:
        QMessageBox.critical(parent, "Ошибка", f"Не удалось сохранить срез: {e}")
        return None
