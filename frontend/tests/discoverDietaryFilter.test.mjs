import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { defaultDietaryFilter, dietaryFilterOptions, isDietaryFilterAllowed } from '../src/dietaryFilter.js'

const testDirectory = dirname(fileURLToPath(import.meta.url))
const app = readFileSync(join(testDirectory, '../src/App.tsx'), 'utf8')

test('Discover initializes its filter from the saved profile diet', () => {
  assert.equal(defaultDietaryFilter('veg'), 'veg')
  assert.equal(defaultDietaryFilter('nonveg'), 'nonveg')
  assert.equal(defaultDietaryFilter('eggetarian'), 'eggetarian')
  assert.equal(defaultDietaryFilter('jain'), 'jain')
  assert.equal(defaultDietaryFilter(undefined), 'all')
})

test('dietary menu offers all supported browse filters', () => {
  assert.deepEqual(dietaryFilterOptions.map(option => option.value), [
    'all', 'veg', 'nonveg', 'eggetarian', 'jain',
  ])
})

test('profile restrictions block broader filters and allow compatible narrowing', () => {
  assert.equal(isDietaryFilterAllowed('veg', 'nonveg'), false)
  assert.equal(isDietaryFilterAllowed('veg', 'eggetarian'), false)
  assert.equal(isDietaryFilterAllowed('veg', 'jain'), true)
  assert.equal(isDietaryFilterAllowed('jain', 'veg'), false)
  assert.equal(isDietaryFilterAllowed('eggetarian', 'veg'), true)
  assert.equal(isDietaryFilterAllowed('nonveg', 'jain'), true)
})

test('Discover uses the browse filter for both restaurant and menu queries without saving profile edits', () => {
  assert.match(app, /params\.set\('diet_filter', dietaryFilter\)/)
  assert.match(app, /menuParams = new URLSearchParams\(\{ diet_filter: dietaryFilter \}\)/)
  assert.match(app, /chooseDietaryFilter\(e\.target\.value\)/)
  assert.match(app, /Profile settings/)
  assert.match(app, /isDietaryFilterAllowed\(profile\.diet, value\)/)
})
