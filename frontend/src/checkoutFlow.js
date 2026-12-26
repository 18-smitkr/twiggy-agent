export function checkoutAction({
  conversationId,
  approved,
  highValue,
  approvalRecorded,
  confirmed,
}) {
  if (!conversationId || !approved) return null
  if (highValue && !approvalRecorded) return 'approve'
  return confirmed ? 'confirm' : null
}

export function approvalEndpoint(conversationId, pendingActionId) {
  return `/conversations/${conversationId}/pending-actions/${pendingActionId}/approve-high-value/`
}

export async function requestHighValueApproval(postRequest, conversationId, pendingActionId) {
  const approval = await postRequest(approvalEndpoint(conversationId, pendingActionId))
  if (
    approval?.pending_action_id !== pendingActionId ||
    approval?.status !== 'AWAITING_CONFIRMATION' ||
    !approval?.expires_at
  ) {
    throw new Error('The high-value approval could not be verified. Refresh the order preview.')
  }
  return approval
}

export function previewIsExpired(expiresAt, now = Date.now()) {
  const expiry = Date.parse(expiresAt)
  return !Number.isFinite(expiry) || expiry <= now
}

export function claimRequest(lock) {
  if (!lock || lock.current) return false
  lock.current = true
  return true
}

export function releaseRequest(lock) {
  if (lock) lock.current = false
}
