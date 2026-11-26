// SODA monogram: "SO / DA" in a 2×2 grid of stroked mono glyphs plus the wordmark's accent square.
// Glyphs are paths (no fonts), so every render is identical. Source of truth for all icon files.

export const COLORS = { bg: '#16171a', fg: '#ffffff', accent: '#7d9bff' }

// Stroke centerlines in a 120×130 cell.
const GLYPHS = {
  S: 'M103 33C96 21 80 15 61 15C36 15 18 27 18 44C18 61 34 66 60 69C88 72 104 80 104 98C104 116 85 125 60 125C40 125 24 118 16 106',
  O: 'M56 15H64C88 15 104 31 104 55V85C104 109 88 125 64 125H56C32 125 16 109 16 85V55C16 31 32 15 56 15Z',
  D: 'M18 15H50C84 15 104 36 104 70C104 104 84 125 50 125H18Z',
  A: 'M14 125L60 15L106 125M31 87H89',
}
const CELL_W = 120
const CELL_H = 130
const GAP = 40
const STROKE = 28
const DOT = 26

/** The monogram centred in a `size`×`size` box, scaled to `scale` of the box. */
function monogram(size, scale) {
  const gridW = CELL_W * 2 + GAP
  const gridH = CELL_H * 2 + GAP
  const totalW = gridW + 14 + DOT // accent square after the last cell
  const s = (size * scale) / Math.max(totalW, gridH)
  const x0 = (size - totalW * s) / 2
  const y0 = (size - gridH * s) / 2
  const cells = [
    ['S', 0, 0],
    ['O', 1, 0],
    ['D', 0, 1],
    ['A', 1, 1],
  ]
  const glyphs = cells
    .map(([g, cx, cy]) => `<path transform="translate(${cx * (CELL_W + GAP)} ${cy * (CELL_H + GAP)})" d="${GLYPHS[g]}"/>`)
    .join('')
  const dotX = gridW + 14
  const dotY = gridH - 15 - DOT / 2 - 2
  return (
    `<g transform="translate(${x0.toFixed(2)} ${y0.toFixed(2)}) scale(${s.toFixed(4)})">` +
    `<g fill="none" stroke="${COLORS.fg}" stroke-width="${STROKE}" stroke-linecap="round" stroke-linejoin="round">${glyphs}</g>` +
    `<rect x="${dotX}" y="${dotY}" width="${DOT}" height="${DOT}" rx="4" fill="${COLORS.accent}"/>` +
    `</g>`
  )
}

const svg = (size, body) =>
  `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 ${size} ${size}">${body}</svg>\n`

/** App icon ("any"): rounded square, transparent corners. */
export const iconAny = (size = 512) =>
  svg(size, `<rect width="${size}" height="${size}" rx="${size * 0.22}" fill="${COLORS.bg}"/>${monogram(size, 0.7)}`)

/** Maskable: full bleed, mark inside the 80 % safe circle (here 56 % of the box). */
export const iconMaskable = (size = 512) => svg(size, `<rect width="${size}" height="${size}" fill="${COLORS.bg}"/>${monogram(size, 0.56)}`)

/** apple-touch-icon: full bleed (iOS rounds the corners itself), no transparency. */
export const iconApple = (size = 180) => svg(size, `<rect width="${size}" height="${size}" fill="${COLORS.bg}"/>${monogram(size, 0.68)}`)

/** Favicon: four letters are mush at 16 px, so a single S and the accent square. */
export const favicon = (size = 64) => {
  const s = size / 64
  return svg(
    size,
    `<rect width="${size}" height="${size}" rx="${14 * s}" fill="${COLORS.bg}"/>` +
      `<g transform="translate(${11 * s} ${12 * s}) scale(${0.27 * s})"><path d="${GLYPHS.S}" fill="none" stroke="${COLORS.fg}" stroke-width="30" stroke-linecap="round" stroke-linejoin="round"/></g>` +
      `<rect x="${46 * s}" y="${41 * s}" width="${8 * s}" height="${8 * s}" rx="${1.5 * s}" fill="${COLORS.accent}"/>`,
  )
}
