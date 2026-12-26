import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { consumeSseEvents, markProgressUncertain, mergeProgressEvent, normalizeProgress } from '../src/sseProgress.js'

test('SSE parser handles frames split across chunks and dispatches progress before completion', async () => {
  const chunks = [
    'event: progress\ndata: {"sequence":1,"action":"search_restaurants",',
    '"status":"started","label":"secret arguments should be ignored"}\n\n',
    'event: complete\ndata: {"assistant_message":{"content":"Done"}}\n\n',
  ]
  let index = 0
  const body = new ReadableStream({
    pull(controller) {
      if (index >= chunks.length) return controller.close()
      controller.enqueue(new TextEncoder().encode(chunks[index++]))
    },
  })
  const events = []
  await consumeSseEvents(new Response(body), event => events.push(event))
  assert.deepEqual(events.map(item => item.event), ['progress', 'complete'])
  assert.equal(JSON.parse(events[0].data).label, 'secret arguments should be ignored')
})

test('progress labels come from a safe allowlist and ignore arbitrary server text', () => {
  assert.deepEqual(
    normalizeProgress({
      sequence: 1,
      action: 'get_menu',
      status: 'started',
      label: 'dish arg private token',
    }),
    {
      sequence: 1,
      action: 'get_menu',
      label: 'Checking menu availability and dietary restrictions',
      status: 'started',
    },
  )
  assert.equal(normalizeProgress({ sequence: 1, action: 'unknown_tool', status: 'started' }), null)
  assert.equal(normalizeProgress({ sequence: 0, action: 'view_cart', status: 'completed' }), null)
})

test('progress replaces matching starts and ignores duplicate sequence IDs', () => {
  let events = mergeProgressEvent([], { sequence: 1, action: 'get_menu', status: 'started' })
  events = mergeProgressEvent(events, { sequence: 2, action: 'get_menu', status: 'completed' })
  events = mergeProgressEvent(events, { sequence: 2, action: 'get_menu', status: 'failed' })
  assert.equal(events.length, 1)
  assert.equal(events[0].status, 'completed')
})

test('disconnect marks unfinished activity as uncertain without inventing completion', () => {
  const events = markProgressUncertain([
    { sequence: 1, action: 'search_restaurants', label: 'Searching restaurants', status: 'started' },
  ])
  assert.equal(events[0].status, 'uncertain')
})

test('tool traces are displayed as a distinct section below chat messages', () => {
  const app = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8')
  assert.match(app, /className="tool-trace" aria-label="Genie activity"/)
  assert.match(app, /postConversationMessageStream\(/)
  assert.match(app, /markProgressUncertain\(/)
})
