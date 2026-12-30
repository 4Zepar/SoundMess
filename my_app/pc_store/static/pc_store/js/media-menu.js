import { panelTriggerReady } from './panel-styles.js';

function menuBounds(trigger) {
    const viewport = window.visualViewport;
    let left = viewport?.offsetLeft ?? 0, top = viewport?.offsetTop ?? 0;
    let right = left + (viewport?.width ?? innerWidth), bottom = top + (viewport?.height ?? innerHeight);
    const frame = trigger.closest('#workspace, .now-scroll, .dialog-body, .page-dialog-scroll');
    if (frame) {
        const rect = frame.getBoundingClientRect();
        const x = rect.left + frame.clientLeft, y = rect.top + frame.clientTop;
        const header = frame.querySelector('.page-back-bar, .artist-list-header');
        left = Math.max(left, x);
        right = Math.min(right, x + frame.clientWidth);
        top = Math.max(top, y, header?.getBoundingClientRect().bottom ?? y);
        bottom = Math.min(bottom, y + frame.clientHeight);
    }
    const pad = 6;
    // In a very short panel, reserve one 24px action plus its border and padding.
    const insetY = Math.max(0, Math.min(pad, (bottom - top - 28) / 2));
    return { left: left + pad, top: top + insetY, right: right - pad, bottom: bottom - insetY };
}

function blockBackgroundScroll(event) {
    if (!event.ctrlKey && !(event.touches?.length > 1)) event.preventDefault();
}

// A short viewport or a large collection can need more than one page of commands.
class MenuPages {
    constructor(panel) {
        this.panel = panel;
        this.controls = panel.querySelector('[data-menu-pages]');
        this.previous = this.controls.querySelector('[data-menu-step="-1"]');
        this.next = this.controls.querySelector('[data-menu-step="1"]');
        this.number = this.controls.querySelector('[data-page-number]');
        this.pages = [];
        this.index = 0;
    }

    fit(height, preferred) {
        const previousItem = this.pages[this.index]?.[0];
        this.pages = [];
        this.index = 0;
        this.controls.hidden = true;
        this.panel.removeAttribute('data-limit-labels');
        for (const item of this.panel.querySelectorAll('[data-menu-offpage]')) item.removeAttribute('data-menu-offpage');
        if (this.panel.getBoundingClientRect().height <= height) return;

        this.controls.hidden = false;
        const items = [...this.panel.querySelectorAll(':scope > .media-menu-action:not([hidden],[data-menu-back]), .playlist-options > :not([hidden])')];
        const total = items.reduce((sum, item) => sum + item.getBoundingClientRect().height, 0);
        const room = height - (this.panel.getBoundingClientRect().height - total);
        const oversized = items.find(item => item.matches('.playlist-option') && item.offsetHeight > room);
        if (oversized) {
            const label = oversized.querySelector('span');
            const lineHeight = parseFloat(getComputedStyle(label).lineHeight);
            const lines = Math.max(1, Math.floor((room - oversized.offsetHeight + label.offsetHeight) / lineHeight));
            this.panel.style.setProperty('--menu-label-lines', lines);
            this.panel.setAttribute('data-limit-labels', '');
        }

        let page = [], used = 0;
        for (const item of items) {
            const size = item.getBoundingClientRect().height;
            if (page.length && used + size > room) {
                this.pages.push(page);
                page = [];
                used = 0;
            }
            page.push(item);
            used += size;
        }
        if (page.length) this.pages.push(page);
        if (this.pages.length < 2) { this.controls.hidden = true; return; }
        const keep = items.includes(preferred) ? preferred : previousItem;
        this.select(Math.max(0, this.pages.findIndex(group => group.includes(keep))));
    }

    select(index) {
        if (!this.pages[index]) return;
        this.index = index;
        this.pages.forEach((group, page) => {
            for (const item of group) item.toggleAttribute('data-menu-offpage', page !== index);
        });
        this.previous.disabled = index === 0;
        this.next.disabled = index === this.pages.length - 1;
        this.number.textContent = (index + 1) + ' / ' + this.pages.length;
    }
}

