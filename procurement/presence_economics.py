"""Indicative economics from quoted alternative offers, never a verified SKU price."""
import re
from decimal import Decimal, InvalidOperation

FAMILIES = [('joint', r'шрус|гранат'), ('spring', r'пружин'),
            ('ball', r'шаров'), ('end', r'наконечник'), ('arm', r'рычаг'), ('rod', r'тяг'), ('mount', r'подушк')]


def contradiction(source, card):
    source = source.casefold()
    candidate = (card.get('title','') + ' ' + card.get('specifications','')).casefold()
    for _, pattern in FAMILIES:
        if re.search(pattern, source):
            accepted = r'тяг|рычаг' if pattern == r'тяг' and 'рулев' not in source else pattern
            if not re.search(accepted, candidate): return 'Другой или неустановленный тип детали'
            break
    bundle_title = re.search(r'комплект|ремкомплект|набор', card.get('title','').casefold())
    quantity = re.search(r'Количество(?: в комплекте|, шт\.)?\s*\n\s*(\d+)', card.get('specifications',''), re.I)
    multiple = (quantity and int(quantity.group(1)) > 1) or re.search(r'комплект\s*(?:из\s*)?[2-9]\d*\s*шт', candidate)
    if (bundle_title or multiple) and not re.search(r'комплект|ремкомплект|набор', source):
        return 'Комплектность отличается или требует уточнения'
    pairs = [(r'внутрен',r'наруж'), (r'передн',r'задн'), (r'\bL\b|\bлев',r'\bR\b|\bправ')]
    for left,right in pairs:
        a,b = bool(re.search(left,source,re.I)),bool(re.search(right,source,re.I))
        c,d = bool(re.search(left,candidate,re.I)),bool(re.search(right,candidate,re.I))
        if (a and not b and d and not c) or (b and not a and c and not d):
            return 'Противоречие исполнения или стороны установки'
    return ''


def preliminary_economics(cost, research, commission, expenses, min_profit=1000):
    result = dict(price=None, profit=None, roi=None, interesting=False, code='no_price',
                  reason='Нет проверенной цены продавца подходящего аналога', rejected=[])
    source = research.get('source_text','')
    quotes = []
    for card in research.get('cards',[]):
        reason = contradiction(source,card)
        if reason:
            result['rejected'].append(dict(title=card.get('title',''),reason=reason))
            continue
        for offer in card.get('offers',[]):
            try: price = Decimal(str(offer['price']))
            except (KeyError, InvalidOperation, TypeError): continue
            if price.is_finite() and price > 0 and offer.get('seller'):
                quotes.append((price,card,offer))
    if not quotes: return result
    price,card,offer = min(quotes,key=lambda q:q[0])
    result.update(price=price,title=card.get('title',''),url=card.get('url',''),seller=offer['seller'],
                  checked_on=research.get('checked_on',''), quote_count=len(quotes))
    if commission is None or expenses is None:
        result.update(code='settings',reason='Нужны комиссия и расходы для расчёта')
        return result
    cost,commission = Decimal(str(cost)),Decimal(str(commission))
    if cost <= 0: return result
    expenses = max(Decimal(250),Decimal(str(expenses)))
    profit = price * (1 - commission / 100) - cost - expenses
    roi = profit * 100 / cost
    interesting = cost >= 1000 and profit >= max(Decimal(1000),Decimal(str(min_profit))) and roi >= 50
    result.update(profit=profit,roi=roi,interesting=interesting,code='interesting' if interesting else 'below',
                  reason='Интересен по предварительному расчёту' if interesting else 'Ниже порогов прибыли или доходности')
    return result
