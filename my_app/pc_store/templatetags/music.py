from django import template
from django.core.exceptions import SuspiciousFileOperation

register = template.Library()


@register.filter
def action_label(value):
    return {
        'approved': 'Одобрено',
        'rejected': 'Отклонено',
        'hidden': 'Скрыто',
        'restored': 'Восстановлено',
        'deleted': 'Удалено',
        'balance_adjustment': 'Корректировка баланса',
        'active': 'Доступ к аккаунту',
        'role': 'Права доступа',
        'rename': 'Смена имени'
    }.get(value, value)


@register.filter
def target_label(value):
    return {
        'track': 'Трек',
        'album': 'Релиз',
        'artist': 'Заявка артиста',
        'comment': 'Комментарий',
        'user': 'Пользователь',
        'wallet_transaction': 'Операция'
    }.get(value, value)


@register.filter
def image_url(field):
    if not field:
        return ''
    try:
        return field.url if field.storage.exists(field.name) else ''
    except (ValueError, OSError, SuspiciousFileOperation):
        return ''


@register.filter
def duration(value):
    seconds = int(value or 0)
    return f'{seconds // 60}:{seconds % 60:02d}'


@register.simple_tag(takes_context=True)
def page_query(context, page):
    query = context['request'].GET.copy()
    query['page'] = page
    return query.urlencode()


@register.simple_tag(takes_context=True)
def pagination_filters(context):
    names = {'q', 'status', 'artist', 'release_kind', 'list_page'}
    filter_form = context.get('filter_form')
    if filter_form is not None:
        names.update(filter_form.fields)
    return [(key, value) for key, values in context['request'].GET.lists() if key in names for value in values]
