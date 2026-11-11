import { tr } from './i18n.js';
import { api, ApiError, confirmAction, toast } from './http.js';
import { formatTime, trackData } from './player.js';
import { PRESETS } from './equalizer.js';

function node(tag, className, text) {
    const result = document.createElement(tag);
    if (className) result.className = className;
    if (text !== undefined) result.textContent = text;
    return result;
}

export class Actions {
    constructor(player, navigation) {
        this.player = player;
        this.navigation = navigation;
        this.pending = new Set();
        this.objectURLs = new Set();
        this.filterTimer = null;
        this.externalResults = new Map();
        document.addEventListener('click', event => this.onClick(event));
        document.addEventListener('submit', event => this.onSubmit(event));
        document.addEventListener('change', event => this.onChange(event));
        document.addEventListener('input', event => this.onInput(event));
        document.addEventListener('keydown', event => this.onKeyDown(event));
        document.addEventListener('play', event => {
            if (event.target.matches('[data-audio-preview]')) this.player.pause();
        }, true);
    }

    mount() {
        this.player.setEqualizer(JSON.parse(document.getElementById('equalizer-settings').textContent));
        this.player.sync();
        const tab = location.hash.slice(1);
        if (document.querySelector('[data-tab="' + CSS.escape(tab) + '"]')) this.selectTab(tab, false);
        const filters = document.querySelector('details.filters');
        if (filters && matchMedia('(max-width: 700px)').matches && !location.search) filters.open = false;
        const lookup = document.querySelector('[data-external-search]');
        if (lookup) this.externalTimer = setTimeout(() => this.lookupExternal(lookup), 550);
    }

    unmount() {
        clearTimeout(this.filterTimer);
        clearTimeout(this.externalTimer);
        this.externalController?.abort();
        for (const url of this.objectURLs) URL.revokeObjectURL(url);
        this.objectURLs.clear();
    }

    async lookupExternal(lookup, retry = true) {
        if (!lookup.isConnected) return;
        const query = lookup.dataset.externalSearch.trim();
        const key = query.toLowerCase();
        const cached = this.externalResults.get(key);
        if (cached && cached.expires > Date.now()) {
            lookup.textContent = cached.message;
            return;
        }
        const controller = new AbortController();
        this.externalController = controller;
        lookup.textContent = lookup.dataset.loading;
        const url = location.href;
        try {
            const data = await api(lookup.dataset.url, { query }, { signal: controller.signal });
            const input = document.querySelector('#catalog-search input[name="search"]');
            if (!lookup.isConnected || controller.signal.aborted || location.href !== url || input?.value.trim() !== query) return;
            if (data.status === 'pending' && retry) {
                this.externalTimer = setTimeout(() => this.lookupExternal(lookup, false), 2500);
                return;
            }
            const message = data.message || '';
            this.externalResults.set(key, { message, expires: Date.now() + (data.status === 'ready' ? 600000 : 12000) });
            lookup.textContent = message;
            if (data.status === 'ready') await this.navigation.navigate(url, { replace: true, preserveScroll: true, preserveFocus: true });
        } catch {
            if (!controller.signal.aborted && lookup.isConnected) lookup.textContent = lookup.dataset.unavailable;
        }
    }

    requireLogin() {
        if (document.getElementById('app-shell').dataset.authenticated === 'true') return false;
        this.navigation.login();
        return true;
    }

    handleError(error) {
        if (error instanceof ApiError && error.status === 401) this.navigation.login();
        else toast(error instanceof ApiError ? error.message : tr('Не удалось выполнить действие. Попробуйте ещё раз.'), true);
    }

