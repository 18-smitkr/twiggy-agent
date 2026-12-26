import assert from 'node:assert/strict'
import test from 'node:test'
import {
  checkoutAction,
  claimRequest,
  previewIsExpired,
  releaseRequest,
  requestHighValueApproval,
} from '../src/checkoutFlow.js'

const syntheticHighValuePreview = {
  pending_action_id: 42,
  status: 'AWAITING_HIGH_VALUE_APPROVAL',
  expires_at: '2027-01-01T00:10:00Z',
  order_preview: { total: '2045.00' },
}

test('checked high-value approval requests approval before final confirmation', () => {
  assert.equal(syntheticHighValuePreview.order_preview.total, '2045.00')
  assert.equal(checkoutAction({
    conversationId: 12,
    approved: true,
    highValue: true,
    approvalRecorded: false,
    confirmed: false,
  }), 'approve')
})

test('successful approval still requires a separate final confirmation', () => {
  const afterApproval = {
    conversationId: 12,
    approved: true,
    highValue: false,
    approvalRecorded: true,
    confirmed: false,
  }
  assert.equal(checkoutAction(afterApproval), null)
  assert.equal(checkoutAction({ ...afterApproval, confirmed: true }), 'confirm')
})

test('approval request uses the conversation and preview pending action IDs', async () => {
  const calls = []
  const approval = await requestHighValueApproval(async path => {
    calls.push(path)
    return {
      pending_action_id: syntheticHighValuePreview.pending_action_id,
      status: 'AWAITING_CONFIRMATION',
      high_value_approved_at: '2026-12-26T10:00:00Z',
      expires_at: syntheticHighValuePreview.expires_at,
    }
  }, 12, syntheticHighValuePreview.pending_action_id)

  assert.deepEqual(calls, ['/conversations/12/pending-actions/42/approve-high-value/'])
  assert.equal(approval.status, 'AWAITING_CONFIRMATION')
})

test('approval response for a different or stale action is rejected', async () => {
  await assert.rejects(
    requestHighValueApproval(async () => ({
      pending_action_id: 99,
      status: 'AWAITING_CONFIRMATION',
      expires_at: syntheticHighValuePreview.expires_at,
    }), 12, syntheticHighValuePreview.pending_action_id),
    /could not be verified/,
  )
})

test('expired and malformed previews are visibly considered expired', () => {
  const now = Date.parse('2026-12-26T10:00:00Z')
  assert.equal(previewIsExpired('2026-12-26T09:59:59Z', now), true)
  assert.equal(previewIsExpired('2026-12-26T10:00:01Z', now), false)
  assert.equal(previewIsExpired('not-a-date', now), true)
})

test('an in-flight approval or confirmation cannot be started twice', () => {
  const lock = { current: false }
  assert.equal(claimRequest(lock), true)
  assert.equal(claimRequest(lock), false)
  releaseRequest(lock)
  assert.equal(claimRequest(lock), true)
})
