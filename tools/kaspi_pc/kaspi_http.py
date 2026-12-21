#!/usr/bin/env python3
"""Read public Kaspi offers over HTTPS. No Chromium, credentials or price writes.

The four request fields and response schema come from real 18-Dec observations.
Live acceptance of direct HTTP is environment-dependent; tests do not prove it.
"""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

import requests

CITY = '750000000'
VERSION = '0.3.1'
BLOCK_CODES = {401, 403, 405, 429}


class SourceStopped(Exception):
    pass


def now():
    return datetime.now(timezone.utc).isoformat()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
    os.replace(temporary, path)


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def card_id(url):
    p = urlsplit(url)
    match = re.fullmatch(r'/shop/p/[^/?#]*-(\d+)/?', p.path)
    if p.scheme != 'https' or p.hostname != 'kaspi.kz' or p.username or p.password or p.port or not match:
        raise ValueError('Invalid Kaspi product URL: ' + str(url))
    return match[1]


def load_products(path):
    raw = Path(path).read_bytes()
    data = json.loads(raw)
    if data.get('city_id') != CITY:
        raise ValueError('Only Almaty city_id=750000000 is supported')
    products = data['products']
    if len(products) != 107 or len({p['sku'] for p in products}) != 107:
        raise ValueError('Expected exactly 107 unique source SKU')
    cards = {}
    for product in products:
        for c in product['cards']:
            cid = card_id(c['url'])
            if str(c.get('card_id')) != cid:
                raise ValueError('card_id differs from URL')
            entry = cards.setdefault(cid, {'card_id': cid, 'url': c['url'], 'linked_skus': []})
            if product['sku'] not in entry['linked_skus']:
                entry['linked_skus'].append(product['sku'])
    return data, cards, sha(raw)


def normalize(data, card, observed_at):
    total, raw_offers = data.get('total'), data.get('offers')
    if type(total) is not int or total < 0 or not isinstance(raw_offers, list):
        raise ValueError('Response requires integer total and offers array')
    result = []
    for offer in raw_offers:
        mid, name = offer.get('merchantId'), offer.get('merchantName')
        if isinstance(mid, (bool, list, dict)) or mid is None or not str(mid).strip() or not isinstance(name, str) or not name.strip():
            raise ValueError('Missing merchant identity')
        if offer.get('masterSku') is not None and str(offer['masterSku']) != card['card_id']:
            raise ValueError('Response masterSku differs from requested card')
        try:
            price = Decimal(str(offer['price']))
        except (InvalidOperation, KeyError):
            raise ValueError('Invalid seller price') from None
        if not price.is_finite() or price <= 0 or price != price.to_integral_value():
            raise ValueError('Price must be positive integer tenge')
        kind = offer.get('deliveryType')
        options = offer.get('deliveryOptions') or {}
        selected = options.get(kind, {}) if isinstance(options, dict) else {}
        result.append({'card_id': card['card_id'], 'card_url': card['url'],
            'linked_skus': card['linked_skus'], 'merchant_id': str(mid),
            'merchant_name': name.strip(), 'merchant_sku': str(offer.get('merchantSku') or ''),
            'seller_title': str(offer.get('title') or ''), 'price_kzt': int(price),
            'city_id': CITY, 'city_name': 'Алматы', 'checked_at': observed_at,
            'delivery_type': kind, 'delivery_days': selected.get('deliveryDays'),
            'preorder': offer.get('preorder'), 'availability_date': offer.get('availabilityDate'),
            'physical_city_stock': None})
    if len({o['merchant_id'] for o in result}) != len(result):
        raise ValueError('Duplicate merchant on one page')
    return total, result


