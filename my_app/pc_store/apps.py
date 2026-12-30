from django.apps import AppConfig


class PcStoreConfig(AppConfig):
    name = 'pc_store'

    def ready(self):
        from . import search, signals  # noqa: F401
