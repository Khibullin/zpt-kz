"""Windows PC agent. Collects observations; has no price/stock mutation endpoint."""
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone, timedelta
import hashlib
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid
import requests
from recovery import RetryableError

BASE = 'https://zpt.kz/office/repricer/pc-collector/'
ROOT = Path(__file__).resolve().parent
TASK_NAME = 'KaspiMonitor107Almaty'


class Blob(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_char))]


def protect(data, decrypt=False):
    if os.name != 'nt':
        raise RuntimeError('Windows is required for encrypted credentials')
    source_buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(source_buffer, ctypes.POINTER(ctypes.c_char)))
    target = Blob()
    crypt = ctypes.WinDLL('crypt32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    func = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    func.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                     ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    func.restype = wintypes.BOOL
    if not func(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        kernel.LocalFree(ctypes.cast(target.data, ctypes.c_void_p))


def write_json(path, data):
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False), encoding='utf-8')
    os.replace(temp, path)


def api(token, endpoint, payload=None):
    # Fixed HTTPS origin. Never follow redirects carrying a collector credential.
    delays = (10, 20, 40, 60, 60)
    for attempt in range(len(delays) + 1):
        try:
            result = requests.request('GET' if payload is None else 'POST', BASE + endpoint,
                headers={'Authorization': 'Bearer ' + token, 'Accept': 'application/json'},
                json=payload, timeout=(10, 120), allow_redirects=False)
            if result.status_code in (500, 502, 503, 504) and attempt < len(delays):
                logging.warning('Site temporarily unavailable (HTTP %s); retry in %ss',
                                result.status_code, delays[attempt])
                time.sleep(delays[attempt])
                continue
            if result.status_code != 200:
                if result.status_code in (500, 502, 503, 504):
                    raise RetryableError('Site API HTTP '+str(result.status_code))
                raise RuntimeError('Site API HTTP ' + str(result.status_code))
            return result.json()
        except requests.RequestException as exc:
            if isinstance(exc,requests.exceptions.SSLError):
                raise RuntimeError('Site TLS verification failed; stopped') from exc
            if attempt == len(delays):
                raise RetryableError('Site connection failed; result retained locally') from None
            time.sleep(delays[attempt])


def build_payload(manifest, folder):
    from kaspi_http import read_json, reusable, load_products, sha
    data, cards, _ = load_products(folder.parent / 'input.json')
    progress = read_json(folder / 'progress.json')
    records = progress['records']
    if set(records) != set(cards) or any(not reusable(records[cid], cards[cid], 60) for cid in cards):
        raise ValueError('Incomplete pass: previous site snapshot preserved')
    coverage = read_json(folder / 'coverage.json')
    offers = read_json(folder / 'offers.json')
    # Preserve raw pages locally and bind the published snapshot to their checkpoint.
    evidence = (folder / 'progress.json').read_bytes()
    snapshot = {'summary': {'source_archive': 'progress.json',
                            'source_archive_sha256': sha(evidence)},
        'products': coverage['products'],
        'cards': [{'card_id': cid, 'url': cards[cid]['url'],
                   'seller_count': r['reported_total'], 'checked_at': r['checked_at'],
                   'offers_complete': r['offers_complete']} for cid, r in records.items()],
        'offers': offers}
    return {'batch_id': manifest['batch_id'], 'source_sha256': manifest['source_sha256'],
            'monitoring_snapshot': snapshot}


