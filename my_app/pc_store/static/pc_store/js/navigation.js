import { tr } from './i18n.js';
import { confirmAction, toast } from './http.js?v=20261121';
import { showPageNotifications } from './notifications.js?v=20261121';
import { PageDialog } from './page-dialog.js?v=radio-library';
import { panelStylesReady } from './panel-styles.js';

function uploadPage(url, body, signal, report) {
    return new Promise((resolve, reject) => {
        const request = new XMLHttpRequest();
        request.open('POST', url);
        request.setRequestHeader('Accept', 'text/html');
        request.setRequestHeader('X-Requested-With', 'XMLHttpRequest');
        const abort = () => request.abort();
        signal.addEventListener('abort', abort, { once: true });
        request.addEventListener('loadend', () => signal.removeEventListener('abort', abort));
        request.upload.addEventListener('progress', report);
        request.addEventListener('load', () => resolve({
            url: request.responseURL, text: () => request.responseText,
        }));
        request.addEventListener('error', () => reject(new Error('Upload failed')));
        request.addEventListener('abort', () => reject(new DOMException('Upload aborted', 'AbortError')));
        request.send(body);
    });
}

function restoreSelectedFiles(form, data) {
    if (!form || typeof DataTransfer === 'undefined') return;
    for (const input of form.querySelectorAll('input[type="file"]:not([aria-invalid="true"])')) {
        const file = data.get(input.name);
        if (!(file instanceof File) || !file.size) continue;
        const transfer = new DataTransfer();
        transfer.items.add(file);
        input.files = transfer.files;
        input.dispatchEvent(new Event('change', { bubbles: true }));
    }
}

function focusSelector(element) {
    if (element?.id) return '#' + CSS.escape(element.id);
    const scope = element?.closest('#workspace, .sidebar, .mobile-tabs');
    if (!scope || !element.matches('a[href]')) return null;
    const parent = scope.id ? '#' + scope.id : '.' + scope.classList[0];
    return parent + ' a[href="' + CSS.escape(element.getAttribute('href')) + '"]';
}

export class Navigation {
    constructor({ lists, mount, unmount, mountDialog }) {
        this.lists = lists;
        this.mount = mount;
        this.unmount = unmount;
        this.mountDialog = mountDialog;
        this.controller = null;
        this.pageDialog = new PageDialog(() => this.dismissPageDialog());
        history.scrollRestoration = 'manual';
        const referrer = document.referrer && new URL(document.referrer);
        const sameSiteArrival = history.length > 1 && referrer
            && referrer.origin === location.origin && referrer.pathname !== location.pathname;
        history.replaceState({
            ...history.state,
            soundmessBack: history.state?.soundmessBack ?? Boolean(sameSiteArrival),
            scroll: history.state?.scroll ?? document.getElementById('workspace').scrollTop,
        }, '');
        document.addEventListener('click', event => this.onClick(event));
        document.addEventListener('submit', event => this.onSubmit(event));
        window.addEventListener('popstate', event => {
            this.navigate(location.href, {
                history: false, scroll: event.state?.scroll || 0,
                batches: event.state?.batches || {}, focusSelector: event.state?.focus,
            });
        });
        const formPage = document.querySelector('[data-page-dialog]');
        if (formPage) {
            this.pageDialog.show(formPage, location.href, { direct: true });
            this.mountDialog();
        }
        showPageNotifications(document);
    }