    async onClick(event) {
        const target = event.target;
        try {
            const tab = target.closest('[data-tab]');
            if (tab) { this.selectTab(tab.dataset.tab); return; }
            const close = target.closest('[data-close-dialog]');
            if (close) { close.closest('dialog').close(); return; }
            const startRadio = target.closest('[data-radio-mode]');
            if (startRadio) {
                this.player.equalizer.prepare();
                startRadio.disabled = true;
                const details = startRadio.closest('details');
                if (details) details.open = false;
                const row = startRadio.closest('[data-track-source]');
                try {
                    await this.player.radio.start({
                        mode: startRadio.dataset.radioMode,
                        genre: startRadio.dataset.radioGenre || '',
                        seed: startRadio.dataset.radioSeed || null,
                    }, row ? trackData(row) : null);
                } finally {
                    startRadio.disabled = false;
                }
                return;
            }
            const queueAdd = target.closest('[data-queue-add]');
            if (queueAdd) {
                const added = this.player.addManual(trackData(queueAdd.closest('[data-track-source]')));
                toast(added ? tr('Трек добавлен в очередь.') : tr('Трек уже выбран.'));
                return;
            }
            const dislike = target.closest('[data-radio-dislike]');
            if (dislike) { await this.dislike(dislike); return; }
            const play = target.closest('[data-play-track]');
            if (play) { this.player.playFromRow(play.closest('[data-track-source]')); return; }
            const like = target.closest('[data-like-id]');
            if (like && like.dataset.likeId) { await this.like(like); return; }
            const follow = target.closest('[data-follow-id]');
            if (follow) { await this.follow(follow); return; }
            const add = target.closest('[data-add-track]');
            if (add) { this.showPlaylists(add.dataset.addTrack); return; }
            const remove = target.closest('[data-remove-track]');
            if (remove) { await this.removeTrack(remove); return; }
            const reply = target.closest('[data-reply]');
            if (reply) {
                const form = reply.parentElement.querySelector('.reply-form');
                form.hidden = !form.hidden;
                if (!form.hidden) form.elements.text.focus();
                return;
            }
            const timestamp = target.closest('[data-seek-track]');
            if (timestamp) {
                const row = document.querySelector('[data-track-source][data-track-id="' + timestamp.dataset.seekTrack + '"]');
                if (row) this.player.seekTo(row, Number(timestamp.dataset.seconds));
                return;
            }
            const row = target.closest('.track-row');
            if (row && !target.closest('a, button, input, form, select')) this.player.playFromRow(row);
            const menu = document.querySelector('.mobile-more[open]');
            if (menu && !menu.contains(target)) menu.open = false;
        } catch (error) {
            this.handleError(error);
        }
    }

    async like(button) {
        if (this.requireLogin()) return;
        const id = button.dataset.likeId;
        const key = 'like:' + id;
        if (this.pending.has(key)) return;
        this.pending.add(key);
        const controls = [...document.querySelectorAll('[data-like-id="' + id + '"]')];
        controls.forEach(control => { control.disabled = true; });
        try {
            const result = await api(button.dataset.likeUrl || '/like/toggle/' + id + '/', { liked: button.dataset.liked !== 'true' });
            for (const control of controls) {
                control.dataset.liked = String(result.liked);
                control.classList.toggle('is-liked', result.liked);
                control.setAttribute('aria-pressed', String(result.liked));
                control.setAttribute('aria-label', result.liked ? tr('Убрать из любимого') : tr('Добавить в любимое'));
            }
            document.querySelectorAll('[data-like-count="' + id + '"]').forEach(count => { count.textContent = result.like_count; });
            document.querySelectorAll('[data-track-source][data-track-id="' + id + '"]').forEach(row => { row.dataset.liked = String(result.liked); });
            if (result.liked) {
                if (this.player.current?.id === id) this.player.current.disliked = false;
                document.querySelectorAll('[data-track-source][data-track-id="' + id + '"]')
                    .forEach(row => { row.dataset.disliked = 'false'; });
                this.updateDislikeButtons(id, false);
            }
            this.player.setLiked(id, result.liked);
            this.player.radio.refresh();
            if (document.getElementById('app-shell').dataset.page === 'profile') {
                await this.navigation.navigate(location.href, { replace: true, preserveScroll: true });
            }
        } finally {
            this.pending.delete(key);
            controls.forEach(control => { control.disabled = false; });
        }
    }

