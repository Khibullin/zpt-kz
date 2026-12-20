"""Validate and retain public card text without touching observations or prices."""
import re
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .models import KaspiCardEvidence
from .manager_review import card_url


def save_card_evidence(batch, manifest, payload):
    incoming = payload.get('cards')
    if not isinstance(incoming, list) or not 1 <= len(incoming) <= 12:
        raise ValueError('Нужны сведения от 1 до 12 карточек.')
    allowed = {c['card_id']: card_url(c['url'])
               for p in manifest['products'] for c in p['cards']}
    cleaned = []
    seen = set()
    for raw in incoming:
        if not isinstance(raw, dict):
            raise ValueError('Некорректная карточка.')
        cid = raw.get('card_id')
        if not isinstance(cid,str) or cid not in allowed or cid in seen:
            raise ValueError('Карточка не относится к текущим 107 товарам.')
        url = raw.get('source_url')
        digest = raw.get('body_sha256')
        text = raw.get('text')
        stamp = parse_datetime(str(raw.get('checked_at','')))
        if (not isinstance(url,str) or card_url(url) != allowed[cid]
                or not isinstance(digest,str) or not re.fullmatch('[a-f0-9]{64}',digest)
                or not isinstance(text,str) or not 20 <= len(text) <= 50000
                or not stamp or timezone.is_naive(stamp)
                or not timezone.now()-timedelta(hours=6) <= stamp <= timezone.now()+timedelta(minutes=5)
                or raw.get('http_status') != 200 or raw.get('city_id') != '750000000'):
            raise ValueError('Не подтверждены URL, дата или содержимое карточки.')
        seen.add(cid)
        cleaned.append(dict(batch=batch,card_id=cid,source_url=allowed[cid],
                            body_sha256=digest,checked_at=stamp,text=text))
    with transaction.atomic():
        batch.__class__.objects.select_for_update().get(pk=batch.pk)
        from .views import _latest_active_batch
        if _latest_active_batch().pk != batch.pk:
            raise ValueError('ACTIVE изменился.')
        created=0
        for row in cleaned:
            _, new=KaspiCardEvidence.objects.get_or_create(
                batch=batch,card_id=row['card_id'],body_sha256=row['body_sha256'],
                defaults={k:v for k,v in row.items() if k not in ('batch','card_id','body_sha256')})
            created += int(new)
    return len(cleaned),created
