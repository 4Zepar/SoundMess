const TRACK_KEY = 'soundmess.player.v2';
const QUEUE_KEY = 'soundmess.player.queue.v1';

function read(key) {
    try {
        return JSON.parse(localStorage.getItem(key) || 'null');
    } catch {
        return null;
    }
}

function write(key, value) {
    try {
        localStorage.setItem(key, JSON.stringify(value));
    } catch {
        // Playback remains available when storage is disabled or full.
    }
}

export function playbackAccount() {
    return document.getElementById('app-shell').dataset.user;
}

export function restoreTrack(track) {
    if (!track?.id || typeof track.url !== 'string') return null;
    try {
        const url = new URL(track.url, location.origin);
        if (url.origin !== location.origin || url.pathname !== '/track/' + track.id + '/audio/'
            || !/^\d+$/.test(track.id)) return null;
        return { ...track, id: String(track.id), url: url.pathname, radioSession: undefined, delivery: undefined };
    } catch {
        return null;
    }
}

export function compactTrack({ envelope, delivery, radioSession, ...track }) {
    return track;
}

function restoreTracks(tracks) {
    return Array.isArray(tracks) ? tracks.map(restoreTrack).filter(Boolean) : [];
}

export function readPlayback() {
    const saved = read(TRACK_KEY);
    if (!saved || typeof saved !== 'object' || ('account' in saved && saved.account !== playbackAccount())) return null;
    return { ...saved, track: restoreTrack(saved.track) };
}

export function writePlayback(player) {
    write(TRACK_KEY, {
        account: playbackAccount(),
        track: player.current && compactTrack(player.current), position: player.position,
        volume: player.audio.volume, repeat: player.repeat, shuffle: player.shuffle,
    });
}

export function readQueue(trackId) {
    const saved = read(QUEUE_KEY);
    if (saved?.account !== playbackAccount() || saved.trackId !== trackId) return null;
    return {
        source: typeof saved.source === 'string' ? saved.source : null,
        manual: restoreTracks(saved.manual), queue: restoreTracks(saved.queue), order: restoreTracks(saved.order),
        station: saved.station,
    };
}

export function writeQueue(player) {
    write(QUEUE_KEY, {
        account: playbackAccount(), trackId: player.current?.id || null, source: player.queueSource,
        manual: player.manual.map(compactTrack),
        queue: player.queue.map(compactTrack),
        order: player.playOrder.map(compactTrack),
        station: player.radio.snapshot(),
    });
}

export function restoreStationTracks(tracks, session) {
    return restoreTracks(tracks).map(track => ({ ...track, radioSession: session }));
}