def aggregate(pages):
    if not pages or [p['page'] for p in pages] != list(range(len(pages))):
        return False, 'Non-contiguous pagination', []
    offers = [o for p in pages for o in p['offers']]
    totals = {p['total'] for p in pages}
    if len(totals) != 1:
        return False, 'Seller total changed during capture', offers
    if len({o['merchant_id'] for o in offers}) != len(offers):
        return False, 'Duplicate seller across pages; pagination changed', offers
    if len(offers) != next(iter(totals)):
        return False, 'Received seller count differs from total', offers
    return True, '', offers


class HttpCollector:
    def __init__(self, session, timeout=30, pause=3, max_pages=100):
        self.session, self.timeout, self.pause, self.max_pages = session, timeout, pause, max_pages

    def collect(self, card, folder):
        folder.mkdir(parents=True, exist_ok=False)
        pages, evidence = [], []
        record = {'card_id': card['card_id'], 'city_id': CITY, 'url': card['url'],
            'checked_at': now(), 'offers_complete': False, 'offers': [], 'evidence': evidence,
            'reported_total': None, 'status': 'PARTIAL', 'reason': ''}
        try:
            for page in range(self.max_pages):
                payload = {'cityId': CITY, 'id': card['card_id'], 'page': page, 'limit': 5}
                endpoint = 'https://kaspi.kz/yml/offer-view/offers/' + card['card_id']
                response = self.session.post(endpoint, json=payload, timeout=(10, self.timeout),
                    headers={'Referer': card['url'] + ('&' if '?' in card['url'] else '?') + 'c=' + CITY},
                    allow_redirects=False)
                stamp = now()
                raw = response.content
                raw_path = folder / f'page-{page}.body'
                raw_path.write_bytes(raw)
                proof = {'path': str(raw_path.resolve()), 'sha256': sha(raw), 'page': page,
                    'request': payload, 'http_status': response.status_code, 'observed_at': stamp,
                    'content_type': response.headers.get('Content-Type'),
                    'retry_after': response.headers.get('Retry-After')}
                evidence.append(proof)
                write_json(folder / f'page-{page}.meta.json', proof)
                if response.status_code in BLOCK_CODES:
                    raise SourceStopped(f'HTTP {response.status_code}; stopped without bypass/retry')
                if response.status_code != 200:
                    record['retryable']=response.status_code in (500,502,503,504)
                    raise SourceStopped(f'Unexpected HTTP {response.status_code}')
                if len(raw) > 4 * 1024 * 1024:
                    raise ValueError('Response exceeds 4 MiB')
                age = response.headers.get('Age', '0')
                if int(age) > 60:
                    raise ValueError('Response cache Age exceeds 60 seconds')
                try:
                    data = response.json()
                except ValueError:
                    raise SourceStopped('Expected JSON; possible access/verification page') from None
                total, offers = normalize(data, card, stamp)
                pages.append({'page': page, 'total': total, 'offers': offers})
                record['reported_total'] = total
                complete, reason, all_offers = aggregate(pages)
                record.update(offers=all_offers, reason=reason)
                if complete:
                    record.update(status='COMPLETE', offers_complete=True, reason='')
                    break
                if not offers or len(all_offers) >= total or len({p['total'] for p in pages}) != 1:
                    break
                if len({o['merchant_id'] for o in all_offers}) != len(all_offers):
                    break
                time.sleep(self.pause)
            else:
                record['reason'] = 'Pagination limit reached'
        except SourceStopped as exc:
            record.update(status='SOURCE_STOPPED', reason=str(exc))
            raise
        except requests.RequestException as exc:
            record.update(status='SOURCE_STOPPED', reason=f'{type(exc).__name__}: {exc}')
            record['retryable']=isinstance(exc,(requests.Timeout,requests.ConnectionError)) and not isinstance(exc,requests.exceptions.SSLError)
            raise SourceStopped(record['reason']) from exc
        except (ValueError, TypeError, AttributeError, KeyError) as exc:
            record.update(status='FORMAT_CHANGED', reason=str(exc))
            raise SourceStopped('Response format changed: ' + str(exc)) from exc
        finally:
            write_json(folder / 'record.json', record)
        return record


