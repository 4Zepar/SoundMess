const PREFETCH_DISTANCE = 240;

export class InfiniteLists {
    constructor(player, enhance) {
        this.player = player;
        this.enhance = enhance;
        this.lists = new Map();
        document.addEventListener('click', event => {
            const link = event.target.closest('[data-load-more] a');
            if (!link || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
            const list = this.lists.get(link.closest('[data-load-more]').dataset.loadMore);
            if (!list) return;
            event.preventDefault();
            this.load(list, { focus: document.activeElement === link });
        }, true);
    }

    mount() {
        this.workspace = document.getElementById('workspace');
        this.controller = new AbortController();
        this.lists = new Map();
        for (const end of this.workspace.querySelectorAll('[data-load-more]')) {
            const name = end.dataset.loadMore;
            const items = this.workspace.querySelector('[data-list-items="' + CSS.escape(name) + '"]');
            if (items) this.lists.set(name, { name, items, end, link: end.querySelector('a'), loaded: 0 });
        }
        if (!this.lists.size) return;
        this.workspace.addEventListener('scroll', () => {
            if (!this.frame) this.frame = requestAnimationFrame(() => {
                this.frame = 0;
                this.check();
            });
        }, { passive: true, signal: this.controller.signal });
    }

    unmount() {
        this.controller?.abort();
        cancelAnimationFrame(this.frame);
        this.frame = 0;
    }

    check() {
        if (!this.workspace.scrollTop || document.documentElement.classList.contains('is-navigating')
            || document.querySelector('dialog:modal')) return;
        const viewport = this.workspace.getBoundingClientRect();
        for (const list of this.lists.values()) {
            if (list.failed || !list.end.getClientRects().length) continue;
            const end = list.end.getBoundingClientRect();
            if (end.bottom >= viewport.top && end.top <= viewport.bottom + PREFETCH_DISTANCE) this.load(list);
        }
    }

    snapshot() {
        return Object.fromEntries([...this.lists.values()].filter(list => list.loaded).map(list => [list.name, list.loaded]));
    }

    async restore(snapshot, signal) {
        for (const [name, count] of Object.entries(snapshot)) {
            const list = this.lists.get(name);
            if (!list) continue;
            while (!signal.aborted && list.loaded < count && list.end.isConnected) {
                if (!await this.load(list, { signal })) break;
            }
        }
    }

    async load(list, { signal = this.controller.signal, focus = false } = {}) {
        if (list.pending || !list.end.isConnected) return false;
        list.pending = true;
        list.failed = false;
        const { items, end, link, name } = list;
        const status = end.querySelector('[role="status"]');
        const skeleton = end.querySelector('.loading-skeleton');
        const url = new URL(link.href);
        url.hash = '';
        url.searchParams.set('_list', name);
        items.setAttribute('aria-busy', 'true');
        link.setAttribute('aria-disabled', 'true');
        status.textContent = end.dataset.loading;
        if (skeleton) skeleton.hidden = false;
        try {
            const response = await fetch(url, { signal });
            if (!response.ok || response.redirected) throw new Error('List unavailable');
            const html = new DOMParser().parseFromString(await response.text(), 'text/html');
            const incoming = html.querySelector('[data-list-items="' + CSS.escape(name) + '"]');
            if (signal.aborted || !end.isConnected) return false;
            const seen = new Set([...items.children].map(node => node.dataset.listItem));
            const rows = [...(incoming?.children || [])].filter(node => {
                const key = node.dataset.listItem;
                if (!key || seen.has(key)) return false;
                seen.add(key);
                return true;
            });
            const before = items.querySelector(':scope > [data-list-local]');
            if (incoming && rows.length) this.enhance(incoming);
            for (const row of rows) items.insertBefore(row, before);
            const next = html.querySelector('[data-load-more="' + CSS.escape(name) + '"] a');
            const linkFocused = document.activeElement === link;
            if (next && new URL(next.getAttribute('href'), url).href !== link.href) {
                link.href = new URL(next.getAttribute('href'), url).href;
            } else {
                end.remove();
            }
            if (linkFocused && (focus || !end.isConnected)) {
                const target = rows[0] || items;
                target.tabIndex = -1;
                target.focus({ preventScroll: true });
            }
            list.loaded += 1;
            if (signal === this.controller.signal && !document.documentElement.classList.contains('is-navigating')) {
                history.replaceState({ ...history.state, batches: this.snapshot(), scroll: this.workspace.scrollTop }, '');
            }
            this.player.listExtended(items, rows);
            return true;
        } catch {
            if (!signal.aborted) {
                list.failed = true;
                status.textContent = end.dataset.error;
            }
            return false;
        } finally {
            list.pending = false;
            if (skeleton) skeleton.hidden = true;
            items.removeAttribute('aria-busy');
            link.removeAttribute('aria-disabled');
            if (!list.failed) status.textContent = '';
        }
    }
}
