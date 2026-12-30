import json
from functools import wraps

from django.utils.translation import gettext_lazy as translate_ui
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404, JsonResponse
from django.db import OperationalError

from pc_store.services.rate_limits import actor_key, consume


def json_body(request):
    try:
        data = json.loads(request.body or '{}')
    except (UnicodeDecodeError, ValueError) as error:
        raise ValidationError(translate_ui('Некорректный JSON.'), code='invalid_json') from error
    if not isinstance(data, dict):
        raise ValidationError(translate_ui('Ожидается JSON-объект.'), code='invalid_json')
    return data


def integer(value, label=translate_ui('Значение'), minimum=0, maximum=2**63 - 1):
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValidationError(f'{label}: требуется целое число.')
    try:
        result = int(value)
    except (TypeError, ValueError) as error:
        raise ValidationError(f'{label}: требуется целое число.') from error
    if result < minimum:
        raise ValidationError(f'{label}: минимальное значение — {minimum}.')
    if result > maximum:
        raise ValidationError(f'{label}: максимальное значение — {maximum}.')
    return result


def api_endpoint(*, methods=('POST',), authenticated=True, limit=None):
    def decorate(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if request.method not in methods:
                response = JsonResponse(
                    {'error': 'method_not_allowed', 'message': translate_ui('Метод не поддерживается.')},
                    status=405
                )
                response['Allow'] = ', '.join(methods)
                return response
            if authenticated and not request.user.is_authenticated:
                return JsonResponse(
                    {'error': 'authentication_required', 'message': translate_ui('Войдите в аккаунт.')},
                    status=401
                )
            try:
                if limit and request.method == 'POST':
                    scope, maximum = limit
                    if not consume(scope, actor_key(request), maximum):
                        return JsonResponse(
                            {'error': 'rate_limited', 'message': translate_ui('Слишком много запросов. Попробуйте через минуту.')},
                            status=429, headers={'Retry-After': '60'},
                        )
                return view(request, *args, **kwargs)
            except OperationalError:
                return JsonResponse(
                    {'error': 'temporarily_unavailable', 'message': translate_ui('Попробуйте ещё раз.')}, status=503,
                )
            except ValidationError as error:
                return JsonResponse(
                    {
                        'error': getattr(error, 'code', None) or 'invalid_request',
                        'message': ' '.join(error.messages)
                    },
                    status=400
                )
            except PermissionDenied:
                return JsonResponse(
                    {'error': 'permission_denied', 'message': translate_ui('Недостаточно прав.')},
                    status=403
                )
            except Http404:
                return JsonResponse({'error': 'not_found', 'message': translate_ui('Материал не найден.')}, status=404)
        return wrapped
    return decorate