def reusable(record, card, minutes):
    try:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(record['checked_at'])).total_seconds()
        if not record['offers_complete'] or not 0 <= age <= minutes * 60:
            return False
        pages = []
        for proof in record['evidence']:
            raw = Path(proof['path']).read_bytes()
            if sha(raw) != proof['sha256'] or proof['http_status'] != 200:
                return False
            req = proof['request']
            if req['cityId'] != CITY or req['id'] != card['card_id']:
                return False
            total, offers = normalize(json.loads(raw), card, proof['observed_at'])
            pages.append({'page': proof['page'], 'total': total, 'offers': offers})
        complete, _, offers = aggregate(pages)
        return complete and offers == record['offers']
    except (ValueError, TypeError, KeyError, OSError):
        return False


def safe(value):
    if isinstance(value, (list, dict)):
        value = json.dumps(value, ensure_ascii=False)
    if value is None:
        return ''
    value = str(value)
    return "'" + value if value.lstrip().startswith(('=', '+', '-', '@')) else value


def write_csv(path, fields, rows):
    temporary = path.with_name(path.name + '.tmp')
    with temporary.open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f, delimiter=';')
        writer.writerow(fields)
        for row in rows:
            writer.writerow([safe(row.get(k)) for k in fields])
    os.replace(temporary, path)


