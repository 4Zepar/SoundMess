export function mountArtistStrip(root) {
    const strip = root.querySelector('#similar-artist-strip');
    const arrows = root.querySelector('.similar-artist-arrows');
    if (!strip || !arrows) return;

    const cards = [...strip.children];
    const [previous, next] = arrows.querySelectorAll('button');
    const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
    const controller = new AbortController();
    const { signal } = controller;
    let page;
    let step, end, lastPage;

    const updateVisibleCards = () => {
        const { left, right } = strip.getBoundingClientRect();
        for (const card of cards) {
            const bounds = card.getBoundingClientRect();
            card.inert = bounds.left < left - 1 || bounds.right > right + 1;
        }
    };

    const showPage = smooth => {
        arrows.hidden = lastPage === 0;
        previous.setAttribute('aria-disabled', String(page === 0));
        next.setAttribute('aria-disabled', String(page === lastPage));
        const left = page > 0 && page === lastPage ? end : page * step;
        strip.scrollTo({ left, behavior: smooth && !reducedMotion.matches ? 'smooth' : 'auto' });
        updateVisibleCards();
    };

    arrows.addEventListener('click', event => {
        const button = event.target.closest('[data-artist-step]');
        if (!button || button.getAttribute('aria-disabled') === 'true') return;
        page += Number(button.dataset.artistStep);
        showPage(true);
    }, { signal });
    strip.addEventListener('scroll', updateVisibleCards, { passive: true, signal });

    const resize = new ResizeObserver(() => {
        step = 3 * (cards[1].getBoundingClientRect().left - cards[0].getBoundingClientRect().left);
        end = Math.max(0, strip.scrollWidth - strip.clientWidth);
        lastPage = end > 1 && step > 0 ? Math.ceil((end - 1) / step) : 0;
        page ??= lastPage ? Math.ceil(Math.max(0, strip.scrollLeft - 1) / step) : 0;
        page = Math.min(page, lastPage);
        showPage(false);
    });
    resize.observe(strip);
    resize.observe(cards[0]);
    return () => {
        controller.abort();
        resize.disconnect();
    };
}
