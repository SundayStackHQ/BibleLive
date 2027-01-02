/**
 * Rebuild the app icons from their SVG sources:
 *
 *   npm run icons            (from frontend/)
 *
 * Writes scripts/windows/installer/biblelive.ico and scripts/macos/biblelive.icns. Both are
 * committed; run this only after changing scripts/icons/app-icon.svg, or favicon.svg or
 * brand-mark.svg in src/shared. A browser draws the SVGs: Playwright's Chromium, or else an
 * installed Edge or Chrome.
 */
import { readFile, writeFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'

const repo = new URL('../../', import.meta.url)
const appIcon = await readFile(new URL('scripts/icons/app-icon.svg', repo), 'utf8')
const favicon = await readFile(new URL('frontend/src/shared/favicon.svg', repo), 'utf8')
const brandMark = await readFile(new URL('frontend/src/shared/brand-mark.svg', repo), 'utf8')

// The app icon has too much detail up to 32 px, and at 16 px even a bold waveform blurs.
const SIMPLE_UP_TO = 32
const PLAIN_UP_TO = 16

/** The artwork's viewBox, full and simple: Windows fills the icon, macOS wants a margin. */
const WINDOWS = { full: [84, 84, 856, 856], simple: [0, 0, 256, 256] }
const MAC = { full: [0, 0, 1024, 1024], simple: [-31, -31, 318, 318] }

/** The brand mark's waveform on whole pixels of this size, so that no bar blurs. */
function waveform([origin, , extent], size) {
  const unit = extent / size
  const width = Math.round(14 / unit)
  const pitch = width + 1
  const tallest = Math.round(54 / unit)
  const left = Math.round((91 - origin) / unit - (4 * pitch + width) / 2)
  const top = Math.round((80 - origin) / unit - tallest / 2)
  return [0, 1, 2, 3, 4]
    .map(bar => {
      const inset = Math.abs(bar - 2)
      const x = origin + (left + bar * pitch) * unit
      const y = origin + (top + inset) * unit
      const height = (tallest - 2 * inset) * unit
      return `M${x} ${y}h${width * unit}v${height}h${-width * unit}Z`
    })
    .join('')
}

const ICO_SIZES = [16, 24, 32, 48, 64, 256]
// ic11 to ic14 are the 2x variants of 16, 32, 128 and 256 pt.
const ICNS_ENTRIES = [
  ['icp4', 16],
  ['icp5', 32],
  ['ic11', 32],
  ['ic12', 64],
  ['ic07', 128],
  ['ic08', 256],
  ['ic13', 256],
  ['ic09', 512],
  ['ic14', 512],
  ['ic10', 1024],
]

async function launchBrowser() {
  for (const channel of [undefined, 'msedge', 'chrome']) {
    try {
      return await chromium.launch({ channel })
    } catch {
      // Not installed: try the next one.
    }
  }
  throw new Error('No browser found. Run "npx playwright install chromium" and try again.')
}

/** One size as PNG bytes and as top-down RGBA pixels. */
async function render(page, size, platform) {
  const viewBox = size <= SIMPLE_UP_TO ? platform.simple : platform.full
  const source = size <= PLAIN_UP_TO ? favicon : size <= SIMPLE_UP_TO ? brandMark : appIcon
  const svg = source
    .replace(/<!--[\s\S]*?-->\s*/, '')
    .replace(
      /<svg [^>]*>/,
      `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" ` +
        `viewBox="${viewBox.join(' ')}">`
    )
    .replace(/(id="waveform"[^>]* d=")[^"]*/, (_, start) => start + waveform(viewBox, size))
  const { png, rgba } = await page.evaluate(
    async ({ svg, size }) => {
      const image = new Image()
      image.src = `data:image/svg+xml;base64,${btoa(svg)}`
      await image.decode()
      const canvas = document.createElement('canvas')
      canvas.width = canvas.height = size
      const context = canvas.getContext('2d')
      context.drawImage(image, 0, 0, size, size)
      return {
        png: canvas.toDataURL('image/png').split(',')[1],
        rgba: Array.from(context.getImageData(0, 0, size, size).data),
      }
    },
    { svg, size }
  )
  return { png: Buffer.from(png, 'base64'), rgba: Buffer.from(rgba) }
}

/** ICO image: BITMAPINFOHEADER (height doubled), bottom-up BGRA pixels, 1-bpp AND mask. */
function dib(size, rgba) {
  const header = Buffer.alloc(40)
  header.writeUInt32LE(40, 0)
  header.writeInt32LE(size, 4)
  header.writeInt32LE(size * 2, 8)
  header.writeUInt16LE(1, 12)
  header.writeUInt16LE(32, 14)
  const pixels = Buffer.alloc(size * size * 4)
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      const from = (y * size + x) * 4
      const to = ((size - 1 - y) * size + x) * 4
      pixels[to] = rgba[from + 2]
      pixels[to + 1] = rgba[from + 1]
      pixels[to + 2] = rgba[from]
      pixels[to + 3] = rgba[from + 3]
    }
  }
  // All zero: the alpha channel decides.
  const mask = Buffer.alloc(Math.ceil(size / 32) * 4 * size)
  return Buffer.concat([header, pixels, mask])
}

/** Small sizes are classic DIB entries (what Tk and old shells read), 256 px is a PNG. */
async function buildIco(page) {
  const images = []
  for (const size of ICO_SIZES) {
    const { png, rgba } = await render(page, size, WINDOWS)
    images.push({ size, data: size >= 256 ? png : dib(size, rgba) })
  }
  const head = Buffer.alloc(6 + 16 * images.length)
  head.writeUInt16LE(1, 2)
  head.writeUInt16LE(images.length, 4)
  let offset = head.length
  images.forEach(({ size, data }, index) => {
    const entry = 6 + 16 * index
    head.writeUInt8(size % 256, entry)
    head.writeUInt8(size % 256, entry + 1)
    head.writeUInt16LE(1, entry + 4)
    head.writeUInt16LE(32, entry + 6)
    head.writeUInt32LE(data.length, entry + 8)
    head.writeUInt32LE(offset, entry + 12)
    offset += data.length
  })
  return Buffer.concat([head, ...images.map(({ data }) => data)])
}

function icnsChunk(type, data) {
  const head = Buffer.alloc(8)
  head.write(type, 0, 'latin1')
  head.writeUInt32BE(8 + data.length, 4)
  return Buffer.concat([head, data])
}

async function buildIcns(page) {
  const entries = []
  for (const [type, size] of ICNS_ENTRIES) {
    const { png } = await render(page, size, MAC)
    entries.push(icnsChunk(type, png))
  }
  return icnsChunk('icns', Buffer.concat(entries))
}

const browser = await launchBrowser()
try {
  const page = await browser.newPage()
  for (const [path, build] of [
    ['scripts/windows/installer/biblelive.ico', buildIco],
    ['scripts/macos/biblelive.icns', buildIcns],
  ]) {
    const target = new URL(path, repo)
    const bytes = await build(page)
    await writeFile(target, bytes)
    console.log(`wrote ${fileURLToPath(target)} (${bytes.length} bytes)`)
  }
} finally {
  await browser.close()
}
