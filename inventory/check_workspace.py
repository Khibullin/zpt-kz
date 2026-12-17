"""Read-only reconciliation for the three optional sources. No stock postings."""
from catalog.retired_maintenance_kits import retired_kit
from collections import defaultdict
import re
import unicodedata
from .models import ImportBatch, StockSnapshot, KaspiOperation, Item, ItemAlias

KINDS = ('pp2', 'stock', 'sales')
LABELS = {'pp2':'Rapida', 'stock':'Kaspi', 'sales':'Продажи'}


def _article_code(value):
    """Ignore formatting, but keep letters (including their alphabet) and digits."""
    value = unicodedata.normalize('NFKC', value).upper()
    return ''.join(c for c in value if c.isalnum() or c in './')


def _match_articles(left, right, item_articles):
    """Find complete source articles in Kaspi titles without saving aliases.

    Confirmed aliases retain precedence. Multiple listings stay separate evidence
    in a review group: their advertised quantities are never added together.
    """
    articles = defaultdict(set)
    for key, rows in left.items():
        codes = [r['code'] for r in rows]
        if key[0] == 'item':
            codes.append(item_articles.get(key[1], ''))
        for code in codes:
            normalized = _article_code(code)
            if len(normalized) >= 5 and any(c.isdigit() for c in normalized):
                articles[normalized].add(key)
    matched = defaultdict(list)
    uncertain = set()
    for key, rows in right.items():
        for row in rows:
            target = key
            if row['method'] != 'Подтверждённый код':
                # Boundaries prevent ABC123 matching ABC1234 or ABC123-SET.
                tokens = re.findall(r'[^\W_]+(?:[-./‐‑–—][^\W_]+)*',
                                    unicodedata.normalize('NFKC', row['name']))
                codes = {_article_code(t) for t in tokens}
                codes.add(_article_code(row['code']))
                candidates = set().union(*(articles.get(c, set()) for c in codes))
                if len(candidates) == 1:
                    candidate = next(iter(candidates))
                    if key == candidate:
                        pass
                    elif key in left or (key[0] == candidate[0] == 'item'):
                        uncertain.update((key, candidate))
                    else:
                        target = candidate
                        row = dict(row, method='Артикул Kaspi (предварительно)')
                elif len(candidates) > 1:
                    uncertain.update(candidates | {key})
            matched[target].append(row)
    return matched, uncertain


def _snapshots(kind, batches=None):
    batch = batches.get(kind) if batches is not None else ImportBatch.objects.filter(kind=kind).defer('original_data').order_by('-as_of', '-pk').first()
    return batch, [r for r in StockSnapshot.objects.filter(batch=batch).only('sku','name','quantity','brand') if not retired_kit(r.sku, r.name)] if batch else []


