import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  consumeOrderStatusStream,
  isStatusTransition,
  OrderStatusStreamError,
  rememberStatusEvent,
  updateOrderStatus,
} from '../src/orderStatusStream.js'

const app = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '../src/App.tsx'), 'utf8')

test('authenticated status stream parses split SSE frames and sends reconnect cursor', async () => {
  const chunks = [
    'id: 12:2026-12-26T10:00:00+00:00\nevent: order_status\ndata: {"order_id":12,',
    '"status":"PREPARING","status_updated_at":"2026-12-26T10:00:00+00:00","conversation_id":7,"snapshot":false}\n\n',
  ]
  const fetchCalls = []
  const events = []
  const fetchImpl = async (url, options) => {
    fetchCalls.push({ url, options })
    const body = new ReadableStream({
      start(controller) {
        for (const chunk of chunks) controller.enqueue(new TextEncoder().encode(chunk))
        controller.close()
      },
    })
    return new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } })
  }

  await consumeOrderStatusStream({
    apiBase: 'https://twiggy.example.test',
    accessToken: 'synthetic-access-token',
    lastEventId: '11:2026-12-26T09:00:00+00:00',
    fetchImpl,
    onEvent: event => events.push(event),
  })

  assert.equal(fetchCalls[0].url, 'https://twiggy.example.test/api/orders/events/')
  assert.equal(fetchCalls[0].options.headers.get('Authorization'), 'Bearer synthetic-access-token')
  assert.equal(fetchCalls[0].options.headers.get('Last-Event-ID'), '11:2026-12-26T09:00:00+00:00')
  assert.equal(events.length, 1)
  assert.equal(events[0].data.status, 'PREPARING')
})

test('stream surfaces authentication and server errors for safe reconnect handling', async () => {
  await assert.rejects(
    consumeOrderStatusStream({ fetchImpl: async () => new Response(null, { status: 401 }), onEvent() {} }),
    error => error instanceof OrderStatusStreamError && error.status === 401,
  )
})

test('snapshot and repeated event IDs do not create duplicate status notifications', () => {
  const event = { status: 'ACCEPTED', snapshot: false }
  assert.equal(isStatusTransition('PLACED', event), true)
  assert.equal(isStatusTransition('ACCEPTED', event), false)
  assert.equal(isStatusTransition(undefined, { ...event, snapshot: true }), false)

  const seen = new Set()
  assert.equal(rememberStatusEvent(seen, '8:version-a'), true)
  assert.equal(rememberStatusEvent(seen, '8:version-a'), false)
})

test('status updates only modify the matching owned-order cache row', () => {
  const orders = [{ id: 8, status: 'PLACED' }, { id: 9, status: 'PREPARING' }]
  const changed = updateOrderStatus(orders, { order_id: 8, status: 'ACCEPTED' })
  assert.deepEqual(changed, [{ id: 8, status: 'ACCEPTED' }, { id: 9, status: 'PREPARING' }])
  assert.deepEqual(orders, [{ id: 8, status: 'PLACED' }, { id: 9, status: 'PREPARING' }])
})

test('workspace routes live status changes to My Orders and the linked Genie conversation', () => {
  assert.match(app, /consumeOrderStatusStream\(/)
  assert.match(app, /qc\.setQueryData<Order\[]>\(queryKeys\.orders/)
  assert.match(app, /liveOrderStatusNotices\.filter\(item => item\.conversationId === conversationId\)/)
  assert.match(app, /content: `Order #\$\{item\.orderId\} is now/)
  assert.match(app, /status: current\.status/)
})