def export(folder, data, cards, records, state, reason, input_sha, freshness):
    offers = []
    rows = []
    for cid, record in records.items():
        valid = reusable(record, cards[cid], freshness)
        for offer in record['offers']:
            exact = offer['merchant_id'] == data['own_merchant_id'] and offer['merchant_sku'] in cards[cid]['linked_skus']
            offers.append({**offer, 'is_own': offer['merchant_id'] == data['own_merchant_id'],
                'own_sku_confirmed': offer['merchant_sku'] if exact else '',
                'offers_complete': record['offers_complete'], 'fresh_and_verified': valid,
                'identity_status': 'CANDIDATE_REQUIRES_ARTICLE_BRAND_PACK_CHECK'})
    for product in data['products']:
        ids = list(dict.fromkeys(card_id(c['url']) for c in product['cards']))
        captured = [cid for cid in ids if cid in records and reusable(records[cid], cards[cid], freshness)]
        rows.append({'sku': product['sku'], 'title': product['title'], 'article': product.get('article'),
            'candidate_card_ids': ids, 'complete_fresh_card_ids': captured,
            'status': 'NO_CARD_MAPPING' if not ids else ('CANDIDATE_OFFERS_CAPTURED' if len(captured) == len(ids) else 'INCOMPLETE'),
            'identity_status': 'UNREVIEWED', 'all_market_cards_discovered': False})
    summary = {'version': VERSION, 'city_id': CITY, 'city_name': 'Алматы', 'generated_at': now(),
        'input_sha256': input_sha, 'run_status': state, 'reason': reason, 'scope_skus': len(rows),
        'candidate_cards': len(cards), 'observed_cards': len(records),
        'complete_fresh_cards': sum(reusable(r, cards[cid], freshness) for cid, r in records.items()),
        'offer_rows': len(offers), 'unmapped_skus': [r['sku'] for r in rows if r['status'] == 'NO_CARD_MAPPING'],
        'full_107_result_confirmed': False, 'prices_changed': False,
        'note': 'Candidate URLs are not proof of exact item identity or discovery of every market listing.'}
    write_json(folder / 'offers.json', offers)
    write_json(folder / 'coverage.json', {'summary': summary, 'products': rows})
    fields = ['linked_skus', 'card_id', 'card_url', 'merchant_id', 'merchant_name', 'merchant_sku',
        'price_kzt', 'city_name', 'city_id', 'checked_at', 'is_own', 'own_sku_confirmed',
        'delivery_type', 'delivery_days', 'preorder', 'availability_date', 'physical_city_stock',
        'offers_complete', 'fresh_and_verified', 'identity_status']
    write_csv(folder / 'offers.csv', fields, offers)
    write_csv(folder / 'coverage.csv', list(rows[0]), rows)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description='Kaspi HTTP-only offers collector: 107 SKU / Almaty')
    parser.add_argument('--input', type=Path, default=Path(__file__).with_name('products_107.json'))
    parser.add_argument('--output', type=Path, default=Path(__file__).parent / 'output')
    parser.add_argument('--resume', type=Path, help='Exact prior run directory; does not refresh old timestamps')
    parser.add_argument('--max-cards', type=int, help='Smoke check, e.g. --max-cards 1')
    parser.add_argument('--pause', type=float, default=3)
    parser.add_argument('--timeout', type=int, default=30)
    parser.add_argument('--fresh-minutes', type=int, default=60)
    args = parser.parse_args(argv)
    if args.pause < 1 or args.timeout < 5 or args.fresh_minutes < 1 or (args.max_cards is not None and args.max_cards < 1):
        parser.error('pause>=1, timeout>=5, fresh-minutes>=1, max-cards>=1')
    data, cards, digest = load_products(args.input)
    folder = args.resume or args.output / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8])
    if args.resume and not (folder / 'progress.json').is_file():
        parser.error('Resume progress.json does not exist')
    folder.mkdir(parents=True, exist_ok=True)
    lock = folder / 'worker.lock'
    handle=lock.open('a+b')
    try:
        if os.name=='nt':
            import msvcrt
            if handle.seek(0,2)==0:
                handle.write(b'0');handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
    except OSError:
        handle.close()
        parser.error('Another price worker holds the OS lock')
    records, state, reason = {}, 'RUNNING', ''
    if args.resume:
        try:
            saved = read_json(folder / 'progress.json')
            if saved['input_sha256'] != digest or saved['city_id'] != CITY or saved['version'] != VERSION:
                raise ValueError('Input/version/city changed; start a new run')
            records = saved['records']
        except Exception:
            handle.close()
            raise
    try:
        def checkpoint():
            write_json(folder / 'progress.json', {'version': VERSION, 'city_id': CITY,
                'input_sha256': digest, 'records': records})
        checkpoint()
        with requests.Session() as session:
            session.headers.update({'Accept': 'application/json', 'Origin': 'https://kaspi.kz',
                'User-Agent': 'KaspiMonitorHTTP/' + VERSION})
            collector = HttpCollector(session, args.timeout, args.pause)
            selected = list(cards.values())[:args.max_cards] if args.max_cards else list(cards.values())
            for index, card in enumerate(selected, 1):
                cid = card['card_id']
                if cid in records and reusable(records[cid], card, args.fresh_minutes):
                    continue
                print(f'[{index}/{len(selected)}] card={cid}, city={CITY}', flush=True)
                attempt = folder / 'raw' / cid / uuid.uuid4().hex
                try:
                    records[cid] = collector.collect(card, attempt)
                except SourceStopped as exc:
                    records[cid] = read_json(attempt / 'record.json')
                    state, reason = 'SOURCE_STOPPED', str(exc)
                    checkpoint()
                    break
                checkpoint()
                time.sleep(args.pause)
            else:
                state = 'SMOKE_CHECK_FINISHED' if args.max_cards else 'CANDIDATE_CARD_PASS_FINISHED'
    except KeyboardInterrupt:
        state, reason = 'INTERRUPTED', 'Stopped by operator'
    except Exception as exc:
        state, reason = 'ERROR', f'{type(exc).__name__}: {exc}'
    finally:
        try:
            summary = export(folder, data, cards, records, state, reason, digest, args.fresh_minutes)
            print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
            print('OUTPUT=' + str(folder.resolve()), flush=True)
        finally:
            handle.close()
    return 0 if state.endswith('FINISHED') and summary['complete_fresh_cards'] == len(selected) else 2


if __name__ == '__main__':
    sys.exit(main())

