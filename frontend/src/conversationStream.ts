import { API_BASE, refreshAccess, tokens } from './api'
import { consumeSseEvents, normalizeProgress, type ToolProgress } from './sseProgress.js'
import type { CancellationPreview, Message, Preview } from './api'

export type StreamedMessageResponse = {
  user_message: Message
  assistant_message: Message
  pending_action_id?: number
  order_preview?: Preview['order_preview']
  status?: string
  expires_at?: string
  cancellation_preview?: CancellationPreview
}

export async function postConversationMessageStream(
  conversationId: number,
  content: string,
  requestId: string,
  onProgress: (event: ToolProgress) => void,
): Promise<StreamedMessageResponse> {
  let response: Response | undefined
  for (let attempt = 0; attempt < 2; attempt += 1) {
    const access = tokens.access()
    const headers = new Headers({ 'Content-Type': 'application/json' })
    if (access) headers.set('Authorization', `Bearer ${access}`)
    response = await fetch(
      `${API_BASE}/api/conversations/${conversationId}/messages/stream/`,
      {
        method: 'POST',
        headers,
        body: JSON.stringify({ content, request_id: requestId }),
      },
    )
    if (response.status !== 401 || attempt === 1) break
    if (!(await refreshAccess())) {
      tokens.clear()
      window.dispatchEvent(new Event('twiggy:auth-expired'))
      break
    }
  }
  if (!response) throw new Error('The streaming request did not start.')
  if (!response.ok) {
    const body = await response.json().catch(() => null) as { detail?: unknown } | null
    throw new Error(typeof body?.detail === 'string' ? body.detail : `Request failed (${response.status})`)
  }

  let completed: StreamedMessageResponse | null = null
  let streamError: string | null = null
  await consumeSseEvents(response, event => {
    if (event.event === 'progress') {
      let parsed: unknown
      try { parsed = JSON.parse(event.data) } catch { return }
      const safe = normalizeProgress(parsed)
      if (safe) onProgress(safe)
    } else if (event.event === 'complete') {
      try { completed = JSON.parse(event.data) as StreamedMessageResponse } catch { streamError = 'The assistant returned an invalid completion event.' }
    } else if (event.event === 'error') {
      try {
        const parsed = JSON.parse(event.data) as { body?: { detail?: unknown } }
        streamError = typeof parsed.body?.detail === 'string' ? parsed.body.detail : 'The assistant could not complete this request.'
      } catch {
        streamError = 'The assistant could not complete this request.'
      }
    }
  })
  if (streamError) throw new Error(streamError)
  if (!completed) throw new Error('The connection ended before Genie completed. Your message may have been saved; check history before retrying.')
  return completed
}
