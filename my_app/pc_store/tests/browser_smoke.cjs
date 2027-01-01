const assert = require('node:assert/strict');
const { mobilePlayback } = require('./mobile_playback.cjs');
const { checkPwa, checkInstallProfiles } = require('./pwa.cjs');
const { chromium, firefox, webkit } = require(process.env.SOUNDMESS_PLAYWRIGHT || 'playwright');

const baseURL = process.env.SOUNDMESS_TEST_URL || 'http://127.0.0.1:8001';

async function checkAlbumMenu(browser) {
    const page = await browser.newPage({ baseURL, viewport: { width: 1160, height: 640 }, reducedMotion: 'reduce' });
    try {
        await page.goto('/releases/');
        const opener = page.locator('.cover-frame [data-media-options]').first();
        await opener.evaluate(button => {
            document.getElementById('workspace').scrollTop += button.getBoundingClientRect().top - 405;
        });
        await opener.press('ArrowDown');
        const menu = page.locator('#media-menu:popover-open');
        await menu.waitFor();
        const button = await opener.boundingBox(), popup = await menu.boundingBox();
        const gap = button.y - (popup.y + popup.height);
        assert.ok(Math.abs(gap - 4) <= 1, 'Album menu should open directly above its button, including over the artwork');
        assert.equal(await menu.evaluate(panel => panel.getAnimations().length), 0);
        await page.keyboard.press('Escape');

        await page.setViewportSize({ width: 1160, height: 510 });
        const workspace = page.locator('#workspace');
        await opener.evaluate(button => {
            document.getElementById('workspace').scrollTop += button.getBoundingClientRect().top - 180;
        });
        const initialScroll = await workspace.evaluate(el => el.scrollTop);
        await opener.press('ArrowDown');
        await menu.waitFor();
        const fits = await menu.evaluate(panel => {
            const frame = document.getElementById('workspace');
            const content = frame.getBoundingClientRect(), rect = panel.getBoundingClientRect();
            return rect.top >= frame.querySelector('.page-back-bar').getBoundingClientRect().bottom
                && rect.bottom <= content.bottom && rect.left >= content.left && rect.right <= content.right;
        });
        assert.ok(fits, 'Album menu must stay inside the content panel below its sticky header');
        await page.mouse.move(930, 220);
        await page.mouse.wheel(0, 160);
        await page.keyboard.press('PageDown');
        await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
        assert.equal(await workspace.evaluate(el => el.scrollTop), initialScroll);
        assert.equal(await menu.isVisible(), true);
        await page.keyboard.press('Escape');
        await page.mouse.wheel(0, -80);
        await page.waitForFunction(y => document.getElementById('workspace').scrollTop < y, initialScroll);
    } finally {
        await page.close();
    }
}

async function checkTrackMenu(page, track) {
    const opener = track.locator('[data-media-options]');
    await opener.evaluate(button => {
        const workspace = document.getElementById('workspace');
        workspace.scrollTop += button.getBoundingClientRect().top - innerHeight / 2;
    });
    await opener.click();
    const menu = page.locator('#media-menu:popover-open');
    await menu.waitFor();
    const fits = await menu.evaluate(panel => {
        const rect = panel.getBoundingClientRect();
        const actions = [...panel.querySelectorAll('.media-menu-action:not([hidden])')];
        return actions.length === 7 && panel.querySelector('[data-menu-pages]').hidden
            && panel.scrollHeight <= panel.clientHeight + 1 && rect.left >= 0 && rect.right <= innerWidth + 1
            && rect.top >= 0 && rect.bottom <= innerHeight + 1 && actions.every(action => {
                const item = action.getBoundingClientRect();
                return item.height > 0 && item.top >= rect.top && item.bottom <= rect.bottom + 1;
            });
    });
    assert.ok(fits, 'Every track action should fit in the viewport without scrolling the menu');
    await page.keyboard.press('End');
    await page.keyboard.press('Escape');
    assert.equal(await opener.evaluate(button => document.activeElement === button), true);
}

async function guestJourney(browser) {
    const page = await browser.newPage({
        baseURL, viewport: { width: 320, height: 568 }, hasTouch: true,
        isMobile: browser.browserType().name() !== 'firefox',
    });
    try {
        await page.goto('/');
        const track = page.locator('.track-row.is-playable').first();
        const audio = await track.getAttribute('data-url');
        const partial = await page.request.get(audio, { headers: { Range: 'bytes=0-63' } });
        assert.equal(partial.status(), 206);
        assert.equal((await partial.body()).length, 64);
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 320);
        await checkTrackMenu(page, track);
        await track.locator('.track-title').click();
        await page.waitForFunction(() => !document.getElementById('main-player').paused);
        await page.locator('#player-queue').click();
        await page.locator('#queue-dialog[open]').waitFor();
        await page.keyboard.press('Escape');
        await page.locator('.mobile-tabs a[href="/radio/"]').click();
        await page.waitForURL('/radio/');
        assert.equal(await page.evaluate(() => document.getElementById('main-player').paused), false);
        return await (await page.request.get(audio)).body();
    } finally {
        await page.close();
    }
}

async function artistJourney(browser, audio) {
    const page = await browser.newPage({ baseURL });
    try {
        await page.goto('/login/');
        const login = page.locator('#page-dialog form');
        await login.locator('input[name="username"]').fill('demo_pulse');
        await login.locator('input[name="password"]').fill(process.env.SOUNDMESS_DEMO_PASSWORD);
        await login.locator('button[type="submit"]').click();
        await page.locator('#app-shell[data-authenticated="true"]').waitFor();
        await page.goto('/upload/');
        const csrf = await page.locator('meta[name="csrf-token"]').getAttribute('content');
        const title = 'Browser QA ' + Date.now();
        const response = await page.request.post('/upload/', {
            maxRedirects: 0,
            headers: { 'X-CSRFToken': csrf },
            multipart: {
                title, genre: 'rock', release_type: 'single', intent: 'submit',
                audio_file: { name: 'browser-test.wav', mimeType: 'audio/wav', buffer: audio },
            },
        });
        assert.equal(response.status(), 302);
        await page.goto('/artist/dashboard/');
        const detail = await page.getByRole('link', { name: title, exact: true }).getAttribute('href');
        for (let attempt = 0; attempt < 15; attempt++) {
            const result = await page.request.get(detail);
            if ((await result.text()).includes('id="track-waveform-peaks"')) return;
            await new Promise(resolve => setTimeout(resolve, 500));
        }
        assert.fail('The background worker did not prepare the uploaded waveform');
    } finally {
        await page.close();
    }
}

(async () => {
    const name = process.env.SOUNDMESS_BROWSER || 'chromium';
    const engine = { chromium, firefox, webkit }[name];
    await checkInstallProfiles(name);
    const browser = engine ? await engine.launch() : await chromium.launch({ channel: name });
    try {
        await checkPwa(browser, name);
        await checkAlbumMenu(browser);
        await artistJourney(browser, await guestJourney(browser));
        await mobilePlayback(browser, name);
        console.log(`Browser smoke passed: ${name} ${browser.version()}`);
    } finally {
        await browser.close();
    }
})().catch(error => {
    console.error(error.message);
    process.exitCode = 1;
});
