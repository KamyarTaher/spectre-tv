#!/usr/bin/env node
// Offline only. See web/tv/DESIGN.md for the render toolchain.
'use strict';
const {execFileSync} = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {chromium} = require('playwright');

const root = path.resolve(__dirname, '..');
const tv = path.join(root, 'web/tv');
const splash = path.join(root, 'webos/splash.png');
const fps = 60, frames = 252;
const file = i => String(i).padStart(3, '0') + '.png';

// Lossless crops avoid the small rounding differences between the TV launcher
// and Chromium scaling and alpha-blending the three source textures separately.
// Black out the covered area so the HTML doesn't carry the emblem twice.
function inlineSplash() {
  const index = path.join(tv, 'index.html');
  let html = fs.readFileSync(index, 'utf8');
  const aura = execFileSync('ffmpeg', ['-v', 'error', '-i', splash,
    '-vf', 'crop=1280:936:320:0,drawbox=x=400:y=228:w=480:h=520:color=black:t=fill,format=rgb24',
    '-f', 'image2pipe', '-vcodec', 'png', '-']);
  const webp = ['-quiet', '-lossless', '-m', '6', '-o', '-'];
  const layers = {
    aura: execFileSync('cwebp', [...webp, '--', '-'], {input: aura}),
    emblem: execFileSync('cwebp', [...webp, '-crop', '720', '228', '480', '480', splash]),
    wordmark: execFileSync('cwebp', [...webp, '-crop', '720', '676', '480', '72', splash]),
  };
  for (const [name, bytes] of Object.entries(layers)) {
    const prefix = 'class="launch-' + name + '" src="data:image/webp;base64,';
    const start = html.indexOf(prefix);
    if (start < 0) throw Error('Missing inline ' + name);
    const end = html.indexOf('"', start + prefix.length);
    html = html.slice(0, start + prefix.length) + bytes.toString('base64') + html.slice(end);
  }
  return html;
}

async function render(dir) {
  const browser = await chromium.launchPersistentContext(path.join(dir, 'profile'), {
    executablePath: process.env.CHROMIUM,
    headless: true,
    args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader'],
  });
  try {
    const page = browser.pages()[0];
    await page.addScriptTag({path: path.join(__dirname, 'tv-intro-shader.js')});
    const images = {};
    for (const name of ['aura', 'emblem', 'wordmark']) {
      images[name] = 'data:image/webp;base64,' + fs.readFileSync(path.join(tv, 'brand-' + name + '.webp'), 'base64');
    }
    await page.evaluate(async sources => {
      const layers = {};
      for (const [key, src] of Object.entries(sources)) {
        const image = new Image();
        image.src = src;
        await image.decode();
        layers[key] = image;
      }
      window.render = window.createBloomRenderer(layers);
    }, images);

    // Use the packaged launcher's exact first frame before animating its layers.
    fs.copyFileSync(splash, path.join(dir, file(0)));
    for (let i = 1; i < frames; i++) {
      const png = await page.evaluate(t => window.render(t), i / fps);
      fs.writeFileSync(path.join(dir, file(i)), Buffer.from(png.split(',')[1], 'base64'));
      if (i % fps === 0) console.log('Rendered', i, '/', frames);
    }
  } finally {
    await browser.close();
  }
}

function encode(dir) {
  const out = path.join(dir, 'brand-intro.mp4');
  const input = ['-nostdin', '-loglevel', 'error', '-framerate', String(fps), '-i', '%03d.png'];
  const video = [
    '-vf', 'scale=in_range=full:out_range=tv:out_color_matrix=bt709:flags=accurate_rnd+full_chroma_int',
    '-color_range', 'tv', '-colorspace', 'bt709', '-color_trc', 'bt709', '-color_primaries', 'bt709',
    '-c:v', 'libx264', '-preset', 'slow', '-profile:v', 'high', '-level:v', '4.2', '-pix_fmt', 'yuv420p',
    '-threads:v', '1', '-refs', '4', '-g', '120', '-b:v', '2680k', '-maxrate', '5200k', '-bufsize', '2600k',
  ];
  // Two passes put the byte budget into the moving silk and the fly-through.
  const run = args => execFileSync('ffmpeg', [...input, ...args], {cwd: dir, stdio: 'inherit'});
  run([...video, '-pass', '1', '-f', 'null', '-']);
  run(['-i', path.join(tv, 'brand-intro.mp3'), ...video, '-pass', '2',
    '-c:a', 'aac', '-ar', '48000', '-b:a', '192k', '-movflags', '+faststart', out]);
  const data = fs.readFileSync(out);
  const {streams: [v, a]} = JSON.parse(execFileSync('ffprobe',
    ['-v', 'error', '-of', 'json', '-show_streams', out]));
  if (data.length > 1600000 || data.indexOf('moov') < 0 || data.indexOf('moov') > data.indexOf('mdat') ||
      v.codec_name !== 'h264' || v.profile !== 'High' || v.level !== 42 || v.pix_fmt !== 'yuv420p' ||
      v.width !== 1920 || v.height !== 1080 || v.avg_frame_rate !== fps + '/1' || +v.nb_frames !== frames ||
      v.color_space !== 'bt709' || v.color_range !== 'tv' || a.codec_name !== 'aac' || +a.sample_rate !== 48000 ||
      [v, a].some(s => +s.start_time !== 0 || +s.duration !== frames / fps)) {
    throw Error('Invalid media: ' + data.length + ' bytes ' + JSON.stringify([v, a]));
  }
  fs.copyFileSync(out, path.join(tv, path.basename(out)));
  console.log('Wrote', path.basename(out), data.length, 'bytes');
}

async function main() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'spectre-bake-'));
  try {
    const html = inlineSplash();
    await render(dir);
    encode(dir);
    fs.writeFileSync(path.join(tv, 'index.html'), html);
  } finally {
    fs.rmSync(dir, {recursive: true, force: true});
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
