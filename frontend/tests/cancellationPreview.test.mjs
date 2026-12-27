import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

test('chat stream completion opens a separate explicit cancellation preview', () => {
  const app = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8')
  const stream = readFileSync(new URL('../src/conversationStream.ts', import.meta.url), 'utf8')

  assert.match(stream, /cancellation_preview\?: CancellationPreview/)
  assert.match(app, /response\.cancellation_preview\) setCancellationPreview/)
  assert.match(app, /function CancellationPreviewModal/)
  assert.match(app, /confirm-via-mcp\/`\)/)
  assert.match(app, /I confirm that I want to cancel this order/)
  assert.match(app, /response\.order\?\.status !== 'CANCELLED'/)
  assert.match(app, /disabled=\{busy \|\| expired \|\| !confirmed \|\| !conversationId\}/)
})