export class MediaMenu {
    constructor(element, playlists) {
        this.element = element;
        this.playlists = playlists;
        this.add = element.querySelector('[data-menu-add]');
        this.back = playlists.querySelector('[data-menu-back]');
        this.back.addEventListener('click', () => this.closeChild());
        this.paging = new Map();
        for (const panel of [element, playlists]) {
            const pages = new MenuPages(panel);
            this.paging.set(panel, pages);
            panel.addEventListener('toggle', () => {
                if (panel === this.root && !panel.matches(':popover-open')) this.close(false);
            });
            pages.controls.addEventListener('click', event => {
                const button = event.target.closest('[data-menu-step]');
                if (!button || button.disabled) return;
                pages.select(pages.index + Number(button.dataset.menuStep));
                this.place();
                if (button.disabled) this.focusFirst(panel);
            });
        }
        this.observer = new IntersectionObserver(entries => {
            if (entries.some(entry => entry.target === this.opener && !entry.isIntersecting)) this.close(false);
        });
        document.addEventListener('click', event => {
            if (!this.opener || this.playlists.contains(event.target) || this.opener.contains(event.target)) return;
            if (!element.contains(event.target)) this.close(false);
            else if (this.childOpen && !this.add.contains(event.target)) this.closeChild(false);
        }, true);
        document.addEventListener('focusin', event => {
            if (this.opener && !element.contains(event.target) && !playlists.contains(event.target) && event.target !== this.opener) this.close(false);
        });
        document.addEventListener('keydown', event => this.keydown(event), true);
        document.addEventListener('scroll', event => {
            if (!this.opener || this.playlists.contains(event.target)) return;
            if (event.target !== element || this.childOpen) this.place();
        }, true);
        const refit = () => {
            if (!this.opener) return;
            const panel = this.childOpen ? this.playlists : this.root;
            const active = document.activeElement;
            const hadFocus = panel.contains(active);
            this.place(true);
            if (this.opener && hadFocus && active !== document.activeElement) {
                if (this.items(panel).includes(active)) active.focus({ preventScroll: true });
                else this.focusFirst(panel);
            }
        };
        window.addEventListener('resize', refit);
        window.visualViewport?.addEventListener('resize', refit);
        window.visualViewport?.addEventListener('scroll', refit);
        document.fonts?.addEventListener('loadingdone', refit);
        document.addEventListener('close', event => {
            if (this.opener && event.target.contains(this.opener)) this.close(false);
        }, true);
    }

    async show(button, root = this.element, focusLast = false) {
        if (!await panelTriggerReady(button)) return;
        this.close(false);
        this.opener = button;
        this.root = root;
        (button.closest('dialog[open]') || document.body).append(this.element, this.playlists);
        if (root === this.element) root.setAttribute('aria-label', button.getAttribute('aria-label'));
        this.back.hidden = true;
        button.setAttribute('aria-expanded', 'true');
        root.showPopover();
        this.scrollLock = new AbortController();
        const options = { passive: false, capture: true, signal: this.scrollLock.signal };
        document.addEventListener('wheel', blockBackgroundScroll, options);
        document.addEventListener('touchmove', blockBackgroundScroll, options);
        this.paging.get(root).pages = [];
        this.place(true);
        if (!this.opener) return;
        this.observer.observe(button);
        if (focusLast) this.focusEdge(root, true);
        else this.focusFirst(root);
    }

    showPlaylists(button) {
        if (button !== this.add) { this.show(button, this.playlists); return; }
        if (this.childOpen) { this.closeChild(); return; }
        this.childOpen = true;
        this.add.setAttribute('aria-expanded', 'true');
        this.playlists.showPopover();
        this.paging.get(this.playlists).pages = [];
        this.place(true);
        this.focusFirst(this.playlists);
    }

    closeChild(restore = true) {
        if (!this.childOpen) return;
        this.childOpen = false;
        this.playlists.hidePopover();
        this.element.inert = false;
        delete this.element.dataset.submenu;
        this.add.setAttribute('aria-expanded', 'false');
        if (restore) {
            this.place();
            this.add.focus({ preventScroll: true });
        }
    }

    close(restore = true) {
        const button = this.opener;
        if (!button) return;
        this.closeChild(false);
        this.opener = null;
        this.scrollLock.abort();
        this.observer.disconnect();
        button.setAttribute('aria-expanded', 'false');
        this.root.hidePopover();
        this.root = null;
        if (restore && button.isConnected) button.focus({ preventScroll: true });
    }

    items(panel = this.root || this.element) {
        return [...panel.querySelectorAll('[role^="menuitem"]:not(:disabled)')].filter(item => item.getClientRects().length);
    }

    focusFirst(panel) {
        const items = this.items(panel);
        (items.find(item => item !== this.back) || items[0])?.focus({ preventScroll: true });
    }

    focusEdge(panel, last) {
        const pages = this.paging.get(panel);
        if (!pages.controls.hidden) {
            pages.select(last ? pages.pages.length - 1 : 0);
            this.place();
        }
        const items = this.items(panel).filter(item => !pages.controls.contains(item));
        (last ? items.at(-1) : items[0])?.focus({ preventScroll: true });
    }

