"""Update an existing PC installation under its lock, then run both stages."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

FILES = ('agent.py', 'kaspi_http.py', 'card_details.py', 'update_and_run.py',
         'RUN_NOW.cmd', 'README_RU.txt')


def install_files(source, root):
    # Validate the entire package before touching the installed code.
    for name in FILES:
        if not (source / name).is_file():
            raise RuntimeError('В архиве отсутствует файл: ' + name)
    for name in FILES:
        if (source / name).resolve() != (root / name).resolve():
            temporary = root / (name + '.update')
            shutil.copy2(source / name, temporary)
            os.replace(temporary, root / name)


def main():
    if os.name != 'nt':
        raise RuntimeError('Запустите на подключённом Windows-компьютере')
    import msvcrt
    root = Path(os.environ['LOCALAPPDATA']) / 'KaspiMonitor107'
    if not (root / 'connection.dpapi').exists():
        raise RuntimeError('Сначала подключите сборщик через SETUP_AUTO.cmd')
    with (root / 'agent.lock').open('a+b') as lock:
        if lock.seek(0, 2) == 0:
            lock.write(b'0'); lock.flush()
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise RuntimeError('Сбор уже идёт. Дождитесь завершения и запустите RUN_NOW.cmd снова')
        install_files(Path(__file__).resolve().parent, root)
    # Existing key and scheduled task stay in place. The scheduled task already
    # points to agent.py, which now performs both stages under a single lock.
    target='card_details.py' if '--details' in sys.argv else 'agent.py'
    return subprocess.call([sys.executable, '-u', str(root / target)], cwd=root)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as exc:
        print('Запуск не завершён: ' + str(exc), flush=True)
        sys.exit(1)

