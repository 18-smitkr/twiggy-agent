export class OrderStatusStreamError extends Error {
  constructor(status) {
    super(`Order status stream returned HTTP ${status}`)
    this.name = 'OrderStatusStreamError'
    this.status = status
  }
}

export function rememberStatusEvent(seenIds, eventId, limit = 256) {
  if (!eventId || seenIds.has(eventId)) return false
  seenIds.add(eventId)
  if (seenIds.size > limit) seenIds.delete(seenIds.values().next().value)
  return true
}

export function isStatusTransition(previousStatus, event) {
  return Boolean(
    event
    && previousStatus
    && previousStatus !== event.status,
  )
}

export function updateOrderStatus(orders, event) {
  if (!Array.isArray(orders)) return orders
  return orders.map(order => order.id === event.order_id
    ? { ...order, status: event.status }
    : order)
}

export async function consumeOrderStatusStream({
  apiBase = '',
  accessToken,
  lastEventId = '',
  signal,
  onEvent,
  fetchImpl = fetch,
}) {
  const headers = new Headers({ Accept: 'text/event-stream' })
  if (accessToken) headers.set('Authorization', `Bearer ${accessToken}`)
  if (lastEventId) headers.set('Last-Event-ID', lastEventId)
  const response = await fetchImpl(`${apiBase}/api/orders/events/`, {
    method: 'GET',
    headers,
    cache: 'no-store',
    signal,
  })
  if (!response.ok) throw new OrderStatusStreamError(response.status)
  if (!response.body?.getReader) throw new Error('Streaming responses are unavailable in this browser.')

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let eventId = ''
  let eventType = 'message'
  let data = []

  function dispatch() {
    if (data.length) {
      onEvent({ id: eventId, type: eventType, data: JSON.parse(data.join('\n')) })
    }
    eventType = 'message'
    data = []
  }

  function processLine(rawLine) {
    const line = rawLine.endsWith('\r') ? rawLine.slice(0, -1) : rawLine
    if (!line) {
      dispatch()
      return
    }
    if (line.startsWith(':')) return
    const separator = line.indexOf(':')
    const field = separator < 0 ? line : line.slice(0, separator)
    const value = separator < 0 ? '' : line.slice(separator + 1).replace(/^ /, '')
    if (field === 'id' && !value.includes('\0')) eventId = value
    else if (field === 'event') eventType = value || 'message'
    else if (field === 'data') data.push(value)
  }

  while (true) {
    const { value, done } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    let newline
    while ((newline = buffer.indexOf('\n')) >= 0) {
      const line = buffer.slice(0, newline)
      buffer = buffer.slice(newline + 1)
      processLine(line)
    }
  }
  buffer += decoder.decode()
  if (buffer) processLine(buffer)
  dispatch()
}
