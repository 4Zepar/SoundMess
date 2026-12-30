import { tr } from './i18n.js';
import { toast } from './notifications.js?v=20261121';

function paintRange(input) {
    const width = Number(input.max) - Number(input.min);
    const fraction = width > 0 ? (Number(input.value) - Number(input.min)) / width : 0;
    input.style.setProperty('--range-fill', (100 * fraction) + '%');
}

function mountFile(input) {
    const control = document.createElement('span');
    control.className = 'file-control';
    const action = document.createElement('span');
    action.className = 'file-action';
    action.textContent = tr('Выбрать файл');
    const name = document.createElement('span');
    name.className = 'file-name';
    action.setAttribute('aria-hidden', 'true');
    name.setAttribute('aria-hidden', 'true');
    input.before(control);
    control.append(action, name, input);
    const sync = () => { name.textContent = Array.from(input.files, file => file.name).join(', ') || tr('Файл не выбран'); };
    input.addEventListener('change', sync);
    input.form?.addEventListener('reset', () => requestAnimationFrame(() => {
        input.dispatchEvent(new Event('change', { bubbles: true }));
    }));
    sync();
}

function mountAccent(form) {
    const hex = form.querySelector('[data-accent-picker]');
    const sample = form.querySelector('.accent-sample');
    const channels = form.querySelector('.accent-channels');
    const sliders = [...channels.querySelectorAll('input')];
    function readHex() {
        if (!/^#[\da-f]{6}$/i.test(hex.value)) return;
        const values = hex.value.slice(1).match(/../g);
        sliders.forEach((slider, index) => {
            slider.value = parseInt(values[index], 16);
            paintRange(slider);
        });
        sample.style.setProperty('--sample', hex.value);
    }
    channels.addEventListener('input', event => {
        hex.value = '#' + sliders.map(slider => Number(slider.value).toString(16).padStart(2, '0')).join('');
        sample.style.setProperty('--sample', hex.value);
        paintRange(event.target);
    });
    hex.addEventListener('input', readHex);
    readHex();
    channels.hidden = false;
}

function mountPreview(panel, formatTime) {
    const audio = panel.querySelector('audio');
    const play = panel.querySelector('[data-preview-play]');
    const mute = panel.querySelector('[data-preview-mute]');
    const volume = panel.querySelector('[data-preview-volume]');
    const seek = panel.querySelector('[data-preview-seek]');
    const time = panel.querySelector('[data-preview-time]');
    const speed = panel.querySelector('[data-preview-speed]');
    const durationLabel = panel.closest('form')?.querySelector('[data-audio-duration]');
    const originalDuration = durationLabel?.textContent || '';
    const previewError = () => tr(audio.src.startsWith('blob:') ? 'Браузер не открыл предпросмотр файла.' : 'Аудио недоступно.');
    function syncTime() {
        const duration = Number.isFinite(audio.duration) ? audio.duration : 0;
        seek.max = duration;
        seek.value = audio.currentTime;
        seek.disabled = !duration;
        seek.setAttribute('aria-valuetext', formatTime(audio.currentTime) + tr(' из ') + formatTime(duration));
        time.textContent = audio.error ? previewError() : formatTime(audio.currentTime) + ' / ' + formatTime(duration);
        paintRange(seek);
    }
    function syncDuration() {
        if (!durationLabel) return;
        if (!audio.src.startsWith('blob:')) durationLabel.textContent = originalDuration;
        else durationLabel.textContent = Number.isFinite(audio.duration) ? tr('Длительность: ') + formatTime(audio.duration) : '';
    }
    function syncPlay() {
        play.setAttribute('aria-label', tr(audio.paused ? 'Воспроизвести' : 'Пауза'));
        play.querySelector('use').setAttribute('href', audio.paused ? '#icon-play' : '#icon-pause');
    }
    function syncVolume() {
        const silent = audio.muted || audio.volume === 0;
        mute.setAttribute('aria-label', tr(silent ? 'Включить звук' : 'Выключить звук'));
        mute.querySelector('use').setAttribute('href', silent ? '#icon-muted' : '#icon-volume');
        volume.value = audio.muted ? 0 : audio.volume;
        paintRange(volume);
    }
    play.addEventListener('click', () => {
        if (!audio.paused) { audio.pause(); return; }
        audio.play().catch(error => {
            if (error.name !== 'AbortError') time.textContent = previewError();
        });
    });
    mute.addEventListener('click', () => { audio.muted = !audio.muted; });
    volume.addEventListener('input', () => { audio.muted = false; audio.volume = Number(volume.value); });
    seek.addEventListener('input', () => { audio.currentTime = Number(seek.value); syncTime(); });
    speed.addEventListener('change', () => { audio.playbackRate = Number(speed.value); });
    for (const type of ['loadedmetadata', 'timeupdate', 'emptied', 'error']) audio.addEventListener(type, syncTime);
    for (const type of ['loadedmetadata', 'loadstart', 'emptied']) audio.addEventListener(type, syncDuration);
    for (const type of ['play', 'pause', 'ended']) audio.addEventListener(type, syncPlay);
    audio.addEventListener('volumechange', syncVolume);
    syncTime();
    syncVolume();
    audio.controls = false;
    panel.dataset.ready = '';
}

function mountLibraryView(form) {
    form.dataset.ready = 'true';
    const panel = document.getElementById(form.getAttribute('aria-controls'));
    const buttons = form.querySelectorAll('button[name="view"]');
    let saved = panel.dataset.libraryView;
    let saving = false;

    function show(view) {
        panel.dataset.libraryView = view;
        for (const button of buttons) button.setAttribute('aria-pressed', String(button.value === view));
    }

    form.addEventListener('submit', async event => {
        event.preventDefault();
        event.stopPropagation();
        if (!event.submitter) return;
        show(event.submitter.value);
        if (saving) return;
        saving = true;
        try {
            while (saved !== panel.dataset.libraryView) {
                const requested = panel.dataset.libraryView;
                const data = new FormData(form);
                data.set('view', requested);
                const response = await fetch(form.action, {
                    method: 'POST', body: data, headers: { Accept: 'application/json' }, keepalive: true,
                });
                if (!response.ok || (await response.json()).view !== requested) throw new Error();
                saved = requested;
            }
        } catch {
            show(saved);
            toast(form.dataset.saveError, true);
        } finally {
            saving = false;
        }
    });
}

export function mountControls(root, formatTime) {
    root.querySelectorAll('.library-view-controls:not([data-ready])').forEach(mountLibraryView);
    root.querySelectorAll('input[type="file"]').forEach(input => {
        if (!input.closest('.file-control')) mountFile(input);
    });
    root.querySelectorAll('.accent-custom:has(.accent-channels[hidden])').forEach(mountAccent);
    root.querySelectorAll('.preview-player:not([data-ready])').forEach(panel => mountPreview(panel, formatTime));
}
