const SAMPLE_COUNT = 256;
const MAX_BYTES = 16 * 1024 * 1024;
const MAX_DURATION = 600;
const MAX_CACHED_TRACKS = 24;
const savedPeaks = new Map();

async function readAudio(response) {
    if (!response.ok || Number(response.headers.get('Content-Length')) > MAX_BYTES || !response.body) {
        throw new Error('Audio unavailable for waveform');
    }
    const reader = response.body.getReader();
    const chunks = [];
    let size = 0;
    try {
        while (true) {
            const { done, value } = await reader.read();
            if (done) break;
            size += value.length;
            if (size > MAX_BYTES) throw new Error('Audio exceeds waveform limit');
            chunks.push(value);
        }
    } finally {
        await reader.cancel();
        reader.releaseLock();
    }
    const bytes = new Uint8Array(size);
    let offset = 0;
    for (const chunk of chunks) {
        bytes.set(chunk, offset);
        offset += chunk.length;
    }
    return bytes.buffer;
}

export async function loadWaveform(url, duration, signal) {
    if (savedPeaks.has(url)) return savedPeaks.get(url);
    if (!url || duration > MAX_DURATION || !window.OfflineAudioContext) return null;
    const response = await fetch(url, { signal });
    const bytes = await readAudio(response);
    if (signal.aborted) return null;

    const context = new OfflineAudioContext(1, 1, 8000);
    const audio = await context.decodeAudioData(bytes);
    const channels = Array.from({ length: audio.numberOfChannels }, (_, index) => audio.getChannelData(index));
    const peaks = Array.from({ length: SAMPLE_COUNT }, (_, index) => {
        const start = Math.floor(index * audio.length / SAMPLE_COUNT);
        const end = Math.floor((index + 1) * audio.length / SAMPLE_COUNT);
        let peak = 0;
        for (const channel of channels) {
            for (let frame = start; frame < end; frame++) peak = Math.max(peak, Math.abs(channel[frame]));
        }
        return peak;
    });
    const max = Math.max(...peaks, .01);
    const normalized = peaks.map(peak => peak / max);
    if (savedPeaks.size >= MAX_CACHED_TRACKS) savedPeaks.delete(savedPeaks.keys().next().value);
    savedPeaks.set(url, normalized);
    return normalized;
}

export function drawWaveform(canvas, peaks, progress) {
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    if (!width || !height) return;
    const scale = Math.min(devicePixelRatio || 1, 2);
    const pixelWidth = Math.round(width * scale);
    const pixelHeight = Math.round(height * scale);
    if (canvas.width !== pixelWidth || canvas.height !== pixelHeight) {
        canvas.width = pixelWidth;
        canvas.height = pixelHeight;
    }
    const ctx = canvas.getContext('2d');
    ctx.setTransform(scale, 0, 0, scale, 0, 0);
    ctx.clearRect(0, 0, width, height);
    const styles = getComputedStyle(canvas);
    const played = styles.getPropertyValue('--accent').trim();
    const unplayed = styles.getPropertyValue('--muted').trim();
    const bar = width > 640 ? 3 : 2;
    const gap = width > 640 ? 2 : 1;
    const count = Math.min(peaks?.length || SAMPLE_COUNT, Math.floor(width / (bar + gap)));
    if (!count) return;
    const step = width / count;
    const middle = Math.floor(height / 2);
    for (let index = 0; index < count; index++) {
        let level = 0;
        if (peaks) {
            const start = Math.floor(index * peaks.length / count);
            const end = Math.floor((index + 1) * peaks.length / count);
            for (let sample = start; sample < end; sample++) level += peaks[sample];
            level /= end - start;
        }
        const upper = Math.max(2, Math.round(level * (middle - 3) / 3) * 3);
        const lower = Math.max(2, Math.round(upper * .55 / 3) * 3);
        ctx.fillStyle = index / count < progress ? played : unplayed;
        ctx.globalAlpha = 1;
        ctx.fillRect(Math.round(index * step + (step - bar) / 2), middle - upper, bar, upper);
        ctx.globalAlpha = .38;
        ctx.fillRect(Math.round(index * step + (step - bar) / 2), middle + 1, bar, lower);
    }
    if (progress > 0) {
        ctx.globalAlpha = 1;
        ctx.fillStyle = played;
        ctx.fillRect(Math.min(width - 2, Math.round(width * progress)), 0, 2, height);
    }
}