    async dislike(button) {
        if (this.requireLogin()) return;
        const id = button.dataset.dislikeId || this.player.current?.id;
        if (!id || button.disabled) return;
        button.disabled = true;
        try {
            const { disliked, like_count: count } = await api('/radio/track/' + id + '/dislike/', {
                disliked: button.getAttribute('aria-pressed') !== 'true',
            });
            if (this.player.current?.id === id) this.player.current.disliked = disliked;
            this.updateDislikeButtons(id, disliked);
            if (disliked) {
                this.player.setLiked(id, false);
                document.querySelectorAll('[data-like-id="' + id + '"]').forEach(control => {
                    control.dataset.liked = 'false';
                    control.classList.remove('is-liked');
                    control.setAttribute('aria-pressed', 'false');
                    control.setAttribute('aria-label', tr('Добавить в любимое'));
                });
                document.querySelectorAll('[data-like-count="' + id + '"]')
                    .forEach(label => { label.textContent = count; });
            }
            document.querySelectorAll('[data-track-source][data-track-id="' + id + '"]').forEach(row => {
                row.dataset.disliked = String(disliked);
                if (disliked) row.dataset.liked = 'false';
            });
            this.player.sync();
            this.player.radio.refresh();
            toast(disliked ? tr('Этот трек больше не появится в радио.') : tr('Реакция отменена.'));
        } finally {
            button.disabled = false;
        }
    }

    async follow(button) {
        if (this.requireLogin()) return;
        button.disabled = true;
        try {
            const result = await api(button.dataset.followUrl, { following: button.dataset.following !== 'true' });
            button.dataset.following = String(result.following);
            button.textContent = result.following ? tr('Вы подписаны') : tr('Подписаться');
            button.classList.toggle('btn-secondary', result.following);
            button.setAttribute('aria-pressed', String(result.following));
            document.querySelectorAll('[data-followers-count="' + button.dataset.followId + '"]').forEach(count => { count.textContent = result.followers_count; });
        } finally {
            button.disabled = false;
        }
    }

    showPlaylists(trackId) {
        if (this.requireLogin()) return;
        const dialog = document.getElementById('playlist-dialog');
        const list = document.getElementById('playlist-options-list');
        list.replaceChildren();
        const playlists = JSON.parse(document.getElementById('playlist-options').textContent);
        for (const playlist of playlists) {
            const button = node('button', 'playlist-option', playlist.title);
            button.type = 'button';
            button.addEventListener('click', async () => {
                button.disabled = true;
                try {
                    const result = await api('/album/add-track/', { track_id: trackId, album_id: playlist.id });
                    dialog.close();
                    toast(result.status === 'exists' ? tr('Трек уже в этом плейлисте.') : tr('Трек добавлен в плейлист.'));
                } catch (error) {
                    this.handleError(error);
                } finally {
                    button.disabled = false;
                }
            });
            list.append(button);
        }
        if (!playlists.length) list.append(node('p', 'muted', tr('Создай плейлист, чтобы добавить в него трек.')));
        dialog.showModal();
    }

    async removeTrack(button) {
        if (!await confirmAction(tr('Убрать трек из этого плейлиста или релиза?'))) return;
        button.disabled = true;
        try {
            await api('/album/remove-track/', { track_id: button.dataset.removeTrack, album_id: button.dataset.albumId });
            await this.navigation.navigate(location.href, { replace: true, preserveScroll: true });
        } finally {
            button.disabled = false;
        }
    }

    selectTab(name, updateURL = true) {
        const tabs = [...document.querySelectorAll('[data-tab]')];
        for (const tab of tabs) {
            const selected = tab.dataset.tab === name;
            tab.setAttribute('aria-selected', String(selected));
            tab.tabIndex = selected ? 0 : -1;
        }
        document.querySelectorAll('[data-tab-panel]').forEach(panel => { panel.hidden = panel.dataset.tabPanel !== name; });
        if (updateURL) history.replaceState({ ...history.state }, '', location.pathname + location.search + '#' + name);
    }

