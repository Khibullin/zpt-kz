"""Read public card characteristics from the already connected Kazakhstan PC."""
from datetime import datetime, timezone, timedelta
from html.parser import HTMLParser
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import uuid
import requests


class CardText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip = 0
        self.parts = []
        self.script_type = ''
        self.script = []
        self.structured = []

    def handle_starttag(self,tag,attrs):
        if tag in ('script','style','noscript'):
            self.skip += 1
            if tag == 'script':
                self.script_type=dict(attrs).get('type','').lower()
                self.script=[]
        elif not self.skip and tag in ('br','p','div','li','td','dt','dd','h1','h2','h3'):
            self.parts.append('\n')

    def handle_endtag(self,tag):
        if tag in ('script','style','noscript') and self.skip:
            if tag=='script' and self.script_type=='application/ld+json':
                try:
                    self.structured.append(json.loads(''.join(self.script)))
                except ValueError:
                    pass
            self.script_type=''
            self.skip -= 1
        elif not self.skip and tag in ('p','div','li','td','dt','dd','h1','h2','h3'):
            self.parts.append('\n')

    def handle_data(self,data):
        if not self.skip:
            self.parts.append(data)
        elif self.script_type=='application/ld+json':
            self.script.append(data)

    def result(self):
        text='\n'.join(' '.join(line.split()) for line in ''.join(self.parts).splitlines() if line.strip())
        # Product metadata is data, never executed. Exclude seller price/offer blocks.
        def products(value):
            if isinstance(value,list):
                return [x for item in value for x in products(item)]
            if not isinstance(value,dict):
                return []
            found=[]
            if value.get('@type') == 'Product':
                found.append({k:value[k] for k in ('name','sku','mpn','brand','description','additionalProperty') if k in value})
            found.extend(products(value.get('@graph',[])))
            return found
        facts=[p for value in self.structured for p in products(value)]
        if facts:
            text += '\nJSON-LD PRODUCT DATA:\n'+json.dumps(facts,ensure_ascii=False)
        if len(text)>49000:
            marker=text.find('Характеристики')
            text=text[:3000]+'\n[fragment]\n'+text[max(3000,marker):max(3000,marker)+44000]
        return text


def cached_card(folder, cid, manifest, card):
    """Recover a fresh capture only when its source, scope and bytes still match."""
    try:
        payload=json.loads((folder/(cid+'.json')).read_text(encoding='utf-8'))
        if (payload.get('batch_id') != manifest['batch_id']
                or payload.get('source_sha256') != manifest['source_sha256']
                or payload.get('status') != 'card_evidence'
                or len(payload.get('cards',[])) != 1):
            return None
        item=payload['cards'][0]
        stamp=datetime.fromisoformat(item['checked_at'])
        current=datetime.now(timezone.utc)
        if (item.get('card_id') != cid or item.get('source_url') != card['url']
                or item.get('city_id') != '750000000' or item.get('http_status') != 200
                or stamp.tzinfo is None or not current-timedelta(hours=6) <= stamp <= current+timedelta(minutes=5)
                or not isinstance(item.get('text'),str) or not 20 <= len(item['text']) <= 50000
                or hashlib.sha256((folder/(cid+'.html')).read_bytes()).hexdigest() != item.get('body_sha256')):
            return None
        return payload
    except (OSError,ValueError,TypeError,KeyError,IndexError,AttributeError):
        return None


def resume_folder(root, manifest, cards):
    evidence=root/'evidence'
    evidence.mkdir(parents=True,exist_ok=True)
    for folder in sorted(evidence.iterdir(),reverse=True):
        if not folder.is_dir():
            continue
        try:
            previous=json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
            if previous != manifest:
                continue
        except (OSError,ValueError):
            continue
        if any(cached_card(folder,cid,manifest,card) for cid,card in cards.items()):
            return folder
    folder=evidence/(datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'-'+uuid.uuid4().hex[:8])
    folder.mkdir()
    return folder


def acknowledged(folder, cid):
    try:
        receipt=json.loads((folder/(cid+'.receipt.json')).read_text(encoding='utf-8'))
        return receipt.get('saved_cards') == 1
    except (OSError,ValueError,AttributeError):
        return False