def run():
    token = protect((ROOT / 'connection.dpapi').read_bytes(), decrypt=True).decode()
    # Retry an unacknowledged upload without recollecting Kaspi first.
    pending = ROOT / 'pending.json'
    if pending.exists():
        payload = json.loads(pending.read_text(encoding='utf-8'))
        current = api(token, 'manifest/')
        dates = [datetime.fromisoformat(c['checked_at']) for c in payload['monitoring_snapshot']['cards']]
        fresh = dates and min(dates) > datetime.now(timezone.utc) - timedelta(hours=6)
        if (fresh and payload['batch_id'] == current['batch_id']
                and payload['source_sha256'] == current['source_sha256']):
            try:
                receipt = api(token, 'observations/', payload)
                if receipt.get('saved') != 107:
                    raise RuntimeError('Site did not acknowledge all 107 products')
                logging.info('Previous upload acknowledged: 107 products')
                pending.unlink()
                return current
            except RuntimeError as exc:
                if 'HTTP 409' not in str(exc):
                    raise
                logging.warning('Site has a newer snapshot or ACTIVE; collecting again')
        else:
            logging.warning('Previous upload obsolete; retained in run directory, collecting again')
        pending.unlink()
    manifest = api(token, 'manifest/')
    if manifest['city_id'] != '750000000' or len(manifest['products']) != 107:
        raise ValueError('Expected exactly 107 products / Almaty')
    status = {'batch_id': manifest['batch_id'], 'source_sha256': manifest['source_sha256']}
    checkpoint=ROOT/'price_resume.json'
    parent=None
    if checkpoint.exists():
        saved=json.loads(checkpoint.read_text(encoding='utf-8'))
        candidate=Path(saved['parent'])
        if (saved.get('manifest')==manifest and candidate.resolve().is_relative_to((ROOT/'output').resolve())
                and (candidate/'input.json').is_file()):
            parent=candidate
    if parent is None:
        parent = ROOT / 'output' / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8])
        parent.mkdir(parents=True)
        write_json(parent / 'input.json', manifest)
        write_json(checkpoint,{'parent':str(parent),'manifest':manifest})
    api(token, 'observations/', dict(status, status='running', complete_cards=0))
    try:
        existing=list((parent/'runs').glob('*/progress.json'))
        command=[sys.executable,str(ROOT/'kaspi_http.py'),'--input',str(parent/'input.json'),'--output',str(parent/'runs')]
        if len(existing)==1:
            command.extend(['--resume',str(existing[0].parent)])
            logging.info('Продолжаю сбор цен по сохранённым карточкам')
        with (parent / 'collector.log').open('a', encoding='utf-8') as log:
            completed = subprocess.run(command,
                stdout=log, stderr=subprocess.STDOUT, check=False)
        folders = list((parent / 'runs').iterdir())
        if completed.returncode != 0 or len(folders) != 1:
            if 'Another price worker holds the OS lock' in (parent/'collector.log').read_text(encoding='utf-8')[-2000:]:
                raise RetryableError('Предыдущий процесс ещё завершает сбор; подожду освобождения блокировки')
            for progress_file in (parent/'runs').glob('*/progress.json'):
                records=json.loads(progress_file.read_text(encoding='utf-8'))['records']
                failed=[r for r in records.values() if not r.get('offers_complete')]
                hard=any(not r.get('retryable') and r.get('status')!='PARTIAL' for r in failed)
                if not hard and any(r.get('retryable') or r.get('status')=='PARTIAL' for r in failed):
                    raise RetryableError('Временная ошибка сбора цен; продолжу по сохранённым карточкам')
            if completed.returncode not in (0,2):
                raise RetryableError('Процесс сбора цен прерван; продолжу по сохранённым карточкам')
            raise RuntimeError('Kaspi pass not complete; inspect collector.log')
        folder = folders[0]
        # build_payload expects the manifest beside the run folder's parent.
        manifest_path = folder.parent / 'input.json'
        write_json(manifest_path, manifest)
        payload = build_payload(manifest, folder)
        write_json(folder / 'site_payload.json', payload)
        write_json(pending, payload)
        receipt = api(token, 'observations/', payload)
        if receipt.get('saved') != 107 or receipt.get('prices_changed') is not False or receipt.get('stocks_changed') is not False:
            raise RuntimeError('Unexpected site acknowledgement')
        write_json(folder / 'site_receipt.json', receipt)
        pending.unlink()
        checkpoint.unlink(missing_ok=True)
        logging.info('Uploaded all 107 products; prices and stock unchanged')
        write_json(ROOT / 'last_run.json', {'status':'complete', 'at':datetime.now(timezone.utc).isoformat(),
                                          'folder':str(folder), 'receipt':receipt})
        return manifest
    except Exception as exc:
        complete_cards = 0
        for progress_file in parent.glob('runs/*/progress.json'):
            progress = json.loads(progress_file.read_text(encoding='utf-8'))
            complete_cards = sum(r.get('offers_complete') is True for r in progress['records'].values())
        try:
            api(token, 'observations/', dict(status, status='failed', complete_cards=complete_cards,
                                             note=str(exc)[:300]))
        except Exception:
            logging.error('Could not report failure to site; see local log')
        raise


