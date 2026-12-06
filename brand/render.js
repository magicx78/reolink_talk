// Renders the brand SVGs of this repo to the PNGs HACS, Home Assistant and the README use.
//
// The SVGs set their text in the IoT OWL fonts (Syncopate, Barlow, JetBrains Mono, owl-brand
// 1.0.0). An SVG shown as an image cannot load web fonts, so the PNGs are the shipped files and
// this script draws them with Playwright/Chromium, loading the fonts from a local owl-brand copy.
// No font file is part of this repo.
//
// usage (from the repo root):
//   node brand/render.js [fonts-dir]
// fonts-dir defaults to the owl-brand copy in a sibling ha-openwrt-router checkout:
//   ../ha-openwrt-router/custom_components/openwrt_router/frontend/owl-brand/fonts
// needs: playwright with Chromium (require('playwright')).
// The committed PNGs were then recompressed losslessly (Pillow, save(optimize=True); pixels
// unchanged, about half the size). Do not palette-quantise them: the glow bands.
'use strict';
const fs = require('fs');
const path = require('path');
const { chromium } = require('playwright');

const root = path.resolve(__dirname, '..');
const fontsDir = path.resolve(process.argv[2] ||
  path.join(root, '..', 'ha-openwrt-router', 'custom_components', 'openwrt_router', 'frontend', 'owl-brand', 'fonts'));

const FONTS = [
  ['Syncopate', 700, 'syncopate-latin-700.woff2'],
  ['Barlow', 400, 'barlow-latin-400.woff2'],
  ['Barlow', 500, 'barlow-latin-500.woff2'],
  ['Barlow', 600, 'barlow-latin-600.woff2'],
  ['JetBrains Mono', '100 800', 'jetbrains-mono-latin-variable.woff2'],
];

const cc = 'custom_components/reolink_talk';
// [source svg, output png, width, height]
const JOBS = [
  ['brand/icon.svg', 'brand/icon.png', 256, 256],
  ['brand/icon.svg', `${cc}/brand/icon.png`, 256, 256],
  ['brand/icon.svg', `${cc}/brand/icon@2x.png`, 512, 512],
  ['brand/icon.svg', `${cc}/icon.png`, 256, 256],
  ['brand/icon.svg', `${cc}/icon@2x.png`, 512, 512],
  ['brand/logo.svg', `${cc}/brand/logo.png`, 512, 256],
  ['brand/logo.svg', `${cc}/brand/logo@2x.png`, 1024, 512],
  ['brand/logo.svg', `${cc}/logo.png`, 512, 256],
  ['brand/logo.svg', `${cc}/logo@2x.png`, 1024, 512],
  ['docs/banner.svg', 'docs/banner.png', 2400, 680],
];

function fontFaces() {
  return FONTS.map(([family, weight, file]) => {
    const p = path.join(fontsDir, file);
    if (!fs.existsSync(p)) throw new Error(`font missing: ${p} (pass the owl-brand fonts dir as argument)`);
    return `@font-face{font-family:'${family}';font-weight:${weight};font-style:normal;src:url('file://${p}') format('woff2');}`;
  }).join('\n');
}

(async () => {
  const css = fontFaces();
  const browser = await chromium.launch();
  for (const [src, out, w, h] of JOBS) {
    const svg = fs.readFileSync(path.join(root, src), 'utf8');
    const vb = svg.match(/viewBox="0 0 ([\d.]+) ([\d.]+)"/);
    const vw = Number(vb[1]);
    const vh = Number(vb[2]);
    if (Math.abs(w / h - vw / vh) > 0.01) throw new Error(`${out}: ${w}x${h} does not match the aspect of ${src}`);
    const page = await browser.newPage({ viewport: { width: vw, height: vh }, deviceScaleFactor: w / vw });
    const html = `<!doctype html><html><head><meta charset="utf-8"><style>${css}
      html,body{margin:0;padding:0;background:transparent}svg{display:block;width:${vw}px;height:${vh}px}</style></head>
      <body>${svg}</body></html>`;
    const tmp = path.join(require('os').tmpdir(), `reolink-talk-brand-${process.pid}.html`);
    fs.writeFileSync(tmp, html);
    await page.goto('file://' + tmp);
    await page.evaluate(() => document.fonts.ready);
    const missing = await page.evaluate(() => [...document.fonts].filter(f => f.status === 'error').map(f => f.family));
    if (missing.length) throw new Error(`fonts failed to load: ${missing.join(', ')}`);
    await page.screenshot({ path: path.join(root, out), omitBackground: true, clip: { x: 0, y: 0, width: vw, height: vh } });
    await page.close();
    fs.unlinkSync(tmp);
    console.log(`${src} -> ${out} (${w}x${h})`);
  }
  await browser.close();
})().catch(e => { console.error(e.message); process.exit(1); });