def analyze(chosen, batches=None):
    chosen = [k for k in KINDS if k in chosen]
    sources={}
    for kind in chosen:
        if kind=='sales':
            batch=batches.get(kind) if batches is not None else ImportBatch.objects.filter(kind='sales').defer('original_data').order_by('-as_of','-pk').first()
            # Sales may span several uploaded reports; fingerprints de-duplicate overlapping lines.
            operations=KaspiOperation.objects.all()
            sales=operations.aggregate(first=__import__('django.db.models',fromlist=['Min']).Min('occurred_on'),
                                         last=__import__('django.db.models',fromlist=['Max']).Max('occurred_on'))
            sources[kind]={'batch':batch,'count':operations.count(),'orders':operations.values('order_id').distinct().count(),
                           'period':sales,'products':operations.exclude(product='').values('product').distinct().count()}
        else:
            batch,rows=_snapshots(kind,batches)
            known=[s.quantity for s in rows if s.quantity is not None]
            codes=[s.sku.strip() for s in rows if s.sku]
            sources[kind]={'batch':batch,'rows':rows,'count':len(rows),'assortment':len(set(codes)),
                           'total':sum(known) if len(known)==len(rows) else None,
                           'unknown':len(rows)-len(known),'duplicates':len(codes)-len(set(codes)),
                           'zeros':sum(q==0 for q in known)}
    result={'chosen':chosen, 'sources':sources, 'ready':bool(chosen),
            'comparisons':[], 'matched':0, 'quantity_mismatch':0, 'different_names':0,
            'unmatched':0, 'sum_difference':None,
            'warning':'', 'total_rapida':None,'total_kaspi':None}
    missing=[LABELS[k] for k,s in sources.items() if not s.get('batch')]
    if missing:
        result['warning']='Не загружены файлы: '+', '.join(missing)
    if 'pp2' not in chosen or 'stock' not in chosen:
        if 'sales' in chosen:
            result['sales_note']='Отчёт финансовых операций не содержит достоверного количества проданных штук. Списаний не выполняем.'
        return result
    rapida=sources['pp2']; kaspi=sources['stock']
    if not rapida['batch'] or not kaspi['batch']:
        return result
    result['total_rapida']=rapida['total']
    result['total_kaspi']=kaspi['total']
    if rapida['total'] is not None and kaspi['total'] is not None:
        result['sum_difference']=rapida['total']-kaspi['total']
    if rapida['batch'].as_of != kaspi['batch'].as_of:
        result['warning']+=' Даты остатков различаются: Rapida '+rapida['batch'].as_of.strftime('%d.%m.%Y')+'; Kaspi '+kaspi['batch'].as_of.strftime('%d.%m.%Y')+'.'

    # Confirmed source aliases take precedence. Exact unique article or code is provisional.
    from .kaspi_links import catalog_links, group_quantity
    catalog_owners=catalog_links()
    inventory_items={i.pk:i for i in Item.objects.all()}
    aliases={(a.source,a.code.strip()):(a.item_id,a.multiplier) for a in ItemAlias.objects.all()}
    articles=defaultdict(set)
    item_articles={}
    for item_id,code,article in Item.objects.values_list('id','code','article'):
        item_articles[item_id]=article or ''
        if article:articles[article.strip()].add(item_id)
        if code:articles[code.strip()].add(item_id)
    def index(rows,source):
        result=defaultdict(list)
        for r in rows:
            code=(r.sku or '').strip()
            alias=aliases.get((source,code))
            if alias:
                key=('item',alias[0]);factor=alias[1];method='Подтверждённый код'
            elif source=='kaspi' and code in catalog_owners:
                key=('item',catalog_owners[code]);factor=1;method='Подтверждённый код'
            elif len(articles.get(code,set()))==1:
                key=('item',next(iter(articles[code])));factor=1;method='Точный артикул (предварительно)'
            else:
                key=('code',code);factor=1;method='Код из файла'
            result[key].append({'code':code,'name':r.name or '', 'brand':r.brand or '', 'qty':r.quantity*factor if r.quantity is not None else None,'method':method})
        return result
    left=index(rapida['rows'],'rapida')
    right=index(kaspi['rows'],'kaspi')
    right, uncertain = _match_articles(left, right, item_articles)
    for key in sorted(set(left)|set(right),key=str):
        a=left.get(key,[]);b=right.get(key,[])
        la=a[0] if len(a)==1 else None;lb=b[0] if len(b)==1 else None
        group_confirmed=False
        if len(b)>1 and key[0]=='item' and key[1] in inventory_items:
            qty,group_confirmed=group_quantity(inventory_items[key[1]],b)
            if group_confirmed:lb={'qty':qty,'name':' / '.join(r['name'] for r in b),'code':', '.join(r['code'] for r in b),'method':'Подтверждённый код'}
        if key in uncertain:
            reason='Неоднозначное сопоставление артикула';result['unmatched']+=1
        elif la is None or lb is None:
            reason=('Несколько строк / карточек по артикулу' if len(a)>1 or len(b)>1 else
                    'Нет в файле Rapida' if not a else 'Нет в файле Kaspi')
            result['unmatched']+=1
        elif la['qty'] is None or lb['qty'] is None:
            reason='Нет количества';result['unmatched']+=1
        elif la['qty']!=lb['qty']:
            reason='Разное количество';result['quantity_mismatch']+=1
        elif la['name'].strip().casefold()!=lb['name'].strip().casefold():
            reason='Разные названия (количество совпадает)';result['different_names']+=1
        else:
            reason='Совпадает';result['matched']+=1
        if len(a)==1 and len(b)==1 and (la['method']!='Подтверждённый код' or lb['method']!='Подтверждённый код'):
            reason+=' · связь предварительная'
        provisional=bool(la and lb and (la['method']!='Подтверждённый код' or lb['method']!='Подтверждённый код'))
        status=('review' if key in uncertain or len(a)>1 or (len(b)>1 and not group_confirmed) else 'missing_rapida' if not a else
                'missing_kaspi' if not b else 'review' if la['qty'] is None or lb['qty'] is None else
                'different' if la['qty']!=lb['qty'] else 'matched')
        result['comparisons'].append({
            'group_confirmed':group_confirmed,
            'kaspi_rows':b,
            'kaspi_listed_total':sum(r['qty'] for r in b) if b and all(r['qty'] is not None for r in b) else None,
            'kaspi_group_pending':len(b)>1 and not group_confirmed,
            'kaspi_stock_mode':inventory_items[key[1]].kaspi_stock_mode if group_confirmed else '',
            'article':item_articles.get(key[1],'') if key[0]=='item' else '',
            'status':status,'needs_review':status=='review' or provisional,
            'rapida_code':', '.join(r['code'] for r in a),
            'kaspi_code':', '.join(r['code'] for r in b),
            'brand':' / '.join(dict.fromkeys(r['brand'] for r in a+b if r['brand'])),
            'code':(la or lb or a[0] if a else b[0])['code'],
            'rapida_name':' / '.join(dict.fromkeys(r['name'] for r in a)),
            'kaspi_name':' / '.join(dict.fromkeys(r['name'] for r in b)),
            'rapida':la['qty'] if la else None,'kaspi':lb['qty'] if lb else None,
            'difference':la['qty']-lb['qty'] if key not in uncertain and la and lb and la['qty'] is not None and lb['qty'] is not None else None,
            'reason':reason,'ok':reason=='Совпадает'
        })
    result['comparisons'].sort(key=lambda r:(r['ok'],r['code']))
    if 'sales' in chosen:
        result['sales_note']='Продажи показаны справочно. В финансовом отчёте нет подтверждённого количества штук; из текущих остатков ничего повторно не вычитается.'
    return result
