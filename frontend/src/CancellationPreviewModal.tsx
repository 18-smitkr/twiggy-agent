import { useEffect, useRef, useState } from 'react'
import { ArrowRight, CheckCircle2, ChefHat, X } from 'lucide-react'
import { post, type CancellationPreview, type Order } from './api'
import { claimRequest, previewIsExpired, releaseRequest } from './checkoutFlow.js'

const money = (value?: string | null) => value == null
  ? '—'
  : `₹${Number(value).toLocaleString('en-IN', { minimumFractionDigits: 0, maximumFractionDigits: 2 })}`

const errorText = (error: unknown) => error instanceof Error
  ? error.message
  : 'Something went wrong. Please try again.'

export function CancellationPreviewModal({ preview, conversationId, onClose, onSuccess, onError }: {
  preview: CancellationPreview
  conversationId: number | null
  onClose: () => void
  onSuccess: (order: Order) => void | Promise<void>
  onError: (message: string) => void
}) {
  const [confirmed, setConfirmed] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [now, setNow] = useState(() => Date.now())
  const requestInFlight = useRef(false)
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [])
  const expired = previewIsExpired(preview.expires_at, now)

  async function confirmCancellation() {
    if (!confirmed || !conversationId || busy || expired || !claimRequest(requestInFlight)) return
    setBusy(true)
    setError('')
    try {
      const response = await post<{order: Order}>(`/conversations/${conversationId}/pending-actions/${preview.pending_action_id}/confirm-via-mcp/`)
      if (response.order?.status !== 'CANCELLED') throw new Error('The order was not cancelled. Refresh your orders to check its status.')
      await onSuccess(response.order)
    } catch (cause) {
      const message = errorText(cause)
      setError(message)
      onError(`${message} The order was not confirmed as cancelled.`)
    } finally {
      releaseRequest(requestInFlight)
      setBusy(false)
    }
  }

  const order = preview.order
  return <div className="modal-overlay"><div className="checkout-modal" role="dialog" aria-modal="true" aria-labelledby="cancellation-preview-title"><header className="modal-header"><div><span className="eyebrow">CHANGE OF PLANS?</span><h2 id="cancellation-preview-title">Cancellation preview</h2></div><button className="icon-btn" onClick={onClose} aria-label="Close cancellation preview" disabled={busy}><X /></button></header><div className="preview-ribbon"><CheckCircle2 size={16} /> Review before confirming</div><div className="preview-restaurant"><ChefHat size={17} /><strong>{order.restaurant_name}</strong></div><div className="preview-lines"><div><span>Order #{order.id}</span><strong>{order.status.replaceAll('_', ' ')}</strong></div><div><span>Order total</span><strong>{money(order.total)}</strong></div></div><p>This preview does not cancel your order. Confirm below only if you want to cancel it.</p><label className="approval-check final-check"><input type="checkbox" checked={confirmed} onChange={event => setConfirmed(event.target.checked)} /><span><strong>I confirm that I want to cancel this order</strong><small>This is a separate final confirmation.</small></span></label>{error && <p className="form-error" role="alert">{error}</p>}{expired && <p className="form-error" role="alert">This cancellation preview has expired. Ask Genie for a fresh preview.</p>}<div className="checkout-actions"><button className="soft-btn" onClick={onClose} disabled={busy}>Keep my order</button><button className="danger-btn" onClick={() => void confirmCancellation()} disabled={busy || expired || !confirmed || !conversationId}>{busy ? 'Confirming…' : 'Confirm cancellation'}<ArrowRight size={16} /></button></div><p className="preview-expiry">{expired ? 'Preview expired' : `Preview expires ${new Date(preview.expires_at).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}`}</p></div></div>
}
