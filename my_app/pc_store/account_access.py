from django.conf import settings
from django.contrib.auth.backends import ModelBackend
from django.utils import translation
from django.utils.cache import patch_vary_headers

from .models import AccountConfirmation


class ConfirmedAccountBackend(ModelBackend):
    def user_can_authenticate(self, user):
        return super().user_can_authenticate(user) and not AccountConfirmation.objects.filter(user_id=user.pk).exists()


class ProfileLocaleMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated:
            language = request.user.profile.language
        else:
            language = request.COOKIES.get(settings.LANGUAGE_COOKIE_NAME, settings.LANGUAGE_CODE)
        if language not in dict(settings.LANGUAGES):
            language = settings.LANGUAGE_CODE
        request.LANGUAGE_CODE = language
        with translation.override(language):
            response = self.get_response(request)
        response.setdefault('Content-Language', language)
        patch_vary_headers(response, ('Cookie',))
        if response.get('Content-Type', '').startswith('text/html'):
            patch_vary_headers(response, ('Save-Data',))
        if request.path_info.startswith((
            '/admin/', '/account/', '/profile/', '/moderation/', '/artist/dashboard/',
            '/artist/application/', '/artist/track/', '/login/', '/register/', '/upload/', '/wallet/', '/feed/',
        )):
            response.setdefault('X-Robots-Tag', 'noindex, nofollow')
        return response
