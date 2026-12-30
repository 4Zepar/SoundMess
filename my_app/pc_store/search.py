from django.db.backends.signals import connection_created
from django.db.models import CharField, Q
from django.db.models.functions import Lower
from django.dispatch import receiver


def text_matches(field, text, lookup='contains'):
    suffix = 'i' + lookup if text.isascii() else 'search_lower__' + lookup
    return Q(**{f'{field}__{suffix}': text.lower()})


@CharField.register_lookup
class SearchLower(Lower):
    lookup_name = 'search_lower'

    def as_sqlite(self, compiler, connection, **kwargs):
        return self.as_sql(compiler, connection, function='soundmess_lower', **kwargs)

    def as_postgresql(self, compiler, connection, **kwargs):
        # PostgreSQL's C locale only lowercases ASCII. Keep Cyrillic search working there too.
        uppercase = 'АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯІЇЄЎҐ'
        sql, params = super().as_sql(compiler, connection, **kwargs)
        return f'TRANSLATE({sql}, %s, %s)', (*params, uppercase, uppercase.lower())


@receiver(connection_created)
def register_text_search(sender, connection, **kwargs):
    if connection.vendor == 'sqlite':
        connection.connection.create_function(
            'soundmess_lower', 1, lambda value: value.lower() if value is not None else None,
            deterministic=True,
        )
