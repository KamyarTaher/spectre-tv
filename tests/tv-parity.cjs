// Run with Playwright's bundled Chromium and FFmpeg. Supply a reference web/tv directory and an output directory.
const assert = require('node:assert/strict');
const {execFileSync} = require('node:child_process');
const {mkdirSync, mkdtempSync, rmSync, statSync, existsSync} = require('node:fs');
const {join, resolve} = require('node:path');
const {tmpdir} = require('node:os');
const {chromium} = require('playwright');
const {startFixture} = require('./tv-fixture.cjs');

const screens = ['home', 'title', 'episodes', 'player', 'search', 'my-spectre', 'settings'];
const checks = {
  home: ['#hero', '#rows-container', '.row-track', '.row-track .card-surface', '#hero-bg img'],
  title: ['#detail-logo-wrap', '#detail-backdrop img', '#detail-similar', '#detail-cast', '#detail-actions'],
  episodes: ['.episodes-split', '#season-tabs', '.episode-row', '.ep-still', '.episode-copy'],
  player: ['#screen', '#p-osd', '#p-scrub', '#p-head'],
  search: ['#search-input', '.kb-grid', '.kb-key', '#search-results', '#search-results .card'],
  'my-spectre': ['#resume-rows', '#mylist-rows', '.compact .card-surface'],
};
const viewport = {width: 1920, height: 1080};

