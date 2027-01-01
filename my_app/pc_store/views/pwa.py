from django.http import HttpResponse, JsonResponse
from django.template.loader import render_to_string
from django.templatetags.static import static
from django.urls import reverse
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_safe


@require_safe
@cache_control(no_cache=True)
def manifest(request):
    home = reverse('home')
    return JsonResponse({
        'id': home,
        'name': 'SoundMess',
        'short_name': 'SoundMess',
        'lang': 'ru',
        'description': 'Независимая музыка и персональное радио',
        'categories': ['music', 'entertainment'],
        'start_url': home,
        'scope': home,
        'display': 'standalone',
        'background_color': '#101010',
        'theme_color': '#101010',
        'icons': [
            {
                'src': static(f'pc_store/pwa/{filename}.png'),
                'sizes': f'{size}x{size}',
                'type': 'image/png',
                'purpose': purpose,
            }
            for filename, size, purpose in (
                ('icon-192', 192, 'any'), ('icon-512', 512, 'any'), ('maskable-512', 512, 'maskable'),
            )
        ],
        'shortcuts': [
            {'name': 'Радио', 'url': reverse('radio_page')},
            {'name': 'Медиатека', 'url': reverse('profile')},
        ],
    }, content_type='application/manifest+json')


@require_safe
@cache_control(no_cache=True)
def service_worker(request):
    # Keep the installed script identical for guests and signed-in accounts.
    return HttpResponse(render_to_string('pwa/service-worker.js'), content_type='text/javascript; charset=utf-8')