    async navigate(url, options = {}) {
        this.controller?.abort();
        const controller = new AbortController();
        this.controller = controller;
        const active = document.activeElement;
        const focus = options.preserveFocus && active?.id ? {
            id: active.id, start: active.selectionStart, end: active.selectionEnd,
        } : null;
        const workspace = document.getElementById('workspace');
        const filtersOpen = options.preserveFocus && workspace.querySelector('details.filters')?.open;
        const scroll = options.preserveScroll ? workspace.scrollTop : options.scroll || 0;
        const trigger = options.trigger || active;
        const loader = document.getElementById('navigation-loading');
        let showLoader;
        if (!options.preserveFocus && !options.upload && !this.pageDialog.dialog.open) {
            showLoader = setTimeout(() => {
                workspace.inert = true;
                loader.hidden = false;
            }, 200);
        }
        const stopLoading = () => {
            clearTimeout(showLoader);
            workspace.inert = false;
            loader.hidden = true;
        };
        controller.signal.addEventListener('abort', stopLoading, { once: true });
        document.documentElement.classList.add('is-navigating');
        try {
            const response = options.upload ? await uploadPage(url, options.body, controller.signal, options.upload) : await fetch(url, {
                method: options.method || 'GET', body: options.body,
                signal: controller.signal, credentials: 'same-origin',
                headers: {
                    Accept: 'text/html', 'X-Requested-With': 'XMLHttpRequest', 'X-SoundMess-Navigation': 'shell',
                },
            });
            const [html] = await Promise.all([response.text(), panelStylesReady]);
            if (controller.signal.aborted) return;
            const next = new DOMParser().parseFromString(html, 'text/html');
            const shell = next.getElementById('app-shell');
            if (!shell) {
                location.assign(response.url || url);
                return;
            }
            if (document.documentElement.lang !== next.documentElement.lang) {
                location.assign(response.url || url);
                return;
            }
            const formPage = shell.querySelector('[data-page-dialog]');
            if (formPage) {
                await this.pageDialog.closing;
                if (controller.signal.aborted) return;
                this.unmount();
                document.querySelectorAll('dialog[open]:not(#page-dialog)').forEach(dialog => dialog.close());
                for (const menu of document.querySelectorAll('.mobile-more[open], .sidebar-more[open]')) menu.open = false;
                this.applyAppearance(next);
                this.pageDialog.show(formPage, response.url || url, {
                    direct: options.history === false, trigger,
                });
                this.mountDialog();
                showPageNotifications(shell, formPage);
                if (options.upload) restoreSelectedFiles(formPage.querySelector('form'), options.body);
                return;
            }
            const returnToBackground = this.pageDialog.dialog.open && response.url === location.href;
            await this.pageDialog.close();
            if (controller.signal.aborted) return;
            this.unmount();
            const batches = this.lists.snapshot();
            this.lists.unmount();
            document.querySelectorAll('dialog[open]').forEach(dialog => dialog.close());
            shell.querySelectorAll('script:not([type="application/json"])').forEach(script => script.remove());
            if (options.history !== false) {
                const state = { ...history.state, scroll: workspace.scrollTop, batches };
                const requested = new URL(url, location.href);
                const target = new URL(response.url || requested.href);
                if (requested.pathname === target.pathname) target.hash = requested.hash;
                if (options.replace || target.href === location.href) {
                    history.replaceState({ ...state, scroll }, '', target);
                } else {
                    history.replaceState({ ...state, focus: focusSelector(trigger) }, '');
                    history.pushState({ scroll, soundmessBack: true }, '', target);
                }
            }
            const filters = shell.querySelector('details.filters');
            if (filters && filtersOpen) filters.open = true;
            const previousShell = document.getElementById('app-shell');
            if (options.preserveScroll && previousShell.dataset.user === shell.dataset.user &&
                previousShell.querySelector('#panel-history .history-more[open]')) {
                shell.querySelector('#panel-history .history-more')?.setAttribute('open', '');
            }
            const pinScroll = previousShell.dataset.user === shell.dataset.user
                ? previousShell.querySelector('.sidebar-pins [data-pin-region]')?.scrollTop : 0;
            previousShell.replaceWith(shell);
            const pins = shell.querySelector('.sidebar-pins [data-pin-region]');
            if (pins && pinScroll) pins.scrollTop = pinScroll;
            stopLoading();
            this.applyAppearance(next);
            document.title = next.title;
            document.querySelector('meta[name="description"]').content = next.querySelector('meta[name="description"]').content;
            const csrf = next.querySelector('meta[name="csrf-token"]');
            if (csrf) document.querySelector('meta[name="csrf-token"]').content = csrf.content;
            this.mount();
            this.lists.mount();
            showPageNotifications(shell);
            await this.lists.restore(options.batches || (returnToBackground || (options.replace && options.preserveScroll) ? batches : {}), controller.signal);
            if (controller.signal.aborted) return;
            document.getElementById('workspace').scrollTop = returnToBackground ? workspace.scrollTop : scroll;
            const hash = new URL(url, location.href).hash;
            const section = hash && document.getElementById(hash.slice(1));
            if (section && options.history !== false && !options.preserveFocus) {
                section.scrollIntoView({ block: 'start' });
                section.querySelector('input[type="search"]')?.focus({ preventScroll: true });
                return;
            }
            const field = focus && document.getElementById(focus.id);
            if (field) {
                field.focus({ preventScroll: true });
                if (field.setSelectionRange && focus.start !== null) {
                    try { field.setSelectionRange(focus.start, focus.end); } catch { /* Non-text inputs have no selection. */ }
                }
            } else if (options.focusSelector) {
                const previous = document.querySelector(options.focusSelector);
                (previous?.getClientRects().length ? previous : document.getElementById('main-content')).focus({ preventScroll: true });
            } else {
                (document.querySelector('[aria-invalid="true"]') || document.getElementById('main-content')).focus({ preventScroll: true });
            }
        } catch (error) {
            if (error.name !== 'AbortError') toast(tr('Не удалось загрузить страницу. Проверьте соединение и повторите.'), true);
        } finally {
            if (this.controller === controller) {
                stopLoading();
                document.documentElement.classList.remove('is-navigating');
            }
        }
    }

