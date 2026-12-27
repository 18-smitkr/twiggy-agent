import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

test('streamed cancellation preview reaches App and renders its real confirmation modal', async () => {
  const root = fileURLToPath(new URL('../', import.meta.url))
  const server = await createServer({
    root,
    server: { middlewareMode: true },
    appType: 'custom',
    logLevel: 'silent',
  })
  const originalFetch = globalThis.fetch
  const originalStorage = globalThis.localStorage
  const preview = {
    pending_action_id: 71,
    status: 'AWAITING_CONFIRMATION',
    expires_at: new Date(Date.now() + 60_000).toISOString(),
    order: {
      id: 6,
      restaurant_name: 'Chaat Hub 1',
      status: 'ACCEPTED',
      subtotal: '75.00',
      delivery_fee: '10.00',
      total: '85.00',
      delivery_address: 'Synthetic address',
      estimated_delivery_minutes: null,
      items: [],
      created_at: new Date().toISOString(),
    },
  }
  const completion = {
    user_message: { id: 10, role: 'user', content: 'Cancel order #6', created_at: new Date().toISOString() },
    assistant_message: { id: 11, role: 'assistant', content: 'Cancellation preview for order #6.', created_at: new Date().toISOString() },
    cancellation_preview: preview,
  }

  try {
    const streamModule = await server.ssrLoadModule('/src/conversationStream.ts')
    globalThis.localStorage = { getItem: () => 'synthetic-access', setItem() {}, removeItem() {} }
    globalThis.fetch = async () => new Response(
      `event: complete\ndata: ${JSON.stringify(completion)}\n\n`,
      { headers: { 'Content-Type': 'text/event-stream' } },
    )
    const parsed = await streamModule.postConversationMessageStream(9, 'Cancel order #6', 'synthetic-request', () => {})
    assert.deepEqual(parsed.cancellation_preview, preview)

    const modalModule = await server.ssrLoadModule('/src/CancellationPreviewModal.tsx')
    const markup = renderToStaticMarkup(createElement(modalModule.CancellationPreviewModal, {
      preview: parsed.cancellation_preview,
      conversationId: 9,
      onClose() {},
      onSuccess() {},
      onError() {},
    }))
    assert.match(markup, /role="dialog"/)
    assert.match(markup, /Cancellation preview/)
    assert.match(markup, /Chaat Hub 1/)
    assert.match(markup, /Order #6/)
    assert.match(markup, /I confirm that I want to cancel this order/)
    assert.match(markup, /Confirm cancellation/)
    assert.match(markup, /disabled=""/)

    const appSource = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8')
    assert.match(appSource, /response\.cancellation_preview\) setCancellationPreview/)
    assert.match(appSource, /cancellationPreview && <CancellationPreviewModal/)
  } finally {
    globalThis.fetch = originalFetch
    if (originalStorage === undefined) delete globalThis.localStorage
    else globalThis.localStorage = originalStorage
    await server.close()
  }
})