async function capture(browser, root, output, video, reference, phone = false) {
  const name = reference ? 'original' : 'public';
  const preferences = JSON.parse(process.argv[4] || '{}');
  const api = await startFixture(root, {reference, video, preferences});
  const errors = [];
  const context = await browser.newContext({reducedMotion: 'reduce', timezoneId: 'UTC',
    ...(phone ? {viewport: {width: 320, height: 640}, hasTouch: true, isMobile: true} :
      {viewport, userAgent: 'Mozilla/5.0 (Web0S; Linux) Chrome/132.0.0.0 Safari/537.36'})});
  const boxes = {};
  try {
    await context.route('**/*', route => route.request().url().startsWith(api.origin + '/') ? route.continue() : route.abort());
    const page = await context.newPage();
    page.setDefaultTimeout(9000);
    page.on('pageerror', err => { errors.push(err.message); console.error(name, err.message); });
    page.on('console', msg => { if (/Content Security Policy/i.test(msg.text())) errors.push(msg.text()); });
    await page.clock.setFixedTime(new Date('2026-01-18T19:06:00Z'));
    if (!existsSync(video)) {
      // Encode one generated picture at low frame rate. Use a real decoder, range requests and seek events.
      await page.goto(api.origin + '/pictures/4.svg');
      const frame = await page.screenshot({clip: {x: 0, y: 0, width: 960, height: 540}});
      execFileSync('ffmpeg', ['-nostdin', '-v', 'error', '-threads', '1', '-f', 'image2pipe', '-i', 'pipe:0',
        '-vf', 'loop=89:1:0,setpts=N/TB,format=yuv420p', '-r', '1', '-frames:v', '90', '-threads', '1',
        '-c:v', 'libvpx', '-deadline', 'realtime', '-b:v', '200k', video], {input: frame});
      assert(statSync(video).size < 10000000);
    }
    async function fits(selector) {
      const issues = await page.locator(selector).evaluateAll(nodes => nodes.flatMap(node => {
        const box = node.getBoundingClientRect();
        if (!box.width || !box.height) return [];
        const rail = node.closest('.genre-chips');
        const scrolls = rail && rail.scrollWidth > rail.clientWidth && getComputedStyle(rail).overflowX === 'auto';
        if (node.scrollWidth > node.clientWidth + 2 || (!scrolls && (box.x < -2 || box.right > innerWidth + 2)))
          return [[node.id || node.className, node.innerText, Math.round(box.x), Math.round(box.right), node.scrollWidth, node.clientWidth]];
        return [];
      }));
      if (issues.length) errors.push([selector, ...issues]);
    }
    async function shot(screen, selector) {
      await page.locator(selector).first().waitFor();
      await page.evaluate(async () => {
        const images = Array.from(document.images).filter(img => img.getAttribute('src') && img.getClientRects().length &&
          img.getBoundingClientRect().top < innerHeight && img.getBoundingClientRect().left < innerWidth);
        await Promise.all(images.map(img => img.decode().catch(() => {})));
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      });
      if (!reference) {
        await fits('.nav-btn, #hero-actions button, #detail-actions button, .ep-state, .season-btn, .kb-key, .filter-chip, .settings-card button, #p-controls button, .p-drawer-head button, #p-drawer button');
      }
      if (phone) return;
      for (const target of checks[screen] || []) {
        const rect = await page.locator(target).first().boundingBox();
        assert(rect, screen + ' ' + target);
        boxes[screen + ' ' + target] = Object.values(rect).map(Math.round);
      }
      await page.screenshot({path: join(output, name + '-' + screen + '.png'), animations: 'disabled'});
    }
    const click = selector => page.locator(selector).first().click();
    await page.goto(api.origin + '/tv/');
    await page.waitForSelector('body:not(.booting) #hero-bg img');
    await shot('home', '#rows-container .card');
    await click('#rows-container .card');
    await shot('title', '#detail-episodes-btn');
    if (!reference) {
      await click('#detail-more-btn');
      await fits('#detail-more-panel button');
      await page.keyboard.press('Escape');
      assert(await page.locator('#detail-more-panel').isHidden());
    }
    await click('#detail-episodes-btn');
    await shot('episodes', '#episodes-list .episode-row');
    await click('#episodes-back');
    await click('#detail-play');
    await page.waitForFunction(() => document.querySelector('#p-prep').hidden && !document.querySelector('#screen').paused);
    await page.evaluate(() => {
      const v = document.querySelector('#screen');
      v.pause();
      v.currentTime = 18;
    });
    await page.waitForFunction(() => !document.querySelector('#screen').seeking);
    await shot('player', '#p-tracks');
    await click('#p-tracks');
    await page.locator('#p-drawer').waitFor();
    if (!reference) await fits('#p-drawer button, #p-drawer h2, #p-drawer .p-tool-row');
    await click('.p-drawer-close');
    await click('#p-back');
    await click('#detail-back');
    for (const [tab, screen, selector] of [['search','search','#search-results .card'],
        ['mylist','my-spectre','#resume-rows .card'], ['settings','settings','#cfg-intro-sound']]) {
      await click('[data-nav="' + tab + '"]');
      await shot(screen, selector);
      if (phone && tab === 'search') {
        // The horizontal genre strip scrolls independently of the result grid.
        for (const chip of await page.locator('#genre-chips button').all()) {
          await chip.scrollIntoViewIfNeeded();
          const rect = await chip.boundingBox();
          assert(rect.x >= 0 && rect.x + rect.width <= page.viewportSize().width);
        }
      }
    }
    if (!reference) {
      if (!phone) {
        await page.keyboard.press('Enter');
        await page.waitForFunction(() => document.querySelector('#cfg-prefs-msg').classList.contains('ok'));
        assert.equal(api.prefs.intro_sound, false);
        await page.keyboard.press('ArrowDown');
        await page.keyboard.press('Enter');
        await page.waitForFunction(() => document.querySelector('#cfg-prefs-msg').classList.contains('ok'));
        assert.equal(api.prefs.prefetch, false);
      }
      await click('#cfg-size');
      await page.waitForFunction(() => document.querySelector('#cfg-prefs-msg').classList.contains('ok'));
      assert.equal(api.prefs.subtitle_size, 'large');
      await click('#cfg-audio-pref');
      await page.locator('#audio-options button').filter({hasText: /^English$/}).click();
      await page.locator('#cfg-language-msg.ok').waitFor();
      assert.equal(api.prefs.audio_language, 'en');
      await click('#cfg-sub-pref');
      if (!phone) {
        for (let n = 0; n < 15; n++) await page.keyboard.press('ArrowDown');
        const inside = await page.evaluate(() => {
          const a = document.activeElement.getBoundingClientRect(), b = document.querySelector('#sub-options').getBoundingClientRect();
          return a.top >= Math.max(0, b.top) && a.bottom <= Math.min(innerHeight, b.bottom);
        });
        assert(inside, 'D-pad selection must stay inside the scrollable language list');
      }
      await page.keyboard.press('Escape');
      assert(await page.locator('#sub-options').isHidden());
      assert.equal(await page.evaluate(() => document.activeElement.id), 'cfg-sub-pref');
      await click('#btn-scan');
      await page.locator('#cfg-scan-msg.ok').waitFor();
      await click('[data-nav="search"]');
      await click('#search-results [data-id="11"]');
      await page.locator('#detail-play:disabled').waitFor();
      assert.equal((await page.locator('#detail-play').innerText()).trim(), 'Not in your library');
      await fits('#detail-actions button, #detail-back');
      const opens = api.requests.filter(path => path === 'stream/open').length;
      await page.evaluate(() => document.dispatchEvent(new KeyboardEvent('keydown', {keyCode: 415, bubbles: true})));
      await page.waitForLoadState('domcontentloaded');
      assert(await page.locator('#player').isHidden());
      assert.equal(api.requests.filter(path => path === 'stream/open').length, opens);
      assert.equal(await page.locator('#detail-actions .watch:visible, #detail-trailer:visible').count(), 2);
    }
    assert.deepEqual(errors, []);
    return boxes;
  } finally {
    await context.close();
    await api.close();
  }
}

async function run() {
  const [, , original, output] = process.argv;
  assert(original && output, 'Usage: node tests/tv-parity.cjs <reference web/tv> <output directory>');
  mkdirSync(output, {recursive: true});
  const scratch = mkdtempSync(join(tmpdir(), 'spectre-tv-'));
  let browser;
  try {
    const video = join(scratch, 'clip.webm');
    browser = await chromium.launch({headless: true, args: ['--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1']});
    const reference = await capture(browser, resolve(original), output, video, true);
    const root = join(__dirname, '../web/tv');
    const current = await capture(browser, root, output, video, false);
    const bytes = screens.reduce((total, screen) => total + ['public', 'original'].reduce((n, name) =>
      n + statSync(join(output, name + '-' + screen + '.png')).size, 0), 0);
    console.log(screens.length + ' pairs, ' + bytes + ' bytes');
    assert(bytes < 20000000);
    assert.deepEqual(current, reference, 'The original and translated screen geometry must match');
    await capture(browser, root, output, video, false, true);
    console.log('Checked TV and 320px touch layout');
  } finally {
    await browser?.close();
    rmSync(scratch, {recursive: true, force: true});
  }
}
run().catch(err => { console.error(err); process.exitCode = 1; });