    onKeyDown(event) {
        const menu = event.target.closest('.mobile-more[open]');
        if (menu && event.key === 'Escape') {
            menu.open = false;
            menu.querySelector('summary').focus();
            return;
        }
        const tab = event.target.closest('[data-tab]');
        if (!tab || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
        event.preventDefault();
        const tabs = [...tab.parentElement.querySelectorAll('[data-tab]')];
        let index = tabs.indexOf(tab);
        if (event.key === 'Home') index = 0;
        else if (event.key === 'End') index = tabs.length - 1;
        else index = (index + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length;
        this.selectTab(tabs[index].dataset.tab);
        tabs[index].focus();
    }

    updateDislikeButtons(id, disliked) {
        document.querySelectorAll('[data-dislike-id="' + id + '"]').forEach(button => {
            button.setAttribute('aria-pressed', String(disliked));
            button.classList.toggle('is-disliked', disliked);
        });
    }

    async onSubmit(event) {
        const equalizer = event.target.closest('[data-equalizer-form]');
        if (equalizer) {
            event.preventDefault();
            const submit = equalizer.querySelector('button[type="submit"]');
            if (submit.disabled) return;
            submit.disabled = true;
            const data = new FormData(equalizer);
            const settings = { enabled: data.has('enabled'), bands: data.getAll('band').map(Number), level: Number(data.get('level')) };
            try {
                const saved = await api(equalizer.dataset.saveUrl, settings);
                this.player.setEqualizer(saved);
                document.getElementById('equalizer-settings').textContent = JSON.stringify(saved);
                equalizer.querySelector('[data-eq-status]').textContent = tr('Эквалайзер сохранён.');
            } catch (error) {
                this.handleError(error);
            } finally {
                submit.disabled = false;
            }
            return;
        }
        const preferences = event.target.closest('[data-radio-preferences]');
        if (preferences) {
            event.preventDefault();
            const button = preferences.querySelector('button[type="submit"]');
            if (button.disabled) return;
            button.disabled = true;
            try {
                await api('/radio/preferences/', { genres: new FormData(preferences).getAll('genre') });
                this.player.radio.refresh();
                toast(tr('Музыкальные предпочтения сохранены.'));
            } catch (error) {
                this.handleError(error);
            } finally {
                button.disabled = false;
            }
            return;
        }
        const form = event.target.closest('[data-comment-form]');
        if (!form) return;
        event.preventDefault();
        if (this.requireLogin() || form.dataset.submitting === 'true') return;
        form.dataset.submitting = 'true';
        const button = form.querySelector('button[type="submit"], button:not([type])');
        button.disabled = true;
        try {
            const comment = await api(form.dataset.url, {
                text: form.elements.text.value,
                timestamp_seconds: this.player.timeFor(form.dataset.trackId),
                ...(form.dataset.parentId ? { parent_id: Number(form.dataset.parentId) } : {}),
            });
            if (!form.isConnected) return;
            const parent = form.dataset.parentId && document.querySelector('[data-comment-id="' + form.dataset.parentId + '"]');
            const depth = parent ? Number(parent.dataset.depth) + 1 : 0;
            const item = this.commentNode(comment, form.dataset.trackId, depth);
            const root = document.querySelector('[data-comment-root]');
            if (parent) parent.querySelector('.comment-replies').append(item);
            else if (root) {
                item.dataset.listItem = comment.id;
                item.dataset.listLocal = '';
                root.append(item);
            }
            root?.querySelector('.empty-comments')?.remove();
            form.reset();
            if (parent) form.hidden = true;
        } catch (error) {
            this.handleError(error);
        } finally {
            delete form.dataset.submitting;
            button.disabled = false;
        }
    }

    commentNode(comment, trackId, depth) {
        const article = node('article', 'comment-node');
        article.dataset.commentId = comment.id;
        article.dataset.depth = depth;
        const avatar = node('div', 'avatar');
        if (comment.avatar) {
            const image = document.createElement('img');
            image.src = comment.avatar;
            image.alt = '';
            avatar.append(image);
        } else avatar.textContent = comment.author.slice(0, 1).toUpperCase();
        const body = node('div', 'comment-body');
        const meta = node('div', 'comment-meta');
        const timestamp = node('button', 'timestamp', formatTime(comment.timestamp_seconds));
        timestamp.type = 'button';
        timestamp.dataset.seekTrack = trackId;
        timestamp.dataset.seconds = comment.timestamp_seconds;
        meta.append(node('strong', '', comment.author), timestamp);
        body.append(meta, node('p', '', comment.text));
        if (depth < 3) {
            const reply = node('button', 'reply-button', tr('Ответить'));
            reply.type = 'button';
            reply.dataset.reply = comment.id;
            const form = node('form', 'reply-form');
            form.hidden = true;
            form.dataset.commentForm = '';
            form.dataset.trackId = trackId;
            form.dataset.parentId = comment.id;
            form.dataset.url = '/track/' + trackId + '/comments/';
            const input = document.createElement('input');
            input.name = 'text';
            input.maxLength = 1000;
            input.required = true;
            input.placeholder = tr('Твой ответ');
            input.setAttribute('aria-label', tr('Ответ на комментарий'));
            const submit = node('button', 'btn btn-secondary', tr('Ответить'));
            submit.type = 'submit';
            form.append(input, submit);
            body.append(reply, form);
        }
        body.append(node('div', 'comment-replies'));
        article.append(avatar, body);
        return article;
    }

    onChange(event) {
        const input = event.target;
        if (input.matches('[data-equalizer-form] select[name="preset"]')) {
            const gains = PRESETS[input.value];
            if (gains) input.form.querySelectorAll('input[name="band"]').forEach((band, index) => {
                band.value = gains[index];
                band.setAttribute('aria-valuetext', band.value + ' dB');
            });
        }
        if (input.matches('[data-accent-picker]') && input.type === 'color') input.form.requestSubmit();
        if (input.matches('input[type="file"]')) this.previewFile(input);
        const form = input.closest('[data-filter-form]');
        if (form && !input.matches('input[type="search"]')) this.submitFilters(form, 0);
    }

    onInput(event) {
        if (event.target.matches('[data-equalizer-form] input[type="range"]')) {
            event.target.setAttribute('aria-valuetext', event.target.value + ' dB');
            if (event.target.name === 'band') event.target.form.elements.preset.value = 'custom';
        }
        const form = event.target.closest('[data-filter-form]');
        if (form && event.target.matches('input[type="search"]')) this.submitFilters(form, 400);
    }

    submitFilters(form, delay) {
        clearTimeout(this.filterTimer);
        this.filterTimer = setTimeout(() => {
            if (!form.isConnected) return;
            form.dataset.autoSubmit = 'true';
            form.requestSubmit();
        }, delay);
    }

    previewFile(input) {
        const file = input.files[0];
        if (!file) return;
        if (input.dataset.previewURL) {
            URL.revokeObjectURL(input.dataset.previewURL);
            this.objectURLs.delete(input.dataset.previewURL);
        }
        const url = URL.createObjectURL(file);
        this.objectURLs.add(url);
        input.dataset.previewURL = url;
        const preview = document.querySelector('[data-preview-for="' + CSS.escape(input.id) + '"]');
        if (preview && file.type.startsWith('image/')) {
            const image = document.createElement('img');
            image.src = url;
            image.alt = tr('Предпросмотр изображения');
            preview.replaceChildren(image);
        }
        if (input.name === 'audio_file') {
            const audio = input.form?.querySelector('[data-audio-preview]');
            if (!audio) return;
            audio.hidden = false;
            audio.src = url;
            audio.addEventListener('loadedmetadata', () => {
                const label = input.form?.querySelector('[data-audio-duration]');
                if (label) label.textContent = tr('Длительность: ') + formatTime(audio.duration);
            }, { once: true });
        }
    }
}
