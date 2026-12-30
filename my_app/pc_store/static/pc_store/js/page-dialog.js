export class PageDialog {
    constructor(dismiss) {
        this.dialog = document.getElementById('page-dialog');
        this.panel = this.dialog.querySelector('.page-dialog-panel');
        this.toolbar = this.dialog.querySelector('.page-dialog-toolbar');
        this.content = this.dialog.querySelector('.page-dialog-scroll');
        this.back = this.toolbar.querySelector('[data-page-back]');
        this.dialog.addEventListener('cancel', event => {
            event.preventDefault();
            dismiss();
        });
        this.dialog.addEventListener('click', event => {
            if (event.target === this.dialog || event.target.closest('[data-dismiss-page-dialog]')) {
                event.preventDefault();
                dismiss();
            }
        });
    }

    show(section, url, { direct = false, trigger = document.activeElement } = {}) {
        const wasOpen = this.dialog.open;
        const switched = wasOpen && this.url !== url && section.matches('[data-profile-card], [data-profile-panel]');
        if (!wasOpen) {
            this.trigger = trigger;
            this.direct = direct;
        }
        this.url = url;
        this.fallback = this.direct ? section.dataset.pageDialog : null;
        const heading = section.querySelector('h1');
        heading.id ||= 'form-heading';
        heading.tabIndex = -1;
        this.namespaceIds(section);
        this.dialog.setAttribute('aria-labelledby', heading.id);
        this.dialog.classList.toggle('page-dialog-compact', section.classList.contains('auth-page'));
        this.dialog.classList.toggle('page-dialog-profile-card', section.hasAttribute('data-profile-card'));
        this.dialog.classList.toggle('page-dialog-profile-panel', section.hasAttribute('data-profile-panel'));
        section.classList.toggle('profile-dialog-enter', switched);
        this.toolbar.querySelector('.profile-back:not([data-page-back])')?.remove();
        const back = section.querySelector('.profile-back');
        if (back) this.toolbar.prepend(back);
        this.back.hidden = Boolean(back);
        this.back.href = section.dataset.pageDialog;
        this.content.replaceChildren(section);
        this.content.scrollTop = 0;
        if (!wasOpen) this.dialog.showModal();
        const invalid = section.querySelector('[aria-invalid="true"]');
        (invalid || heading).focus({ preventScroll: !invalid });
    }

    namespaceIds(section) {
        const ids = new Map();
        for (const element of [section, ...section.querySelectorAll('[id]')]) {
            if (!element.id) continue;
            const id = 'page-dialog-' + element.id;
            ids.set(element.id, id);
            element.id = id;
        }
        for (const attribute of ['for', 'aria-labelledby', 'aria-describedby', 'aria-errormessage', 'data-preview-for']) {
            for (const element of [section, ...section.querySelectorAll('[' + attribute + ']')]) {
                const value = element.getAttribute(attribute);
                if (value) element.setAttribute(attribute, value.split(/\s+/).map(id => ids.get(id) || id).join(' '));
            }
        }
    }

    close() {
        if (this.dialog.open) this.closing ||= this.animateClose();
        return this.closing;
    }

    async animateClose() {
        const current = getComputedStyle(this.panel);
        this.panel.style.setProperty('--dialog-close-from', current.transform);
        this.panel.style.setProperty('--dialog-close-opacity', current.opacity);
        this.dialog.classList.add('is-closing');
        await Promise.allSettled(this.panel.getAnimations().map(animation => animation.finished));
        this.dialog.close();
        this.dialog.classList.remove('is-closing');
        this.panel.style.removeProperty('--dialog-close-from');
        this.panel.style.removeProperty('--dialog-close-opacity');
        this.toolbar.querySelector('.profile-back:not([data-page-back])')?.remove();
        this.content.replaceChildren();
        this.dialog.removeAttribute('aria-labelledby');
        const trigger = this.trigger;
        if (trigger?.isConnected && trigger.getClientRects().length) trigger.focus({ preventScroll: true });
        else document.getElementById('main-content').focus({ preventScroll: true });
        this.closing = null;
    }
}
