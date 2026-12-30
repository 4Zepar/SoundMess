from time import monotonic, sleep

from django.core.management.base import BaseCommand
from django.db import OperationalError, close_old_connections

from pc_store.services.jobs import prune_jobs, record_worker_heartbeat, run_next


class Command(BaseCommand):
    help = 'Обрабатывает проверки треков, внешний поиск и формы волн из общей очереди.'

    def add_arguments(self, parser):
        parser.add_argument('--once', action='store_true')

    def handle(self, *args, **options):
        if options['once']:
            run_next()
            return
        next_cleanup = 0
        next_heartbeat = 0
        try:
            while True:
                close_old_connections()
                try:
                    if monotonic() >= next_heartbeat:
                        record_worker_heartbeat()
                        next_heartbeat = monotonic() + 30
                    if monotonic() >= next_cleanup:
                        prune_jobs()
                        next_cleanup = monotonic() + 300
                    if run_next():
                        continue
                except OperationalError:
                    close_old_connections()
                sleep(1)
        except KeyboardInterrupt:
            return