    applyAppearance(next) {
        const root = document.documentElement;
        for (const key of ['accent', 'theme']) {
            const value = next.documentElement.dataset[key];
            if (root.dataset[key] !== value) root.dataset[key] = value;
        }
        for (const property of ['--accent', '--accent-rgb', '--accent-contrast', '--accent-ink']) {
            const value = next.documentElement.style.getPropertyValue(property);
            if (root.style.getPropertyValue(property) !== value) root.style.setProperty(property, value);
        }
        document.querySelector('meta[name="theme-color"]').content = next.querySelector('meta[name="theme-color"]').content;
        const favicon = document.querySelector('link[rel="icon"]');
        const nextFavicon = next.querySelector('link[rel="icon"]').getAttribute('href');
        if (favicon.getAttribute('href') !== nextFavicon) favicon.setAttribute('href', nextFavicon);
    }

    login() {
        const url = new URL(document.body.dataset.loginUrl, location.origin);
        url.searchParams.set('next', location.pathname + location.search + location.hash);
        this.navigate(url.href);
    }

    async dismissPageDialog() {
        if (this.pageDialog.closing || this.pageDialog.content.querySelector('[data-submitting="true"]')) return;
        this.controller?.abort();
        const fallback = this.pageDialog.fallback;
        await this.pageDialog.close();
        this.unmount();
        if (fallback) this.navigate(fallback, { replace: true });
    }

