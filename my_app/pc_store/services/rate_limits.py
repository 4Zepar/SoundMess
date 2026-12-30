from datetime import datetime, timezone as utc
from hashlib import sha256
from ipaddress import ip_address

from django.conf import settings
from django.db.models import F
from django.utils import timezone

from pc_store.models import RequestBudget


def client_ip(request):
    address = request.META.get('REMOTE_ADDR', '')
    if settings.SOUNDMESS_TRUST_PROXY_IP and address in {'127.0.0.1', '::1'}:
        try:
            return str(ip_address(request.META.get('HTTP_X_REAL_IP', '')))
        except ValueError:
            pass
    return address


def actor_key(request):
    return f'user:{request.user.pk}' if request.user.is_authenticated else f'ip:{client_ip(request)}'


def consume(scope, actor, limit, seconds=60):
    window = int(timezone.now().timestamp()) // seconds
    key = sha256(f'{scope}:{actor}:{window}'.encode()).hexdigest()
    expires = datetime.fromtimestamp((window + 1) * seconds, tz=utc.utc)
    RequestBudget.objects.get_or_create(pk=key, defaults={'expires_at': expires})
    return bool(RequestBudget.objects.filter(pk=key, hits__lt=limit).update(hits=F('hits') + 1))
