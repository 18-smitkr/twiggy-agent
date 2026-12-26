const labels = {
  credential_exchange: 'Checking secure commerce access',
  tool_discovery: 'Preparing available commerce tools',
  search_restaurants: 'Searching restaurants',
  get_menu: 'Checking menu availability and dietary restrictions',
  view_cart: 'Checking your cart',
  add_to_cart: 'Updating your cart',
  preview_order: 'Preparing order preview',
  place_order: 'Placing confirmed order',
  track_order: 'Checking order status',
  cancel_order: 'Checking cancellation',
}

export function normalizeProgress(value) {
  if (!value || typeof value !== 'object') return null
  const label = labels[value.action]
  if (!label || !['started', 'completed', 'failed'].includes(value.status)) return null
  if (!Number.isSafeInteger(value.sequence) || value.sequence < 1) return null
  return { sequence: value.sequence, action: value.action, label, status: value.status }
}

export function mergeProgressEvent(current, event) {
  const normalized = normalizeProgress(event)
  if (!normalized || current.some(item => item.sequence === normalized.sequence)) return current
  const next = [...current]
  if (normalized.status !== 'started') {
    const pendingIndex = next.findLastIndex(item => item.action === normalized.action && item.status === 'started')
    if (pendingIndex >= 0) {
      next[pendingIndex] = normalized
      return next
    }
  }
  next.push(normalized)
  return next
}

export function markProgressUncertain(current) {
  return current.map(item => item.status === 'started' ? { ...item, status: 'uncertain' } : item)
}

export async function consumeSseEvents(response, onEvent) {
  if (!response.body) throw new Error('Streaming response body is unavailable.')
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let eventName = 'message'
  let data = []

  const dispatch = () => {
    if (data.length) onEvent({ event: eventName, data: data.join('\n') })
    eventName = 'message'
    data = []
  }
  const line = value => {
    if (value === '') return dispatch()
    if (value.startsWith(':')) return
    const colon = value.indexOf(':')
    const field = colon < 0 ? value : value.slice(0, colon)
    const fieldValue = colon < 0 ? '' : value.slice(colon + 1).replace(/^ /, '')
    if (field === 'event') eventName = fieldValue
    if (field === 'data') data.push(fieldValue)
  }

  while (true) {
    const { value, done } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    let newline
    while ((newline = buffer.indexOf('\n')) >= 0) {
      let current = buffer.slice(0, newline)
      buffer = buffer.slice(newline + 1)
      if (current.endsWith('\r')) current = current.slice(0, -1)
      line(current)
    }
  }
  buffer += decoder.decode()
  if (buffer) line(buffer.endsWith('\r') ? buffer.slice(0, -1) : buffer)
  dispatch()
}
