import assert from 'node:assert/strict'
import test from 'node:test'
import {
  createOptimisticMessage,
  findPersistedOptimistic,
  markOptimisticUncertain,
  mergeChatMessages,
  reconcileSuccessfulMessage,
} from '../src/chatMessages.js'

const message = (id, content, role = 'user', createdAt = '2026-12-26T10:00:00.000Z') => ({
  id,
  role,
  content,
  created_at: createdAt,
})

test('optimistic messages appear before a delayed response with unique temporary IDs', () => {
  const first = createOptimisticMessage('Hello', 8, [], true)
  const repeated = createOptimisticMessage('Hello', 8, [], true)

  assert.ok(first.message.id < 0)
  assert.notEqual(first.message.id, repeated.message.id)
  assert.deepEqual(mergeChatMessages([], [first], 8), [first.message])
})

test('successful response replaces the temporary message and deduplicates server IDs', () => {
  const pending = createOptimisticMessage('Find lunch', 8, [], true)
  const userMessage = message(21, 'Find lunch')
  const assistantMessage = message(22, 'Here are a few options.', 'assistant')

  const reconciled = reconcileSuccessfulMessage(
    [pending.message, userMessage],
    pending.message.id,
    [userMessage, assistantMessage],
  )

  assert.deepEqual(reconciled, [userMessage, assistantMessage])
  assert.equal(reconciled.filter(item => item.id === 21).length, 1)
})

test('HTTP 503 leaves an uncertain message visible and reconciles it with history', () => {
  const pending = createOptimisticMessage('Track my order', 8, [], true)
  const uncertain = markOptimisticUncertain([pending], pending.message.id)[0]
  assert.equal(uncertain.status, 'uncertain')
  assert.deepEqual(mergeChatMessages([], [uncertain], 8), [pending.message])

  const persisted = message(31, 'Track my order')
  assert.equal(findPersistedOptimistic(uncertain, [persisted]), persisted)
  assert.deepEqual(mergeChatMessages([persisted], [uncertain], 8), [persisted])
})

test('pending messages stay scoped to their originating conversation', () => {
  const pending = createOptimisticMessage('Only in conversation eight', 8, [], true)

  assert.deepEqual(mergeChatMessages([], [pending], 9), [])
  assert.deepEqual(mergeChatMessages([], [pending], 8), [pending.message])
})

test('overlapping history refresh uses a new server ID to replace the matching optimistic message', () => {
  const earlier = message(40, 'Repeat this')
  const pending = createOptimisticMessage('Repeat this', 8, [earlier], true)
  const refreshed = [earlier, message(41, 'Repeat this')]

  assert.deepEqual(mergeChatMessages(refreshed, [pending], 8), refreshed)
})

test('history fetched before the baseline is known can reconcile only a newly timestamped server message', () => {
  const submittedAt = Date.parse('2026-12-26T10:00:00.000Z')
  const pending = createOptimisticMessage('Quick lunch', 8, [], false, submittedAt)
  const earlier = message(45, 'Quick lunch', 'user', '2026-12-26T09:59:00.000Z')
  const persisted = message(46, 'Quick lunch', 'user', '2026-12-26T10:00:01.000Z')

  assert.equal(findPersistedOptimistic(pending, [earlier]), null)
  assert.equal(findPersistedOptimistic(pending, [earlier, persisted]), persisted)
})

test('intentional repeated text is preserved when history contains only the earlier message', () => {
  const earlier = message(50, 'Same words twice')
  const pending = createOptimisticMessage('Same words twice', 8, [earlier], true)
  const visible = mergeChatMessages([earlier], [pending], 8)

  assert.deepEqual(visible, [earlier, pending.message])
  assert.notEqual(visible[0].id, visible[1].id)
})
