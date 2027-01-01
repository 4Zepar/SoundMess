const assert = require('node:assert/strict');
const { chromium, firefox, webkit } = require(process.env.SOUNDMESS_PLAYWRIGHT || 'playwright');

const baseURL = process.env.SOUNDMESS_TEST_URL || 'http://127.0.0.1:8001';

async function checkInstallation(isMobile) {
    // Chromium excludes incognito profiles from installation. Use a disposable normal profile.
    const context = await chromium.launchPersistentContext('', {
        channel: 'chromium', baseURL, isMobile, hasTouch: isMobile, reducedMotion: 'reduce',
        viewport: isMobile ? { width: 390, height: 844 } : { width: 1440, height: 900 },
    });
    try {
        const page = await context.newPage();
        await page.goto(isMobile ? '/radio/' : '/');
        await page.waitForFunction(() => navigator.serviceWorker.controller);
        const cdp = await context.newCDPSession(page);
        const manifest = await cdp.send('Page.getAppManifest');
        assert.deepEqual(manifest.errors, []);
        assert.equal(JSON.parse(manifest.data).display, 'standalone');
        assert.deepEqual((await cdp.send('Page.getInstallabilityErrors')).installabilityErrors, []);
    } finally {
        await context.close();
    }
}

async function checkInstallProfiles(engine) {
    if (engine === 'chromium') {
        await checkInstallation(false);
        await checkInstallation(true);
    }
}

async function checkPwa(browser, engine) {
    const page = await browser.newPage({
        baseURL, locale: 'ru-RU', viewport: { width: 390, height: 844 }, reducedMotion: 'reduce',
    });
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    try {
        await page.goto('/radio/');
        await page.waitForFunction(() => navigator.serviceWorker.controller);
        const worker = await page.evaluate(async () => ({
            script: navigator.serviceWorker.controller.scriptURL,
            scope: (await navigator.serviceWorker.ready).scope,
        }));
        assert.equal(worker.script, new URL('/sw.js', baseURL).href);
        assert.equal(worker.scope, new URL('/', baseURL).href);
        await page.goto('/profile/');
        assert.equal(new URL(page.url()).pathname, '/login/');
        await page.goto('/');
        const audio = await page.locator('#list-results [data-track-source][data-url]').first().getAttribute('data-url');
        const result = await page.evaluate(async url => {
            const audio = await fetch(url, { headers: { Range: 'bytes=0-31' } });
            const batch = await fetch('/radio/batch/', {
                method: 'POST', body: '{}',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': document.querySelector('meta[name=csrf-token]').content },
            });
            const shell = await fetch('/radio/', { headers: { 'X-SoundMess-Navigation': 'shell' } });
            return {
                status: audio.status, size: (await audio.arrayBuffer()).byteLength,
                tracks: (await batch.json()).tracks.length, shell: await shell.text(), caches: await caches.keys(),
            };
        }, audio);
        assert.equal(result.status, 206);
        assert.equal(result.size, 32);
        assert.ok(result.tracks > 0);
        assert.match(result.shell, /id="app-shell"/);
        assert.doesNotMatch(result.shell, /rel="manifest"/);
        assert.deepEqual(result.caches, []);

        await page.goto('/radio/');
        await page.locator('[data-radio-main]').click();
        await page.waitForFunction(() => [...document.querySelectorAll('audio[data-track-id]')]
            .some(audio => !audio.paused && audio.currentTime > 0));
        const current = await page.evaluate(() => {
            const audio = [...document.querySelectorAll('audio[data-track-id]')].find(item => !item.paused);
            audio.currentTime = 4;
            return audio.dataset.trackId;
        });
        await page.locator('#player-toggle').click();
        await page.waitForFunction(() => [...document.querySelectorAll('audio[data-track-id]')]
            .some(audio => audio.paused && audio.currentTime >= 4));
        await page.reload();
        await page.waitForFunction(id => [...document.querySelectorAll('audio[data-track-id]')]
            .some(audio => audio.dataset.trackId === id && audio.paused && audio.currentTime >= 4), current);
        assert.ok(await page.evaluate(() => Boolean(navigator.serviceWorker.controller)));

        if (engine === 'chromium') {
            // Playwright's offline emulation also covers worker requests in Chromium.
            await page.context().setOffline(true);
            const offline = await page.goto('/radio/?check=offline');
            assert.equal(offline.status(), 503);
            await page.locator('a[href=""]').waitFor();
            assert.equal(await page.locator('meta[name="csrf-token"]').count(), 0);
            await page.context().setOffline(false);
            await page.locator('#app-shell[data-page="radio_page"]').waitFor();
            assert.equal(new URL(page.url()).search, '?check=offline');
            assert.ok(await page.evaluate(() => [...document.querySelectorAll('audio')].every(item => item.paused)));
        }
        assert.deepEqual(errors, []);
        console.log('PWA checks passed on ' + engine);
    } finally {
        await page.close();
    }
}

if (require.main === module) {
    (async () => {
        const name = process.env.SOUNDMESS_BROWSER || 'chromium';
        await checkInstallProfiles(name);
        const browser = await { chromium, firefox, webkit }[name].launch();
        try { await checkPwa(browser, name); }
        finally { await browser.close(); }
    })().catch(error => { console.error(error); process.exitCode = 1; });
}
module.exports = { checkPwa, checkInstallProfiles };
