let queue = [];
let removeCurrent;
const region = document.getElementById('toast-region');
const template = document.getElementById('toast-template');
const marks = { error: '!', warning: '!' };

function showRegion() {
    const dialog = document.activeElement?.closest('dialog:modal')
        || [...document.querySelectorAll('dialog:modal')].at(-1);
    const host = dialog || document.body;
    if (region.parentElement !== host) host.append(region);
    if (region.showPopover && !region.matches(':popover-open')) region.showPopover();
}

new MutationObserver(records => {
    if (region.firstElementChild && records.some(record => record.target instanceof HTMLDialogElement)) {
        showRegion();
    }
}).observe(document.body, { subtree: true, attributes: true, attributeFilter: ['open'] });

function notificationLink(path, title) {
    if (!path) return null;
    let url;
    try {
        url = new URL(path, location.origin);
    } catch {
        return null;
    }
    if (url.origin !== location.origin || url.protocol !== location.protocol) return null;
    const link = document.createElement('a');
    link.href = url.href;
    link.textContent = title;
    return link;
}

function showNext() {
    if (!queue.length) {
        if (region.hidePopover && region.matches(':popover-open')) region.hidePopover();
        return;
    }
    const { message, level, media, destination } = queue.shift();
    const node = template.content.firstElementChild.cloneNode(true);
    node.dataset.level = level;
    const detail = node.querySelector('.toast-detail');
    if (destination && message.includes('%s')) {
        const [before, after] = message.split('%s');
        detail.append(before, notificationLink(destination.url, destination.title) ?? destination.title, after);
    } else {
        detail.textContent = message;
    }
    const mark = node.querySelector('.toast-mark');
    const icon = mark.querySelector('.icon');
    if (media?.title) {
        const title = node.querySelector('.toast-title');
        const titleLink = notificationLink(media.detail, media.title);
        title.append(titleLink ?? media.title);
        if (media.kind === 'album') {
            mark.classList.add('art-placeholder--pixels');
            mark.dataset.pixelPattern = media.id % 3 === 0 ? '3' : media.id % 2 === 0 ? '2' : '1';
        }
        if (media.kind === 'album' && media.artist) {
            const artist = document.createElement('span');
            artist.className = 'toast-artist';
            artist.textContent = media.artist;
            title.after(artist);
        }
        if (titleLink) {
            const coverLink = document.createElement('a');
            coverLink.href = titleLink.href;
            coverLink.className = 'toast-cover-link';
            coverLink.tabIndex = -1;
            coverLink.setAttribute('aria-label', media.title);
            mark.replaceWith(coverLink);
            coverLink.append(mark);
        }
        title.hidden = false;
        mark.hidden = false;
        icon.querySelector('use').setAttribute('href', media.kind === 'album' ? '#icon-disc' : '#icon-music');
        if (media.cover) {
            const cover = mark.querySelector('img');
            cover.addEventListener('error', () => {
                cover.hidden = true;
                icon.removeAttribute('hidden');
            }, { once: true });
            icon.setAttribute('hidden', '');
            cover.hidden = false;
            cover.src = media.cover;
        }
    } else if (marks[level]) {
        mark.hidden = false;
        icon.setAttribute('hidden', '');
        const symbol = mark.querySelector('.toast-symbol');
        symbol.textContent = marks[level];
        symbol.hidden = false;
    }
    const previousFocus = document.activeElement;
    let timer;

    function schedule() {
        clearTimeout(timer);
        if (removeCurrent === remove && !node.classList.contains('is-leaving') &&
            !node.matches(':hover, :focus-within')) {
            timer = setTimeout(dismiss, level === 'error' ? 5500 : 3000);
        }
    }

    function remove(restorePreviousFocus = true) {
        clearTimeout(timer);
        const restoreFocus = restorePreviousFocus && node.contains(document.activeElement);
        node.remove();
        removeCurrent = null;
        if (restoreFocus && previousFocus?.isConnected) previousFocus.focus({ preventScroll: true });
    }

    async function dismiss(restorePreviousFocus = true) {
        if (removeCurrent !== remove || node.classList.contains('is-leaving')) return;
        clearTimeout(timer);
        node.classList.add('is-leaving');
        await Promise.allSettled(node.getAnimations().map(animation => animation.finished));
        if (removeCurrent !== remove) return;
        remove(restorePreviousFocus);
        showNext();
    }

    node.querySelector('button').addEventListener('click', () => dismiss());
    node.addEventListener('click', event => {
        if (event.target.closest('a[href]') && event.button === 0 &&
            !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
            dismiss(false);
        }
    });
    node.addEventListener('pointerenter', () => clearTimeout(timer));
    node.addEventListener('pointerleave', schedule);
    node.addEventListener('focusin', () => clearTimeout(timer));
    node.addEventListener('focusout', () => queueMicrotask(schedule));
    removeCurrent = remove;
    showRegion();
    region.append(node);
    schedule();
}

function showNotifications(notifications) {
    const messages = notifications.filter(({ message }) => message);
    if (!messages.length) return;
    queue = messages;
    removeCurrent?.();
    showNext();
}

export function toast(message, error = false) {
    showNotifications([{ message, level: error ? 'error' : 'success' }]);
}

export function mediaToast(media, message, destination) {
    showNotifications([{ message, level: 'success', media, destination }]);
}

export function showPageNotifications(page, forms = page) {
    const notifications = [];
    const pending = page.querySelector('#server-notifications');
    if (pending) {
        for (const message of pending.content.children) {
            const metadata = message.dataset.meta;
            const media = metadata?.startsWith('media:') ? JSON.parse(metadata.slice(6)) : null;
            notifications.push({ message: message.textContent.trim(), level: message.dataset.level, media });
        }
        pending.remove();
    }
    for (const error of forms.querySelectorAll('form .errorlist.nonfield > li')) {
        notifications.push({ message: error.textContent.trim(), level: 'error' });
    }
    showNotifications(notifications);
}
