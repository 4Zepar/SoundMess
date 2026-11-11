from django.utils.translation import gettext_lazy as translate_ui
from django.utils.translation import gettext_lazy as translate_ui
from django.db import models

HISTORY_LIMIT = 20

ACCENTS = (
    ('orange', translate_ui('Оранжевый')), ('cyan', translate_ui('Бирюзовый')), ('violet', translate_ui('Фиолетовый')),
    ('pink', translate_ui('Розовый')), ('lime', translate_ui('Лаймовый')), ('blue', translate_ui('Синий')),
)
SITE_LANGUAGES = (('ru', 'Русский'), ('en', 'English'))
EQ_FREQUENCIES = (60, 170, 350, 1000, 3500, 10000)
MIN_ARTIST_TRACKS = 5
EXTERNAL_CATALOG_LIMIT = 500


class PublicationStatus(models.TextChoices):
    DRAFT = 'draft', translate_ui('Черновик')
    PENDING = 'pending', translate_ui('На проверке')
    APPROVED = 'approved', translate_ui('Опубликован')
    REJECTED = 'rejected', translate_ui('Отклонён')
    HIDDEN = 'hidden', translate_ui('Скрыт')


class ReleaseType(models.TextChoices):
    SINGLE = 'single', translate_ui('Сингл')
    ALBUM = 'album', translate_ui('Альбом')
    EP = 'ep', 'EP'
    MIXTAPE = 'mixtape', translate_ui('Микстейп')


GENRES = (
    ('rock', translate_ui('Рок')), ('hiphop', translate_ui('Хип-хоп')), ('phonk', translate_ui('Фонк')),
    ('indie', translate_ui('Инди')), ('electronic', translate_ui('Электроника')), ('pop', translate_ui('Поп')),
    ('jazz', translate_ui('Джаз')), ('classical', translate_ui('Классика')), ('other', translate_ui('Другое')),
)
MOODS = (
    ('energetic', translate_ui('Энергичный')), ('relax', translate_ui('Релакс')), ('sad', translate_ui('Грустный')),
    ('melancholic', translate_ui('Меланхоличный')), ('happy', translate_ui('Радостный')), ('neutral', translate_ui('Нейтральный')),
)
TEMPOS = (('slow', translate_ui('Медленный')), ('medium', translate_ui('Умеренный')), ('fast', translate_ui('Быстрый')))