    keydown(event) {
        if (!this.opener) return;
        const key = event.key;
        if (key === 'Tab') { this.close(); return; }
        if (key === 'ArrowRight' && event.target === this.add && !this.childOpen) {
            event.preventDefault();
            this.add.click();
            return;
        }
        if (key === 'Escape' || (key === 'ArrowLeft' && this.childOpen)) {
            event.preventDefault();
            event.stopImmediatePropagation();
            if (this.childOpen) this.closeChild();
            else this.close();
            return;
        }
        if (!['ArrowDown', 'ArrowUp', 'Home', 'End', 'PageDown', 'PageUp'].includes(key)) return;
        event.preventDefault();
        event.stopPropagation();
        const panel = this.playlists.contains(event.target) ? this.playlists : this.root;
        const pages = this.paging.get(panel);
        if (key === 'PageDown' || key === 'PageUp') {
            const page = pages.index + (key === 'PageDown' ? 1 : -1);
            if (!pages.controls.hidden && pages.pages[page]) {
                pages.select(page);
                this.place();
                this.focusFirst(panel);
            }
            return;
        }
        if (key === 'Home' || key === 'End') {
            this.focusEdge(panel, key === 'End');
            return;
        }
        const items = this.items(panel);
        if (!items.length) return;
        const index = items.indexOf(document.activeElement);
        const next = (index + (key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
        items[next]?.focus({ preventScroll: true });
    }

    place(refit = false) {
        if (!this.opener) return;
        if (!this.opener.isConnected) { this.close(false); return; }
        const menu = this.root;
        const button = this.opener.getBoundingClientRect();
        const { left, right, top, bottom } = menuBounds(this.opener);
        const availableHeight = bottom - top;
        if (availableHeight < 28 || right <= left) { this.close(); return; }
        const gap = 4;
        const within = (value, min, max) => Math.max(min, Math.min(value, max));
        const sizePanel = panel => {
            panel.style.maxWidth = (right - left) + 'px';
            panel.toggleAttribute('data-short', availableHeight < 250);
            panel.toggleAttribute('data-inline-pager', availableHeight < 116);
        };
        const anchored = panel => {
            const { width, height } = panel.getBoundingClientRect();
            const roomAbove = button.top - gap - top, roomBelow = bottom - button.bottom - gap;
            let side = roomAbove >= height || (roomBelow < height && roomAbove >= roomBelow) ? 'above' : 'below';
            let x = within(button.right - width, left, right - width);
            let y = within(side === 'above' ? button.top - gap - height : button.bottom + gap, top, bottom - height);
            if (y < button.bottom && y + height > button.top) {
                const fitsRight = button.right + gap + width <= right;
                if (fitsRight || button.left - gap - width >= left) {
                    side = fitsRight ? 'right' : 'left';
                    x = fitsRight ? button.right + gap : button.left - gap - width;
                    y = within((button.top + button.bottom - height) / 2, top, bottom - height);
                }
            }
            panel.dataset.side = side;
            panel.style.left = x + 'px';
            panel.style.top = y + 'px';
            return { x, y };
        };
        sizePanel(menu);
        if (refit) this.paging.get(menu).fit(availableHeight, this.childOpen ? this.add : document.activeElement);
        const origin = anchored(menu);
        if (!this.childOpen) return;
        const child = this.playlists;
        sizePanel(child);
        const compact = menu.offsetWidth + child.offsetWidth + gap > right - left;
        this.back.hidden = !compact;
        if (refit) this.paging.get(child).fit(availableHeight, document.activeElement);
        if (compact) {
            menu.dataset.submenu = 'compact';
            menu.inert = true;
            anchored(child);
            return;
        }
        menu.inert = false;
        const roomRight = right - origin.x - menu.offsetWidth, roomLeft = origin.x - left;
        const onRight = roomRight >= child.offsetWidth + gap || (roomLeft < child.offsetWidth + gap && roomRight >= roomLeft);
        menu.dataset.submenu = onRight ? 'right' : 'left';
        child.dataset.side = menu.dataset.submenu;
        const pairLeft = within(onRight ? origin.x : origin.x - child.offsetWidth - gap, left,
            right - menu.offsetWidth - child.offsetWidth - gap);
        menu.style.left = (onRight ? pairLeft : pairLeft + child.offsetWidth + gap) + 'px';
        child.style.left = (onRight ? pairLeft + menu.offsetWidth + gap : pairLeft) + 'px';
        const childHeight = child.getBoundingClientRect().height;
        const addTop = origin.y + menu.clientTop + this.add.offsetTop;
        child.style.top = within(addTop - child.clientTop - parseFloat(getComputedStyle(child).paddingTop), top, bottom - childHeight) + 'px';
    }
}
