from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import render


def batch(request, items, parameter='page', *, size=24):
    fragment = request.GET.get('_list')
    name = 'results' if parameter == 'page' else parameter.removesuffix('_page')
    if fragment and fragment != name:
        items = []
    return Paginator(items, size).get_page(request.GET.get(parameter))


def render_batches(request, template, context, *names):
    name = request.GET.get('_list')
    if name:
        if name not in (names or ('results',)):
            raise Http404
        template += '#' + name
        request.list_fragment = True
    return render(request, template, context)
