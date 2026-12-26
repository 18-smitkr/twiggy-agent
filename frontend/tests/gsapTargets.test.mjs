import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const appPath = join(dirname(fileURLToPath(import.meta.url)), '../src/App.tsx')
const app = readFileSync(appPath, 'utf8')

test('discover animation scopes cards and skips loading or empty results', () => {
  assert.match(app, /querySelectorAll<HTMLElement>\('\.restaurant-card, \.dish-card'\)/)
  assert.match(app, /if \(!cards\?\.length\) return/)
  assert.match(app, /dependencies: \[restaurants\.data, menu\.data, selected\], revertOnUpdate: true/)
  assert.doesNotMatch(app, /gsap\.fromTo\(['"]\.restaurant-card, \.dish-card['"]/ )
})

test('other GSAP animations guard mounted targets and keep reduced motion handling', () => {
  assert.match(app, /querySelector<HTMLElement>\('\.workspace-main'\)/)
  assert.match(app, /if \(!sidebar\.current \|\| window\.innerWidth > 700\) return/)
  assert.match(app, /const target = open \? panel\.current : null; if \(!target\) return/)
  assert.match(app, /const line = trackingData \? page\.current\?\.querySelector<HTMLElement>\('\.tracking-line'\) : null; if \(!line \|\| !trackingData\) return/)
  assert.match(app, /reduced-motion: reduce/)
  assert.match(app, /return \(\) => ctx\.revert\(\)/)
})
