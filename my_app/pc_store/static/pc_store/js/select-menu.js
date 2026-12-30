// Engines with a styleable select use the browser's own keyboard and picker behavior.
export function installSelectMenu() {
    if (CSS.supports('appearance', 'base-select') && CSS.supports('selector(::picker(select))')) return;
    const menu = document.createElement('div');
    menu.className = 'select-popup';
    menu.id = 'soundmess-select-options';
    menu.setAttribute('popover', 'auto');
    menu.setAttribute('role', 'listbox');
    menu.tabIndex = -1;
    let select;
    let focused;
    let prefix = '';
    let lastKey = 0;
    let pressedOpener;
    const isOpen = () => menu.matches(':popover-open');
    const eligible = node => node instanceof HTMLSelectElement && !node.matches(':disabled') && !node.multiple && node.size <= 1;

    function place() {
        if (!isOpen()) return;
        const rect = select.getBoundingClientRect();
        const roomBelow = innerHeight - rect.bottom - 8;
        const above = roomBelow < Math.min(menu.scrollHeight, 220) && rect.top > roomBelow;
        menu.style.maxHeight = Math.min(304, Math.max(40, (above ? rect.top : roomBelow) - 4)) + 'px';
        menu.style.minWidth = Math.min(Math.max(rect.width, 144), innerWidth - 16) + 'px';
        menu.style.maxWidth = innerWidth - 16 + 'px';
        menu.style.left = Math.max(8, Math.min(rect.left, innerWidth - menu.offsetWidth - 8)) + 'px';
        menu.style.top = (above ? rect.top - menu.offsetHeight - 4 : rect.bottom + 4) + 'px';
    }

    function highlight(item) {
        focused?.classList.remove('is-focused');
        focused = item;
        if (!item) { menu.removeAttribute('aria-activedescendant'); return; }
        item.classList.add('is-focused');
        menu.setAttribute('aria-activedescendant', item.id);
        if (item.offsetTop < menu.scrollTop) menu.scrollTop = item.offsetTop;
        else if (item.offsetTop + item.offsetHeight > menu.scrollTop + menu.clientHeight)
            menu.scrollTop = item.offsetTop + item.offsetHeight - menu.clientHeight;
    }

    function open(field) {
        if (isOpen()) menu.hidePopover();
        select = field;
        prefix = '';
        (field.closest('dialog') || document.body).append(menu);
        const label = field.labels[0]?.cloneNode(true);
        label?.querySelectorAll('select, .errorlist').forEach(element => element.remove());
        menu.setAttribute('aria-label', field.getAttribute('aria-label') || label?.textContent.trim() || field.name);
        if (field.hasAttribute('aria-labelledby')) menu.setAttribute('aria-labelledby', field.getAttribute('aria-labelledby'));
        else menu.removeAttribute('aria-labelledby');
        menu.replaceChildren(...Array.from(field.options, (option, index) => {
            const item = document.createElement('div');
            item.id = menu.id + '-' + index;
            item.dataset.index = index;
            item.textContent = option.label;
            item.setAttribute('role', 'option');
            item.setAttribute('aria-selected', String(option.selected));
            item.setAttribute('aria-disabled', String(option.matches(':disabled')));
            item.hidden = option.hidden;
            return item;
        }));
        field.setAttribute('aria-controls', menu.id);
        field.setAttribute('aria-expanded', 'true');
        menu.showPopover();
        place();
        menu.focus({ preventScroll: true });
        highlight(menu.querySelector('[aria-selected="true"]:not([hidden])') || menu.querySelector('[aria-disabled="false"]:not([hidden])'));
    }

    function finish(commit) {
        const field = select;
        const index = Number(focused?.dataset.index);
        const changed = commit && focused?.getAttribute('aria-disabled') === 'false' && field.selectedIndex !== index;
        if (changed) field.selectedIndex = index;
        menu.hidePopover();
        field.focus({ preventScroll: true });
        if (changed) {
            field.dispatchEvent(new Event('input', { bubbles: true }));
            field.dispatchEvent(new Event('change', { bubbles: true }));
        }
    }

    menu.addEventListener('beforetoggle', event => {
        if (event.newState !== 'closed') return;
        select?.setAttribute('aria-expanded', 'false');
        select?.removeAttribute('aria-controls');
        select = null;
        focused = null;
    });
    document.addEventListener('pointerdown', event => {
        pressedOpener = isOpen() && event.target === select ? select : null;
    }, true);
    document.addEventListener('mousedown', event => {
        if (event.button === 0 && eligible(event.target)) event.preventDefault();
    });
    document.addEventListener('click', event => {
        if (eligible(event.target)) {
            event.preventDefault();
            if (event.target !== pressedOpener) open(event.target);
            pressedOpener = null;
        }
    });
    document.addEventListener('keydown', event => {
        if (!eligible(event.target) || !['ArrowDown', 'ArrowUp', 'Enter', ' ', 'F4'].includes(event.key)) return;
        event.preventDefault();
        open(event.target);
    });
    menu.addEventListener('click', event => {
        const item = event.target.closest('[role="option"][aria-disabled="false"]');
        if (item) { highlight(item); finish(true); }
    });
    menu.addEventListener('keydown', event => {
        const key = event.key;
        if (key === 'Tab') { finish(false); return; }
        event.stopPropagation();
        if (['Enter', ' ', 'Escape', 'F4'].includes(key)) {
            event.preventDefault();
            finish(key === 'Enter' || key === ' ');
            return;
        }
        const items = [...menu.querySelectorAll('[aria-disabled="false"]:not([hidden])')];
        if (!items.length) return;
        const index = items.indexOf(focused);
        let next;
        if (key === 'Home') next = items[0];
        else if (key === 'End') next = items.at(-1);
        else if (key === 'ArrowDown') next = items[Math.min(items.length - 1, index + 1)];
        else if (key === 'ArrowUp') next = items[Math.max(0, index - 1)];
        else if (key.length === 1 && !event.ctrlKey && !event.altKey && !event.metaKey) {
            const now = performance.now();
            prefix = (now - lastKey < 600 ? prefix : '') + key.toLocaleLowerCase();
            lastKey = now;
            next = items.find(item => item.textContent.toLocaleLowerCase().startsWith(prefix));
        } else return;
        event.preventDefault();
        if (next) highlight(next);
    });
    window.addEventListener('resize', place);
    document.addEventListener('scroll', event => {
        if (event.target !== menu && isOpen()) place();
    }, true);
    document.addEventListener('close', event => {
        if (isOpen() && event.target.contains(menu)) menu.hidePopover();
    }, true);
}
