"""Отладочная утилита: рендер QSS всех тем в файлы для просмотра.

Частью приложения не является и в datas PyInstaller не попадает.
Использование (из любого каталога):

    python tools/dump_qss.py [каталог_вывода]

Каталог вывода по умолчанию — C:\\WinTemp\\opencode (путь из плана этапа,
машинозависимый; переопределяется аргументом командной строки).
Для каждой темы themes/<имя>.json генерируется файл <имя>.qss.

Если после подстановки токенов остался символ '@' — в base.qss или в JSON
темы опечатка в имени токена: утилита напечатает конкретные остаточные
токены и завершится с кодом 1. Проверку запускаем руками при каждом
изменении шаблона или состава токенов (раздел 2.4 плана).
"""

import os
import re
import sys

# Плоский пакет: ui_theme_qt лежит в корне репозитория, а скрипт — в tools/,
# поэтому корень добавляем в sys.path (запуск из любого каталога).
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import ui_theme_qt  # noqa: E402

_DEFAULT_OUTDIR = r'C:\WinTemp\opencode'


def main(argv):
    outdir = argv[1] if len(argv) > 1 else _DEFAULT_OUTDIR
    os.makedirs(outdir, exist_ok=True)

    failures = []
    for name in ui_theme_qt.available_themes():
        qss = ui_theme_qt.generate_qss(name)
        path = os.path.join(outdir, name + '.qss')
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write(qss)
        if '@' in qss:
            leftovers = sorted(set(re.findall(r'@\w+', qss)))
            failures.append(name)
            print('[ОШИБКА] %s: не заменены токены %s -> %s' % (name, leftovers, path))
        else:
            print('[OK] %s: %d строк -> %s' % (name, qss.count('\n') + 1, path))

    if failures:
        print('Итог: ПРОВАЛ (%s) — проверьте base.qss и JSON тем: '
              'опечатки в именах токенов.' % ', '.join(failures))
        return 1
    print('Итог: все токены заменены во всех темах.')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