    onClick(event) {
        const anchor = event.target.closest('a[href]');
        if (!anchor || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        const url = new URL(anchor.href, location.href);
        if (url.origin !== location.origin || !['http:', 'https:'].includes(url.protocol) || anchor.target || anchor.hasAttribute('download') || url.pathname.startsWith('/admin/')) return;
        if (url.pathname === location.pathname && url.search === location.search && url.hash) {
            const tab = document.querySelector('[data-tab="' + CSS.escape(url.hash.slice(1)) + '"]');
            if (tab) {
                event.preventDefault();
                const menu = anchor.closest('.mobile-more, .sidebar-more');
                if (menu) menu.open = false;
                tab.click();
                tab.focus({ preventScroll: true });
                return;
            }
            if (url.hash === '#catalog-search') {
                event.preventDefault();
                const search = document.getElementById('catalog-search');
                search?.scrollIntoView({ block: 'start' });
                search?.querySelector('input[type="search"]')?.focus({ preventScroll: true });
            }
            return;
        }
        event.preventDefault();
        if (anchor.hasAttribute('data-page-back')) {
            if (this.pageDialog.dialog.contains(anchor)) {
                this.dismissPageDialog();
                return;
            }
            if (!anchor.hasAttribute('data-back-home') && history.state?.soundmessBack) {
                history.back();
                return;
            }
        }
        const menu = anchor.closest('.mobile-more');
        const menuOpener = anchor.closest('.media-menu') && document.querySelector('[aria-controls="media-menu"][aria-expanded="true"]');
        const trigger = menu?.querySelector('summary') || menuOpener || anchor;
        if (menu) {
            menu.open = false;
            trigger.focus({ preventScroll: true });
        }
        if (url.href !== location.href || this.pageDialog.dialog.open) this.navigate(url.href, { trigger });
    }

    async onSubmit(event) {
        const form = event.target;
        if (!(form instanceof HTMLFormElement)) return;
        if (form.matches('[data-profile-language]') && this.pageDialog.content.contains(form) && !this.pageDialog.direct) {
            form.elements.next.value = location.pathname + location.search + location.hash;
        }
        if (form.matches('[data-comment-form], [data-native], [data-radio-preferences], [data-equalizer-form]')) return;
        event.preventDefault();
        if (form.dataset.submitting === 'true') return;
        form.dataset.submitting = 'true';
        const decision = event.submitter?.value;
        const review = form.hasAttribute('data-review-form') && ['hidden', 'rejected'].includes(decision);
        const confirmation = form.dataset.confirm || (review && (
            decision === 'hidden' ? tr('Скрыть публикацию из каталога?') : tr('Отклонить материал?')
        ));
        if (confirmation && !await confirmAction(confirmation, event.submitter)) {
            delete form.dataset.submitting;
            return;
        }
        const data = new FormData(form, event.submitter);
        const method = (form.getAttribute('method') || 'GET').toUpperCase();
        const formUrl = this.pageDialog.content.contains(form) ? this.pageDialog.url : location.href;
        const target = new URL(form.getAttribute('action') || formUrl, formUrl);
        if (method === 'GET') {
            target.search = '';
            for (const [key, value] of data) if (typeof value === 'string' && value.trim()) target.searchParams.append(key, value);
        }
        const buttons = [...form.querySelectorAll('button[type="submit"], button:not([type])')];
        buttons.forEach(button => { button.disabled = true; });
        const progress = form.querySelector('[data-upload-progress]');
        const hasFile = [...data.values()].some(value => value instanceof File && value.size);
        let upload;
        if (method === 'POST' && progress && hasFile) {
            const bar = progress.querySelector('progress');
            const label = progress.querySelector('[role="status"]');
            progress.hidden = false;
            bar.removeAttribute('value');
            label.textContent = tr('Загружаем файлы…');
            upload = event => {
                if (!event.lengthComputable) return;
                const percent = Math.round(event.loaded / event.total * 100);
                bar.value = percent;
                label.textContent = percent === 100 ? tr('Проверяем файлы…') : tr('Загрузка · ') + percent + '%';
            };
        }
        await this.navigate(target.href, {
            method, upload, ...(method === 'POST' ? { body: data } : {}),
            preserveScroll: form.hasAttribute('data-filter-form'),
            preserveFocus: form.hasAttribute('data-filter-form'),
        });
        if (progress) progress.hidden = true;
        buttons.forEach(button => { button.disabled = false; });
        delete form.dataset.submitting;
    }
}
