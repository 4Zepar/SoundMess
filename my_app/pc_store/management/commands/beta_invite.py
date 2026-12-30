from datetime import timedelta
from secrets import token_urlsafe

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from pc_store.models import BetaInvite
from pc_store.services.confirmation import token_hash


class Command(BaseCommand):
    help = 'Выпускает одноразовый код для регистрации в закрытой бете.'

    def add_arguments(self, parser):
        parser.add_argument('--days', type=int, default=7)

    def handle(self, *args, **options):
        days = options['days']
        if not 1 <= days <= 30:
            raise CommandError('Срок приглашения должен составлять от 1 до 30 дней.')
        code = token_urlsafe(24)
        BetaInvite.objects.create(key=token_hash(code), expires_at=timezone.now() + timedelta(days=days))
        self.stdout.write(code)