def collect(manifest=None, root=None):
    root=Path(root) if root is not None else Path(os.environ['LOCALAPPDATA'])/'KaspiMonitor107'
    sys.path.insert(0,str(root))
    from agent import api,protect,write_json
    token=protect((root/'connection.dpapi').read_bytes(),decrypt=True).decode()
    if manifest is None:
        manifest=api(token,'manifest/')
    cards={c['card_id']:c for p in manifest['products'] for c in p['cards']}
    folder=resume_folder(root,manifest,cards)
    write_json(folder/'manifest.json',manifest)
    print('Проверка характеристик: 107 товаров, карточек '+str(len(cards)),flush=True)
    captured=[]
    with requests.Session() as session:
        session.headers.update({'Accept':'text/html','User-Agent':'KaspiMonitorHTTP/0.3.1'})
        for index,(cid,card) in enumerate(cards.items(),1):
            payload=cached_card(folder,cid,manifest,card)
            if payload is not None and acknowledged(folder,cid):
                captured.append(cid)
                print('['+str(index)+'/'+str(len(cards))+'] '+cid+' — уже передано, пропуск',flush=True)
                write_json(folder/'coverage.json',{'cards':captured,'expected':len(cards),'complete':len(captured)==len(cards)})
                continue
            if payload is not None:
                print('['+str(index)+'/'+str(len(cards))+'] '+cid+' — передача сохранённых данных',flush=True)
                receipt=api(token,'observations/',payload)
                if receipt.get('saved_cards')!=1:
                    raise RuntimeError('Сайт не подтвердил получение характеристик')
                write_json(folder/(cid+'.receipt.json'),receipt)
                captured.append(cid)
                write_json(folder/'coverage.json',{'cards':captured,'expected':len(cards),'complete':len(captured)==len(cards)})
                continue
            print('['+str(index)+'/'+str(len(cards))+'] '+cid,flush=True)
            response=session.get(card['url'],params={'c':'750000000'},timeout=(10,30),allow_redirects=False)
            body=response.content
            (folder/(cid+'.html')).write_bytes(body)
            if response.status_code != 200:
                raise RuntimeError('Kaspi HTTP '+str(response.status_code)+'; остановка без повторов/обхода')
            if len(body)>4*1024*1024:
                raise RuntimeError('Слишком большой ответ карточки')
            html=body.decode('utf-8',errors='replace')
            parser=CardText();parser.feed(html);text=parser.result()
            if any(word in text.casefold() for word in ('captcha','access denied','проверка, что вы не робот')):
                raise RuntimeError('Страница проверки доступа вместо карточки; сбор остановлен')
            if len(text)<20:
                raise RuntimeError('Нет читаемого содержимого карточки; ответ сохранён')
            item={'card_id':cid,'source_url':card['url'],'http_status':200,'city_id':'750000000',
                  'body_sha256':hashlib.sha256(body).hexdigest(),
                  'checked_at':datetime.now(timezone.utc).isoformat(),'text':text}
            payload={'batch_id':manifest['batch_id'],'source_sha256':manifest['source_sha256'],
                     'status':'card_evidence','cards':[item]}
            # A stale or corrupt previous capture must not lend its receipt to new bytes.
            (folder/(cid+'.receipt.json')).unlink(missing_ok=True)
            write_json(folder/(cid+'.json'),payload)
            receipt=api(token,'observations/',payload)
            if receipt.get('saved_cards')!=1:
                raise RuntimeError('Сайт не подтвердил получение характеристик')
            write_json(folder/(cid+'.receipt.json'),receipt)
            captured.append(cid)
            write_json(folder/'coverage.json',{'cards':captured,'expected':len(cards),'complete':len(captured)==len(cards)})
            time.sleep(3)
    print('Характеристики переданы автоматически. Цены и остатки не изменены.',flush=True)


def main():
    if os.name!='nt':
        raise RuntimeError('Запустите на подключённом Windows-компьютере')
    import msvcrt
    root=Path(os.environ['LOCALAPPDATA'])/'KaspiMonitor107'
    if not (root/'connection.dpapi').exists():
        raise RuntimeError('Сначала подключите основной сборщик')
    with (root/'agent.lock').open('a+b') as lock:
        if lock.seek(0,2)==0:
            lock.write(b'0');lock.flush()
        deadline=time.monotonic()+7200
        while True:
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
                break
            except OSError:
                if time.monotonic()>deadline:
                    raise RuntimeError('Основной сборщик всё ещё занят')
                print('Основной сбор ещё работает. Ожидаю его завершения...',flush=True)
                time.sleep(30)
        collect()


if __name__=='__main__':
    try:
        main()
    except Exception as exc:
        print('Проверка не завершена: '+str(exc),flush=True)
        sys.exit(1)

