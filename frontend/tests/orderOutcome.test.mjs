import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  orderOutcomeText,
  shouldShowDeliveryEta,
  shouldShowDeliveryTimeline,
} from '../src/orderPresentation.js'

const app = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '../src/App.tsx'), 'utf8')

const order = {
  id: 42,
  restaurant_name: 'Synthetic Kitchen',
  status: 'CANCELLED',
  total: '90.00',
  estimated_delivery_minutes: 25,
}

test('placement and cancellation have separate confirmation copy', () => {
  const placed = orderOutcomeText('placed', { ...order, status: 'PLACED' })
  const cancelled = orderOutcomeText('cancelled', order)

  assert.match(placed.title, /Order placed/)
  assert.match(placed.message, /#42.*Synthetic Kitchen/)
  assert.equal(cancelled.title, 'Order cancelled.')
  assert.match(cancelled.message, /#42.*has been cancelled/)
  assert.doesNotMatch(cancelled.message, /delivery|on its way/i)
})

test('cancelled orders never show a delivery ETA or active timeline', () => {
  assert.equal(shouldShowDeliveryEta('placed', 'PLACED'), true)
  assert.equal(shouldShowDeliveryEta('cancelled', 'CANCELLED'), false)
  assert.equal(shouldShowDeliveryEta('placed', 'CANCELLED'), false)
  assert.equal(shouldShowDeliveryTimeline('PLACED', 'PLACED'), true)
  assert.equal(shouldShowDeliveryTimeline('CANCELLED', 'CANCELLED'), false)
  assert.equal(shouldShowDeliveryTimeline('PLACED', 'CANCELLED'), false)
})

test('only placement completion selects the placed outcome and cancellation clears old outcome state', () => {
  assert.match(app, /setOrderOutcome\(\{ kind: 'placed', order \}\)/)
  assert.match(app, /onCancellationSuccess=\{order => setOrderOutcome\(\{ kind: 'cancelled', order \}\)\}/)
  assert.match(app, /onCancellationStart=\{\(\) => setOrderOutcome\(null\)\}/)
  assert.match(app, /if \(r\.order\.status !== 'CANCELLED'\) throw new Error\(/)
  assert.doesNotMatch(app, /setSuccessOrder/)
  assert.match(app, /shouldShowDeliveryTimeline\(o\.status, trackingData\.status\)/)
})
