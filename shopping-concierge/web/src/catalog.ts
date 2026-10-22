/**
 * How a product looks, derived from what the catalogue says it is.
 *
 * The categories and attribute keys mirror `data/categories.json` on the server. Nothing
 * here decides anything about a product; it only chooses a glyph and phrases the specs
 * the shopper is most likely to compare. An unknown category or key degrades to a
 * generic bag and plain `key value` chips rather than to nothing.
 */

import type { IconName } from './components/Icon'
import { humanise } from './format'

type Attrs = Record<string, string | number | boolean>
type Rule = (a: Attrs) => string | null

const GLYPH: Record<string, IconName> = {
  laptops: 'laptop',
  monitors: 'monitor',
  headphones: 'headphones',
  'coffee-machines': 'coffee',
  'running-shoes': 'shoe',
  backpacks: 'backpack',
  smartwatches: 'watch',
  cameras: 'camera',
}

function key(category: string | undefined): string {
  return (category ?? '').toLowerCase().trim().replace(/[\s_]+/g, '-')
}

export function categoryGlyph(category: string | undefined): IconName {
  return GLYPH[key(category)] ?? 'bag'
}

/** The tint class for a category's glyph tile. */
export function categoryTone(category: string | undefined): string {
  const k = key(category)
  return GLYPH[k] ? `cat-${k}` : 'cat-other'
}

const num = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null)
const yes = (v: unknown): boolean => v === true
const word = (v: unknown): string | null => (typeof v === 'string' && v && v !== 'none' ? v : null)
const cap = (s: string | null): string | null => (s ? s.charAt(0).toUpperCase() + s.slice(1) : null)
const unit = (v: unknown, suffix: string): string | null => (num(v) === null ? null : `${v}${suffix}`)

/** Per category, the specs in the order a shopper weighs them. */
const SPECS: Record<string, Rule[]> = {
  laptops: [
    (a) => (yes(a.discrete_gpu) ? 'Dedicated GPU' : null),
    (a) => unit(a.ram_gb, ' GB RAM'),
    (a) => unit(a.storage_gb, ' GB storage'),
    (a) => unit(a.screen_inches, ' in screen'),
  ],
  monitors: [
    (a) => unit(a.size_inches, ' in'),
    (a) => word(a.resolution)?.replace('x', ' × ') ?? null,
    (a) => (num(a.usb_c_power_w) ? `${a.usb_c_power_w} W USB-C` : null),
    (a) => unit(a.refresh_hz, ' Hz'),
  ],
  headphones: [
    (a) => (yes(a.noise_cancelling) ? 'Noise cancelling' : null),
    (a) => unit(a.battery_hours, ' h battery'),
    (a) => word(a.water_resistance),
    (a) => (yes(a.multipoint_bluetooth) ? 'Multipoint' : null),
  ],
  'coffee-machines': [
    (a) => (yes(a.built_in_grinder) ? 'Built-in grinder' : null),
    (a) => cap(word(a.milk_system)),
    (a) => unit(a.footprint_cm, ' cm wide'),
    (a) => unit(a.pressure_bar, ' bar'),
  ],
  'running-shoes': [
    (a) => (yes(a.carbon_plate) ? 'Carbon plate' : null),
    (a) => (word(a.cushioning) ? `${cap(word(a.cushioning))} cushioning` : null),
    (a) => unit(a.drop_mm, ' mm drop'),
    (a) => unit(a.weight_g, ' g'),
  ],
  backpacks: [
    (a) => unit(a.capacity_litres, ' L'),
    (a) => (num(a.laptop_inches) === null ? null : `Fits ${a.laptop_inches} in laptop`),
    (a) => (yes(a.waterproof) ? 'Waterproof' : null),
    (a) => (yes(a.carry_on_compliant) ? 'Carry-on size' : null),
  ],
  smartwatches: [
    (a) => unit(a.battery_days, '-day battery'),
    (a) => (word(a.gps) ? `${cap(word(a.gps))} GPS` : null),
    (a) => (yes(a.ecg) ? 'ECG' : null),
    (a) => word(a.water_resistance),
  ],
  cameras: [
    (a) => cap(word(a.sensor)),
    (a) => unit(a.megapixels, ' MP'),
    (a) => (word(a.video_max) ? `${a.video_max} video` : null),
    (a) => (yes(a.ibis) ? 'In-body stabilisation' : null),
  ],
}

/** Up to `max` short spec chips for a product. */
export function specChips(category: string | undefined, attributes: Attrs | undefined, max = 3): string[] {
  if (!attributes) return []
  const out: string[] = []
  const rules = SPECS[key(category)]
  if (rules) {
    for (const rule of rules) {
      const chip = rule(attributes)
      if (chip) out.push(chip)
      if (out.length >= max) break
    }
    return out
  }
  for (const [k, v] of Object.entries(attributes)) {
    if (v === true) out.push(humanise(k))
    else if (num(v) !== null || word(v)) out.push(`${humanise(k)} ${v}`)
    if (out.length >= max) break
  }
  return out
}

/**
 * A glyph for a suggested opener, from whichever product word it mentions first.
 *
 * First, not most specific: "a monitor I can dock a laptop to" is about a monitor, and
 * checking `laptop` before `monitor` would draw the wrong thing.
 */
export function starterGlyph(text: string): IconName {
  const t = text.toLowerCase()
  if (/\b(remember|forget|prefer|only buy)\b/.test(t)) return 'heart'
  const candidates: Array<[RegExp, IconName]> = [
    [/laptop|notebook/, 'laptop'],
    [/monitor|display/, 'monitor'],
    [/coffee|espresso|cappuccino|latte/, 'coffee'],
    [/headphone|earbud/, 'headphones'],
    [/shoe|trainer|running/, 'shoe'],
    [/backpack|rucksack/, 'backpack'],
    [/watch/, 'watch'],
    [/camera/, 'camera'],
  ]
  let best: IconName = 'search'
  let at = Number.POSITIVE_INFINITY
  for (const [pattern, glyph] of candidates) {
    const i = t.search(pattern)
    if (i >= 0 && i < at) {
      at = i
      best = glyph
    }
  }
  return best
}
