from datetime import timedelta
from math import ceil
from pathlib import Path
import re
from smtplib import SMTPException

from django.conf import settings
from django.core.mail import get_connection
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.models import Count
from django.utils import timezone

from pc_store.models import BackgroundJob, CatalogSync, RadioMetric, Track
from pc_store.services.jobs import JOB_STATES, WORKER_HEARTBEAT


class Command(BaseCommand):
    help = 'Показывает состояние базы, очереди, каталога, почты и радио.'

    def add_arguments(self, parser):
        parser.add_argument('--check-smtp', action='store_true')
        parser.add_argument('--check', action='store_true', help='Завершиться с ошибкой при сбое очереди или превышении порога HTTP 5xx.')
        parser.add_argument('--nginx-log', type=Path, help='Журнал Nginx в формате soundmess.')

    def handle(self, *args, **options):
        now = timezone.now()
        yesterday = now - timedelta(days=1)
        heartbeat = BackgroundJob.objects.filter(pk=WORKER_HEARTBEAT).values_list('due_at', flat=True).first()
        worker_age = int((now - heartbeat).total_seconds()) if heartbeat else None
        healthy = worker_age is not None and worker_age < 120
        jobs = BackgroundJob.objects.filter(state__in=JOB_STATES)
        overdue = jobs.filter(due_at__lt=now - timedelta(minutes=2)).count()
        self.stdout.write(f'DB={connection.vendor} worker={"up" if healthy else "stale"} '
                          f'heartbeat_age_s={worker_age} jobs={jobs.count()} overdue={overdue} '
                          f'waveform_failed={Track.objects.filter(waveform_state="failed").count()}')
        provider_failures = CatalogSync.objects.filter(started_at__gte=yesterday).exclude(failure='').values(
            'provider', 'failure',
        ).annotate(total=Count('pk')).order_by('provider', 'failure')
        for row in provider_failures:
            self.stdout.write(f'catalog provider={row["provider"]} failure={row["failure"]} count={row["total"]}')
        events = RadioMetric.objects.filter(created_at__gte=yesterday)
        counts = dict(events.values('kind').annotate(total=Count('pk')).values_list('kind', 'total'))
        latest = events.filter(kind='started').order_by('-created_at').values_list('payload', flat=True)[:500]
        delays = sorted(row['delay_ms'] for row in latest)
        p75 = delays[ceil(len(delays) * .75) - 1] if delays else None
        self.stdout.write(f'radio_24h={counts} start_p75_ms={p75} sample={len(delays)}')
        self.stdout.write(f'mail_backend={settings.EMAIL_BACKEND.rsplit(".", 2)[-2]}')
        problems = []
        if not healthy or overdue:
            problems.append('Проверьте обработчик очереди.')
        if log := options['nginx_log']:
            total = errors = 0
            try:
                with Path(log).open(encoding='ascii', errors='replace') as lines:
                    for line in lines:
                        match = re.match(r'^(\d+(?:\.\d+)?) status=(\d{3}) ', line)
                        if not match:
                            raise CommandError('Журнал Nginx должен использовать формат soundmess.')
                        if yesterday.timestamp() <= float(match[1]) <= now.timestamp():
                            total += 1
                            errors += match[2].startswith('5')
            except OSError as error:
                raise CommandError(f'Не удалось прочитать журнал Nginx ({type(error).__name__}).') from None
            self.stdout.write(f'http_responses={total} http_5xx={errors}')
            if total and errors * 200 >= total:
                problems.append('Доля HTTP 5xx достигла 0,5%.')
        if options['check_smtp']:
            if settings.EMAIL_BACKEND != 'django.core.mail.backends.smtp.EmailBackend':
                raise CommandError('Для проверки нужен SMTP backend.')
            mail = get_connection(timeout=8)
            try:
                with mail:
                    pass
            except (OSError, SMTPException) as error:
                raise CommandError(f'SMTP недоступен ({type(error).__name__}).') from None
            self.stdout.write('smtp=connected')
        if options['check'] and problems:
            raise CommandError(' '.join(problems))
