"""Эталонная корзина ОФЗ: автоподбор, обновление YTM и спред (части 1–2
плана «Спред к ОФЗ»).

Эталонная корзина — рублёвые ОФЗ-ПД (постоянный купон) с доски TQOB («гос.
облигации») Мосбиржи с целевыми сроками 1 / 3 / 5 / 10 лет. История YTM —
одна точка на пару (целевой срок, месяц 'YYYY-MM'), как у курсов валют
(currency_rate_history): повторный прогон в том же месяце перезаписывает
точку. Спред к ОФЗ (benchmark_ytm / bond_spread — часть 2) в БД не хранится:
считается на лету при отрисовке колонки «Спред к ОФЗ» во «Активах».

Точка входа для воркеров обновления цен — update_ofz_data()
(assets_view._PriceFetchWorker и snapshot_guard._SnapshotPriceWorker).
Ошибки сети по ОФЗ тихие: только лог в консоль с префиксом [OFZ], без
диалогов и статусов. select_basket() / benchmark_ytm() / bond_spread() —
чистые функции (без сети и БД), тестируются офлайн по фикстуре.
"""

import calendar
from datetime import date, datetime

from api_client import fetch_ofz_universe
from database import get_ofz_basket, save_ofz_basket, update_ofz_ytm

# Целевые сроки подбора эталона, лет
TARGET_TERMS = (1, 3, 5, 10)
# Минимальный срок до погашения: бумаги ближе не попадают в корзину
MIN_MONTHS = 6


def _add_months(d, months):
    """Дата d плюс months месяцев (день укорачивается до конца месяца)."""
    year = d.year + (d.month - 1 + months) // 12
    month = (d.month - 1 + months) % 12 + 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def _add_years(d, years):
    """Дата d плюс years лет (29 февраля скатывается на 28-е)."""
    try:
        return d.replace(year=d.year + years)
    except ValueError:
        return d.replace(year=d.year + years, day=28)


def _parse_matdate(s):
    """'YYYY-MM-DD' → date; None при невалидной дате."""
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


def select_basket(universe, today=None):
    """Подобрать эталонную корзину из universe TQOB (чистая функция).

    Фильтры:
    - погашение не раньше today + MIN_MONTHS месяцев (ТЗ);
    - ликвидность (решение А): YTM > 0 — иначе в корзину попадает бумага
      с «нулевой» доходностью и снапшот будет пустым;
    - только ОФЗ-ПД (решение А): YTM флоатеров ОФЗ-ПК несопоставим с YTM
      корпоративных облигаций, а спред части 2 считается по YTM.

    Для каждой цели — бумага с минимальным |MATDATE − (today + N лет)|;
    при равных разницах — более раннее погашение.

    Args:
        universe: список строк api_client.fetch_ofz_universe()
            ({secid, name, secname, matdate, ytm});
        today: «сегодня» (date); по умолчанию date.today().

    Returns:
        dict: целевой срок (лет) → {secid, name, matdate}. Если по какой-то
        цели кандидатов нет — цель пропускается (лог), корзина из остальных.
    """
    today = today or date.today()
    min_matdate = _add_months(today, MIN_MONTHS)

    candidates = []
    for b in universe:
        matdate = _parse_matdate(b.get("matdate"))
        if matdate is None or matdate < min_matdate:
            continue  # пустая/невалидная дата или погашение ближе 6 месяцев
        ytm = b.get("ytm")
        if ytm is None or ytm <= 0:
            continue  # решение А: ликвидность
        if not str(b.get("secname") or "").startswith("ОФЗ-ПД"):
            continue  # решение А: только бумаги с постоянным купоном
        candidates.append((matdate, b))

    basket = {}
    for term in TARGET_TERMS:
        target = _add_years(today, term)
        best_key = None
        best_bond = None
        for matdate, b in candidates:
            # Минимизация |MATDATE − целевая дата|; при равенстве —
            # более раннее погашение (второй элемент кортежа)
            key = (abs((matdate - target).days), matdate)
            if best_key is None or key < best_key:
                best_key = key
                best_bond = b
        if best_bond is None:
            print(f"[OFZ] Нет кандидатов для целевого срока {term} лет — пропуск")
            continue
        basket[term] = {
            "secid": best_bond["secid"],
            "name": best_bond.get("name", ""),
            "matdate": best_bond["matdate"],
        }
    return basket


