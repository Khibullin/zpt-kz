"""Versioned procurement priorities from supplier fitment text, never verified fitment.

Priority changes processing order only. Unknown and other models remain selected.
Keep V1 immutable so historical requests reproduce the same order.
"""
import re
import unicodedata

VEHICLE_PRIORITY_POLICY = 'popular_models_20261130_v1'
# make, display text, (model expression, optional generation expression) pairs
PRIORITY_MODELS_V1 = (
    ('Toyota', 'Camry XV40, XV50, XV55, XV70; Corolla E140, E150, E160, E180, E210; RAV4 XA30, XA40, XA50; Highlander; Land Cruiser Prado 120, 150; Land Cruiser 200', (
        (r'camry|камри', r'(?:xv|acv|asv|avv|gsv)?(?:40|50|55|70)(?!\d)'),
        (r'corolla|королла', r'(?:e\s*(?:14|15|16|18|21)\d?|(?:zre|nze|zze)\s*(?:14|15|16|18|21)\d?)'),
        (r'rav\s*4|рав\s*4', r'(?:xa(?:30|40|50)|a[345]|aca(?:30|40))'),
        (r'highlander|хайлендер', None),
        (r'(?:land\s*cruiser\s*)?prado|прадо', r'(?:j)?(?:120|150)(?!\d)'),
        (r'land\s*cruiser|ленд\s*крузер', r'(?:j)?200(?!\d)'),
    )),
    ('Kia', 'Rio 3-го и 4-го поколений; Sportage SL, QL, NQ5; Cerato; Optima / K5; Sorento; Ceed', (
        (r'rio|рио', r'(?:ub|qb|fb|yb|iii|iv|3|4)(?![a-z0-9])'),
        (r'sportage|спортейдж|спортаж', r'(?:sl|ql|nq5)(?![a-z0-9])'),
        (r'cerato|церато|optima|оптима|k5|sorento|соренто|cee\s*d|сид', None),
    )),
    ('Hyundai', 'Accent / Solaris; Elantra — все поколения; Tucson / ix35; Santa Fe; Sonata; Creta', (
        (r'accent|акцент|solaris|солярис|elantra|элантра|tucson|туссан|ix35|santa\s*fe|санта\s*фе|sonata|соната|creta|крета', None),
    )),
    ('Chevrolet / Ravon', 'Cobalt / R4; Nexia / R3; Lacetti / Gentra; Cruze; Aveo', (
        (r'cobalt|кобальт|nexia|нексия|lacetti|лачетти|gentra|джентра|cruze|круз|aveo|авео|ravon\s*r[34]', None),
    )),
    ('Nissan', 'Qashqai; X-Trail; Almera; Teana', (
        (r'qashqai|кашкай|x\s*trail|икс\s*трейл|almera|альмера|teana|теана', None),
    )),
    ('Renault', 'Logan; Sandero; Duster', ((r'logan|логан|sandero|сандеро|duster|дастер', None),)),
    ('Mitsubishi', 'Lancer X; Outlander; ASX; Pajero Sport', (
        (r'lancer|лансер', r'(?:x|10|cy\w*|cx\w*)(?![a-z0-9])'),
        (r'outlander|аутлендер|asx|асх|pajero\s*sport|паджеро\s*спорт', None),
    )),
    ('Lexus', 'ES; RX; GX', ((r'lexus\s*(?:es|rx|gx)\d*|лексус\s*(?:es|rx|gx)\d*|(?:es|rx|gx)\d{3}', None),)),
    ('Volkswagen / Škoda', 'Polo; Passat B6, B7, B8; Tiguan; Octavia A5, A7', (
        (r'polo|поло|tiguan|тигуан', None),
        (r'passat|пассат', r'b[678](?!\d)'),
        (r'octavia|октавия', r'(?:a[57]|1z|5e)(?![a-z0-9])'),
    )),
    ('Lada', 'Granta; Vesta; Largus; Priora; Kalina; Niva', (
        (r'granta|гранта|vesta|веста|largus|ларгус|priora|приора|kalina|калина|niva|нива', None),
    )),
)


def priority_model_groups():
    return [{'make': make, 'models': display} for make, display, _ in PRIORITY_MODELS_V1]


def _normalize(value):
    text = unicodedata.normalize('NFKC', str(value or '')).casefold()
    return re.sub(r'[’\'`\-–—]', ' ', text)


# Stop a generation search at the next model, including non-priority models.
_MODEL_BOUNDARY = re.compile(r'(?<!\w)(?:' + '|'.join(
    model for _, _, models in PRIORITY_MODELS_V1 for model, _ in models
) + r'|toyota|kia|hyundai|chevrolet|ravon|nissan|renault|mitsubishi|mmc|volkswagen|vw|skoda|škoda|lada|audi|bmw|mercedes|mazda|honda|ford|suzuki|volvo|avalon|windom|aurion|avensis|matrix|previ[ae]|estima|alphard|prius|lexus|harrier|sienna|crown|ceed|i30|i20|soul|carens|picanto|getz|forte)(?!\w)')


def supplier_vehicle_priority(row):
    """Recognize only supplier applicability, never the part maker or title."""
    text = _normalize(row.get('applicability'))
    matches = []
    for make, _, models in PRIORITY_MODELS_V1:
        for model, generations in models:
            for found in re.finditer(r'(?<!\w)(?:' + model + r')(?!\w)', text):
                if generations:
                    tail = text[found.end():]
                    boundary = _MODEL_BOUNDARY.search(tail)
                    if boundary:
                        tail = tail[:boundary.start()]
                    # A year or engine code elsewhere cannot establish the generation.
                    if not re.search(r'(?<![a-z0-9])(?:' + generations + r')', tail):
                        continue
                matches.append(make)
                break
    return tuple(dict.fromkeys(matches))


def prioritize_rows(rows, policy=VEHICLE_PRIORITY_POLICY):
    if policy is None:
        return rows  # Legacy snapshots retain their original order and fields.
    if policy != VEHICLE_PRIORITY_POLICY:
        raise ValueError('Неизвестная версия приоритетов автомобилей.')
    result = []
    for row in rows:
        matches = supplier_vehicle_priority(row)
        result.append(dict(row, vehicle_priority=bool(matches),
                           vehicle_priority_makes=list(matches),
                           vehicle_fitment_source='supplier_pricelist',
                           vehicle_fitment_review_required=not bool(matches)))
    return sorted(result, key=lambda row: not row['vehicle_priority'])
