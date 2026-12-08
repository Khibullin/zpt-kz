"""Explain observed evidence without claiming an unverified mismatch as fact."""


def review_details(item):
    reason = item['reason']
    status = item['match_status']
    note = item['note'] or ''
    title, action = reason or 'Снизить цену', ''
    candidate = ''
    marker = 'Минимальное наблюдаемое предложение: '
    if marker in note:
        candidate = note.split(marker, 1)[1].split(' Проверено карточек:', 1)[0].strip()
    if reason == 'Цена не требует снижения':
        title = 'Ручная цена сохранена' if item['manual_price'] is not None else 'Снижение не требуется'
        action = 'Цена оставлена вами без изменения.' if item['manual_price'] == item['current'] else 'Наша цена уже равна расчётной или ниже.'
    elif status in ('unconfirmed', 'not_found') and not item['confirmed']:
        if not item['minimum']:
            title = 'Нет подтверждённой цены конкурента'
            action = 'Найдите подходящую карточку или укажите проверенную цену вручную.'
        elif 'В ACTIVE указан воздушный фильтр' in note and 'салон' in note:
            title = 'Различается тип фильтра'
            action = 'В ACTIVE — воздушный, в Kaspi — салонный. Проверьте тип детали.'
        else:
            title = 'Совпадение не подтверждено'
            action = 'Сверьте полный артикул, производителя и количество в комплекте.'
    elif status == 'analogue' and not item['confirmed']:
        title = 'Другой бренд / аналог'
        action = 'Проверьте, подходит ли это предложение для сравнения с вашим товаром.'
    elif item['needs_floor']:
        title = 'Не задан допустимый минимум'
        action = 'Укажите его в «Изменить». Совпадение товара подтверждено.'
    elif reason == 'Подтвердите комплектность':
        action = 'Проверьте количество у нас и у конкурента в «Изменить» и подтвердите.'
    elif reason == 'Подтвердите ручную цену':
        action = 'Подтвердите цену и комплектность в «Изменить».'
    return {'review_title': title, 'review_action': action, 'candidate': candidate}