def benchmark_ytm(basket, years):
    """YTM эталонной кривой ОФЗ для срока years лет (чистая функция).

    Args:
        basket: строки ofz_basket (dict или sqlite3.Row с ключами
            target_term / current_ytm).
        years: срок до погашения облигации в годах (дробный).

    Правила (ТЗ части 2, п. 2):
    1. точки — строки с не-None current_ytm, по возрастанию срока;
       пусто → None (эталона нет — колонка будет пустой);
    2. clamp: короче минимального срока — ближайшая точка (1 год),
       длиннее максимального — точка 10 лет; экстраполяции по наклону нет;
    3. между соседними точками — линейная интерполяция; единственная
       точка — она;
    4. неполная корзина (цель пропущена подборщиком) — интерполяция
       между фактическими соседями.
    """
    points = sorted(
        ((row["target_term"], row["current_ytm"]) for row in basket
         if row["current_ytm"] is not None),
        key=lambda p: p[0])
    if not points:
        return None
    if years <= points[0][0]:
        return points[0][1]    # clamp: короче 1 года — точка 1 года
    if years >= points[-1][0]:
        return points[-1][1]   # clamp: длиннее 10 лет — точка 10 лет
    for (t1, y1), (t2, y2) in zip(points, points[1:]):
        if t1 <= years <= t2:
            return y1 + (y2 - y1) * (years - t1) / (t2 - t1)
    return None  # недостижимо: years гарантированно внутри [min, max]


def bond_spread(bond_ytm, matdate, basket, today=None):
    """Спред облигации к эталонной кривой ОФЗ, п.п. (чистая функция).

    Спред = YTM облигации − YTM эталона (benchmark_ytm) для срока до
    погашения этой облигации. Любой вход отсутствует (YTM, matdate,
    корзина) → None — колонка «Спред к ОФЗ» пустая, без ошибок
    (ТЗ части 2, пп. 1, 6).

    Args:
        bond_ytm: YTM облигации, % (float); None → спреда нет.
        matdate: 'YYYY-MM-DD' — дата погашения облигации.
        basket: строки ofz_basket (как у benchmark_ytm).
        today: «сегодня» (date); по умолчанию date.today().

    Returns:
        float — спред в процентных пунктах; None — данных не хватает.
    """
    if bond_ytm is None or not basket:
        return None
    mat = _parse_matdate(matdate)
    if mat is None:
        return None
    today = today or date.today()
    years = (mat - today).days / 365.25
    ref = benchmark_ytm(basket, years)
    if ref is None:
        return None
    return bond_ytm - ref


def update_ofz_data():
    """Обновить эталонные ОФЗ: корзина + точки YTM за текущий месяц.

    Единственная точка входа для воркеров обновления цен. Идемпотентна:
    повторный прогон в том же месяце перезаписывает точки (как у курсов
    валют). Пересборка корзины — только если бумага исчезла с TQOB
    (погашена/снята с торгов) или корзина пуста; дрейф срока пересборку
    не триггерит: бумага остаётся эталоном, пока торгуется.

    Returns:
        True — корзина и YTM обновлены; False — ISS недоступен или ответ
        пуст (тихий лог, последний снапшот остаётся нетронутым).
    """
    try:
        universe = fetch_ofz_universe()
        if universe is None:
            print("[OFZ] ISS недоступен — корзина ОФЗ не обновлена")
            return False
        if not universe:
            print("[OFZ] Пустой ответ TQOB — корзина не обновлена")
            return False

        by_secid = {b["secid"]: b for b in universe}
        basket = get_ofz_basket()

        # Пересборка: корзина пуста или какой-то её secid отсутствует
        # в ответе (бумага погашена/снята с торгов)
        if not basket or any(row["secid"] not in by_secid for row in basket):
            selected = select_basket(universe)
            save_ofz_basket(selected)
            print("[OFZ] Корзина пересобрана: " + ", ".join(
                f"{term} лет — {info['secid']}"
                for term, info in selected.items()))
            basket = get_ofz_basket()

        # YTM каждой строки корзины; None — точку не пишем, старое
        # current_ytm не трогаем
        for row in basket:
            bond = by_secid.get(row["secid"])
            if bond is not None and bond.get("ytm") is not None:
                update_ofz_ytm(row["target_term"], row["secid"], bond["ytm"])
            else:
                print(f"[OFZ] {row['secid']}: нет YTM в ответе — точка не записана")
        return True
    except Exception as exc:
        print(f"[OFZ] Ошибка обновления данных ОФЗ: {exc}")
        return False
