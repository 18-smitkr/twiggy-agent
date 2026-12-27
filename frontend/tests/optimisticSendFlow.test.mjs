import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const app = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '../src/App.tsx'), 'utf8')
const sendStart = app.indexOf('async function send(content?: string)')
const sendEnd = app.indexOf('  const starters =', sendStart)
const send = app.slice(sendStart, sendEnd)

test('chat optimistically renders and clears the captured draft before awaiting the API', () => {
  assert.notEqual(sendStart, -1)
  assert.ok(send.indexOf('if (!submitted || sending.current) return') < send.indexOf('setDraft(\'\')'))
  assert.ok(send.indexOf('setDraft(\'\')') < send.indexOf('await post<Conversation>'))
  assert.ok(send.indexOf('updateOptimisticMessages(current => [...current, optimistic])') < send.indexOf('await post<Conversation>'))
  assert.match(app, /busy && sendingConversationId === conversationId/)
})

test('chat reconciles server IDs, keeps uncertain text, and protects newer drafts', () => {
  assert.match(send, /reconcileSuccessfulMessage\(/)
  assert.match(send, /postConversationMessageStream\(/)
  assert.match(send, /crypto\.randomUUID\(\)/)
  assert.match(send, /markOptimisticUncertain\(/)
  assert.match(send, /invalidateQueries\(\{ queryKey: messageQueryKey\(id\), exact: true \}\)/)
  assert.match(send, /draftRevision\.current === submittedDraftRevision/)
  assert.match(send, /currentConversationId\.current === id/)
  assert.match(send, /if \(currentConversationId\.current === null\)/)
  assert.match(send, /if \(currentConversationId\.current === id && response\.pending_action_id/)
  assert.doesNotMatch(send, /catch[\s\S]*?void send\(/)
  assert.doesNotMatch(send, /post<.*messages\//)
  assert.match(app, /uncertainMessageIds\.has\(m\.id\)[\s\S]*?message-send-status/)
})

test('chat reconciles cart state after a possibly persisted tool action without resending', () => {
  assert.equal((send.match(/invalidateQueries\(\{ queryKey: queryKeys\.cart \}\)/g) ?? []).length, 2)
  assert.match(send, /const recovery = \/your message/)
  assert.doesNotMatch(send, /catch[\s\S]*?void send\(/)
  assert.match(send, /markOptimisticUncertain\(/)
})

test('history requests remain keyed to their own conversation', () => {
  assert.match(app, /queryKey: messageQueryKey\(conversationId\)/)
  assert.match(app, /displayMessages\.map\(message => message\.id\)/)
})
