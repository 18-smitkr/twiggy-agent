export type CheckoutActionInput = {
  conversationId: number | null
  approved: boolean
  highValue: boolean
  approvalRecorded: boolean
  confirmed: boolean
}

export type ApprovalResponse = {
  pending_action_id: number
  status: 'AWAITING_CONFIRMATION'
  high_value_approved_at?: string | null
  expires_at: string
}

export function checkoutAction(input: CheckoutActionInput): 'approve' | 'confirm' | null
export function approvalEndpoint(conversationId: number, pendingActionId: number): string
export function requestHighValueApproval<T extends ApprovalResponse>(
  postRequest: (path: string) => Promise<T>,
  conversationId: number,
  pendingActionId: number,
): Promise<T>
export function previewIsExpired(expiresAt: string, now?: number): boolean
export function claimRequest(lock: { current: boolean }): boolean
export function releaseRequest(lock: { current: boolean }): void
