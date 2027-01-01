from django.utils.translation import gettext_lazy as translate_ui
from django.db import models

HISTORY_LIMIT = 20

ACCENTS = {
    'orange': ('#ff620f', translate_ui('Оранжевый')),
    'cyan': ('#4ad9cb', translate_ui('Бирюзовый')),
    'violet': ('#b39bff', translate_ui('Фиолетовый')),
    'pink': ('#ff8cc5', translate_ui('Розовый')),
    'lime': ('#bbe36b', translate_ui('Лаймовый')),
    'blue': ('#72b7ff', translate_ui('Синий')),
}
SITE_THEMES = (('dark', translate_ui('Тёмная')), ('light', translate_ui('Светлая')))
SITE_LANGUAGES = (('ru', 'Русский'), ('en', 'English'))
EQ_FREQUENCIES = (60, 170, 310, 600, 1000, 3000, 6000, 12000, 14000, 16000)
MIN_ARTIST_TRACKS = 5
EXTERNAL_CATALOG_LIMIT = 2000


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
