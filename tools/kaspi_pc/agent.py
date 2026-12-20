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
                raise RuntimeError('Site API HTTP ' + str(result.status_code))
            return result.json()
        except requests.RequestException:
            if attempt == len(delays):
                raise RuntimeError('Site connection failed; result retained locally') from None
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
        dates = [datetime.fromisoformat(o['checked_at']) for o in payload['monitoring_snapshot']['offers']]
        fresh = dates and min(dates) > datetime.now(timezone.utc) - timedelta(hours=6)
        if (fresh and payload['batch_id'] == current['batch_id']
                and payload['source_sha256'] == current['source_sha256']):
            try:
                receipt = api(token, 'observations/', payload)
                if receipt.get('saved') != 107:
                    raise RuntimeError('Site did not acknowledge all 107 products')
                logging.info('Previous upload acknowledged: 107 products')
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
    parent = ROOT / 'output' / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8])
    parent.mkdir(parents=True)
    write_json(parent / 'input.json', manifest)
    api(token, 'observations/', dict(status, status='running', complete_cards=0))
    try:
        with (parent / 'collector.log').open('w', encoding='utf-8') as log:
            completed = subprocess.run([sys.executable, str(ROOT / 'kaspi_http.py'),
                '--input', str(parent / 'input.json'), '--output', str(parent / 'runs')],
                stdout=log, stderr=subprocess.STDOUT, check=False)
        folders = list((parent / 'runs').iterdir())
        if completed.returncode != 0 or len(folders) != 1:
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
    logging.info('Этап 1/2: сбор цен и продавцов')
    manifest = run()
    logging.info('Этап 2/2: сбор характеристик карточек')
    # The outer agent lock covers both stages. Do not call card_details.main(),
    # which would try to acquire that same lock again.
    from card_details import collect
    try:
        collect(manifest=manifest)
    except Exception as exc:
        path = ROOT / 'last_run.json'
        state = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
        state.update(status='characteristics_failed', prices_status='complete',
                     at=datetime.now(timezone.utc).isoformat(), reason=str(exc))
        write_json(path, state)
        raise
    result = json.loads((ROOT / 'last_run.json').read_text(encoding='utf-8'))
    result.update(status='complete', characteristics_status='complete',
                  completed_at=datetime.now(timezone.utc).isoformat())
    write_json(ROOT / 'last_run.json', result)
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
            run_pipeline()
            return 0
        except Exception as exc:
            logging.error('%s: %s', type(exc).__name__, exc)
            previous = ROOT / 'last_run.json'
            state = json.loads(previous.read_text(encoding='utf-8')) if previous.exists() else {}
            if state.get('status') != 'characteristics_failed':
                write_json(previous, {'status':'failed','at':datetime.now(timezone.utc).isoformat(),
                                     'reason':str(exc)})
            return 1


if __name__ == '__main__':
    sys.exit(main())

