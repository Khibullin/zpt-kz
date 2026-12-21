"""Update an existing PC installation under its lock, then run both stages."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import json

FILES = ('agent.py', 'kaspi_http.py', 'card_details.py', 'recovery.py', 'update_and_run.py',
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


def launch(root, target):
    """Also supervise a manually started child, outside Task Scheduler."""
    from agent import write_json
    for attempt in range(4):
        code=subprocess.call([sys.executable,'-u',str(root/target)],cwd=root)
        if code==0 or code in (130,-1073741510,3221225786):
            return code
        path=root/'recovery.json'
        state=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
        if state.get('status') in ('stopped','exhausted','cancelled') or attempt==3:
            write_json(root/'launcher.json',{'status':'stopped','exit_code':code,'restarts':attempt})
            return code
        write_json(root/'launcher.json',{'status':'waiting','exit_code':code,'restarts':attempt+1})
        print('Процесс завершился аварийно. Продолжу автоматически через 5 минут...',flush=True)
        time.sleep(300)
    return 1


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
        deadline=time.monotonic()+7200
        while True:
            try:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic()>=deadline:
                    raise RuntimeError('Сбор всё ещё работает; обновление не применено')
                print('Дождусь завершения текущего сбора и обновлю автоматически...',flush=True)
                time.sleep(30)
        install_files(Path(__file__).resolve().parent, root)
        from recovery import configure_task
        configure_task(root)
    # Existing key and scheduled task stay in place. The scheduled task already
    # points to agent.py, which now performs both stages under a single lock.
    target='card_details.py' if '--details' in sys.argv else 'agent.py'
    return launch(root,target)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as exc:
        print('Запуск не завершён: ' + str(exc), flush=True)
        sys.exit(1)


