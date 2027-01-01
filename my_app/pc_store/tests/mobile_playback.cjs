const assert = require('node:assert/strict');
const { chromium, firefox, webkit } = require(process.env.SOUNDMESS_PLAYWRIGHT || 'playwright');
const baseURL = process.env.SOUNDMESS_TEST_URL || 'http://127.0.0.1:8001';

async function playing(page, expected, minimum = 0) {
    await page.waitForFunction(([expected, minimum]) => [...document.querySelectorAll('audio[data-track-id]')]
        .some(audio => audio.paused !== expected && audio.currentTime >= minimum), [expected, minimum]);
}

async function mobilePlayback(browser, engine) {
    // This test must intercept and hold the refill request. pwa.cjs tests the real worker and Django radio.
    const page = await browser.newPage({
        baseURL, viewport: { width: 390, height: 844 }, hasTouch: true, reducedMotion: 'reduce', serviceWorkers: 'block',
    });
    const errors = [];
    let releaseBatch;
    page.on('pageerror', error => errors.push(error.message));
    try {
        await page.addInitScript(() => {
            window.mediaActions = new Map();
            Object.defineProperty(navigator, 'mediaSession', { value: {
                playbackState: 'none',
                setActionHandler(action, handler) { window.mediaActions.set(action, handler); },
                setPositionState(state) { window.mediaPosition = state; },
            } });
            window.MediaMetadata ||= class { constructor(values) { Object.assign(this, values); } };
        });
        await page.goto('/');
        const tracks = await page.locator('#list-results [data-track-source][data-url]').evaluateAll(rows =>
            rows.filter(row => row.dataset.url).slice(0, 3).map(({dataset}) => ({
                id: dataset.trackId, url: dataset.url, title: dataset.title, artist: dataset.artist, cover: dataset.cover,
                detail: dataset.detail, duration: Number(dataset.duration), countable: false, provider: 'local',
            })));
        assert.equal(tracks.length, 3);
        let batches = 0;
        let pendingBatch;
        await page.route('**/radio/batch/', async route => {
            batches += 1;
            if (pendingBatch) await pendingBatch;
            await route.fulfill({ json: { tracks, delivery: '', recycled: false, feedback: { less_artists: [] } } });
        });
        await page.goto('/radio/');
        await page.locator('[data-radio-main]').click();
        await playing(page, true);
        await page.waitForFunction(() => navigator.mediaSession.playbackState === 'playing'
            && Boolean(window.mediaActions.get('nexttrack')) && window.mediaPosition?.duration > 0);
        const firstTitle = await page.locator('#player-track-title').textContent();
        assert.equal(await page.evaluate(() => navigator.mediaSession.metadata.title), firstTitle);

        await page.evaluate(() => window.mediaActions.get('seekto')({ seekTime: 9 }));
        await playing(page, true, 9);
        await page.evaluate(() => window.mediaActions.get('pause')());
        await playing(page, false, 9);

        pendingBatch = new Promise(resolve => { releaseBatch = resolve; });
        await page.reload();
        await playing(page, false, 9);
        assert.equal(await page.locator('#player-track-title').textContent(), firstTitle);
        await page.waitForFunction(() => navigator.mediaSession.playbackState === 'paused');
        await page.evaluate(() => {
            const audio = document.querySelector('audio[data-track-id]');
            Object.defineProperty(audio, 'error', { configurable: true, value: { code: 4 } });
            audio.dispatchEvent(new Event('error'));
            delete audio.error;
        });
        assert.equal(await page.locator('#player-track-title').textContent(), firstTitle);
        await playing(page, false, 9);
        await page.locator('#player-toggle').click();
        await playing(page, true, 9);
        assert.equal(await page.locator('#player-track-title').textContent(), firstTitle);
        assert.ok(batches >= 2, 'station refills in parallel');
        pendingBatch = null;
        releaseBatch();

        await page.context().setOffline(true);
        await playing(page, false, 9);
        await page.context().setOffline(false);
        await page.waitForFunction(() => navigator.onLine);
        assert.equal(await page.evaluate(() => navigator.mediaSession.playbackState), 'paused');
        const afterLoss = await page.evaluate(() => document.querySelector('audio[data-track-id]').currentTime);
        await page.locator('#player-toggle').click();
        await playing(page, true, afterLoss - 0.1);
        // A media network error may happen even when the OS still reports a connection.
        await page.evaluate(() => {
            const audio = [...document.querySelectorAll('audio[data-track-id]')].find(item => !item.paused);
            Object.defineProperty(audio, 'error', { configurable: true, value: { code: 2 } });
            audio.dispatchEvent(new Event('error'));
            delete audio.error;
        });
        await playing(page, false, afterLoss - 0.1);
        assert.equal(await page.locator('#player-track-title').textContent(), firstTitle);
        await page.locator('#player-toggle').click();
        await playing(page, true, afterLoss - 0.1);
        await page.evaluate(() => window.mediaActions.get('nexttrack')());
        await page.waitForFunction(title => document.querySelector('#player-track-title').textContent !== title, firstTitle);
        await playing(page, true);

        await page.goto('/');
        const row = page.locator('#list-results [data-track-source] .track-title:not(:disabled)').first();
        await row.click();
        await playing(page, true);
        await page.evaluate(() => window.mediaActions.get('seekto')({ seekTime: 7 }));
        await playing(page, true, 7);
        await page.locator('#player-toggle').click();
        await playing(page, false, 7);
        await page.reload();
        await playing(page, false, 7);
        const trackBeforeNext = await page.locator('#player-track-title').textContent();
        await page.waitForFunction(() => Boolean(window.mediaActions.get('nexttrack')));
        await page.evaluate(() => window.mediaActions.get('nexttrack')());
        await page.waitForFunction(title => document.querySelector('#player-track-title').textContent !== title, trackBeforeNext);
        await playing(page, true);
        assert.deepEqual(errors, []);
        console.log('Mobile playback passed on ' + engine);
    } finally {
        releaseBatch?.();
        await page.close();
    }
}

if (require.main === module) {
    (async () => {
        const name = process.env.SOUNDMESS_BROWSER || 'chromium';
        const browser = await { chromium, firefox, webkit }[name].launch();
        try { await mobilePlayback(browser, name); }
        finally { await browser.close(); }
    })().catch(error => { console.error(error); process.exitCode = 1; });
}
module.exports = { mobilePlayback };