def run_pipeline():
    pipeline=ROOT/'pipeline.json'
    state=json.loads(pipeline.read_text(encoding='utf-8')) if pipeline.exists() else {}
    continuing=state.get('status')=='running' and state.get('phase')=='details'
    if continuing:
        token=protect((ROOT/'connection.dpapi').read_bytes(),decrypt=True).decode()
        manifest=api(token,'manifest/')
        if manifest!=state.get('manifest'):
            raise RuntimeError('ACTIVE изменился; старую проверку автоматически продолжать нельзя')
        logging.info('Цены уже переданы. Продолжаю только характеристики')
    else:
        logging.info('Этап 1/2: сбор цен и продавцов')
        manifest = run()
        write_json(pipeline,{'status':'running','phase':'details','manifest':manifest})
    logging.info('Этап 2/2: сбор характеристик карточек')
    # The outer agent lock covers both stages. Do not call card_details.main(),
    # which would try to acquire that same lock again.
    from card_details import collect
    try:
        collect(manifest=manifest, **({'resume':True} if continuing else {}))
    except Exception as exc:
        path = ROOT / 'last_run.json'
        state = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
        state.update(status='characteristics_failed', prices_status='complete',
                     at=datetime.now(timezone.utc).isoformat(), reason=str(exc))
        write_json(path, state)
        raise
    result = json.loads((ROOT / 'last_run.json').read_text(encoding='utf-8')) if (ROOT/'last_run.json').exists() else {}
    result.update(status='complete', characteristics_status='complete',
                  completed_at=datetime.now(timezone.utc).isoformat())
    write_json(ROOT / 'last_run.json', result)
    write_json(pipeline,{'status':'complete','phase':'complete'})
    logging.info('Готово: цены и характеристики переданы на сайт')


def main():
    (ROOT / 'logs').mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s',
        handlers=[logging.FileHandler(ROOT/'logs'/'agent.log', encoding='utf-8'), logging.StreamHandler()])
    # Windows releases the OS file lock on process exit, including forced termination.
    import msvcrt
    with (ROOT / 'agent.lock').open('a+b') as lock:
        if lock.seek(0, 2) == 0:
            lock.write(b'0'); lock.flush()
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            logging.info('Another collection is running')
            return 0
        try:
            write_json(ROOT / 'last_run.json', {'status': 'running',
                       'at': datetime.now(timezone.utc).isoformat()})
            from recovery import run as recover
            marker=ROOT/'pipeline_job.json'
            job=json.loads(marker.read_text(encoding='utf-8')) if marker.exists() else {}
            if job.get('status')!='running':
                job={'status':'running','key':uuid.uuid4().hex}
                write_json(marker,job)
            recover(run_pipeline,ROOT,'pipeline:'+job['key'])
            write_json(marker,{'status':'complete','key':job['key']})
            return 0
        except Exception as exc:
            logging.error('%s: %s', type(exc).__name__, exc)
            if 'marker' in locals() and 'job' in locals():
                write_json(marker,{'status':'stopped','key':job.get('key')})
            previous = ROOT / 'last_run.json'
            state = json.loads(previous.read_text(encoding='utf-8')) if previous.exists() else {}
            if state.get('status') != 'characteristics_failed':
                write_json(previous, {'status':'failed','at':datetime.now(timezone.utc).isoformat(),
                                     'reason':str(exc)})
            # Controlled failures are recorded, not multiplied by Task Scheduler.
            # Unexpected process exits are restarted by Windows with the same budget.
            return 0
        except KeyboardInterrupt:
            logging.info('Остановлено пользователем; прогресс сохранён')
            if 'marker' in locals() and 'job' in locals():
                write_json(marker,{'status':'cancelled','key':job.get('key')})
            return 0


if __name__ == '__main__':
    sys.exit(main())


