"""Display only facts belonging to the selected alternative; never mix cards."""
import re
from .presence_economics import preliminary_economics, contradiction


def source_numbers(research):
    return ', '.join(dict.fromkeys(a['article'] for a in research.get('aliases', [])
                                 if 'oem' in a.get('kind', '').casefold()))


def card_facts(card):
    text = card.get('specifications', '')
    def field(label):
        match = re.search(r'(?:^|\n)\s*' + re.escape(label) + r'\s*\n([^\n]+)', text, re.I)
        return match.group(1).strip() if match else ''
    # Kaspi's saved title names these manufacturers explicitly. Generic part
    # titles do not establish a brand and stay blank.
    title_brand = card.get('title', '').split(' ', 1)[0]
    known_brands = {'FORGA','Superzing','WXQP','Rameder','SRR','EEP','SAT','TMG','Stellox','SOFRET',
                    'A.D.A.L','FREY','CHECKSTAR','R-POWER','RTL-DSN','LEV','ESCE','MAFF',
                    'LEON','KYD','ATHOS','CNAB','AA-TOP','Engliian','ESEE','CCL','MTP',
                    'RTS','SENBOOM','555','NTY','HDK','NKN','CTR','MEYLE','GSP','Lemforder'}
    return dict(card, article=field('Артикул производителя'), oem=field('Номер OEM'),
                brand=field('Бренд') or field('Производитель') or (title_brand if title_brand in known_brands else ''),
                applicability='; '.join(filter(None, [field('Марка автомобиля'), field('Модель автомобиля'), field('Год выпуска автомобиля')])),
                quantity=field('Количество в комплекте') or field('Количество, шт.'))


def comparison_context(item, selected_key, preferences):
    cards = [card_facts(c) for c in item.research.get('cards', [])]
    # The key is scoped to this review, never looked up in another product.
    for index, card in enumerate(cards):
        card['key'] = str(index)
    default = next((c for c in cards if c.get('url') == item.preliminary.get('url')), None)
    selected = next((c for c in cards if c['key'] == selected_key), None) or default or next(iter(cards), {})
    economics = preliminary_economics(item.cost_snapshot, dict(item.research, cards=[selected] if selected else []),
                                    preferences.commission, preferences.expenses, preferences.best_min_profit)
    selected['exclusion'] = contradiction(item.research.get('source_text',''), selected) if selected else ''
    from .brand_profiles import brand_comparison_rows
    return dict(alternatives=cards, selected=selected, selected_economics=economics,
                brand_rows=brand_comparison_rows(item.offer.brand, selected.get('brand', '')))
