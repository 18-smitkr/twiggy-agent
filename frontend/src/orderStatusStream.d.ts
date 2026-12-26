export type OrderStatusEvent = {
  order_id: number
  status: string
  status_updated_at: string
  conversation_id: number | null
  snapshot: boolean
}

export type ParsedOrderStatusEvent = {
  id: string
  type: string
  data: OrderStatusEvent
}

export class OrderStatusStreamError extends Error {
  status: number
  constructor(status: number)
}

export function rememberStatusEvent(seenIds: Set<string>, eventId: string, limit?: number): boolean
export function isStatusTransition(previousStatus: string | undefined, event: Pick<OrderStatusEvent, 'status' | 'snapshot'>): boolean
export function updateOrderStatus<T extends { id: number; status: string }>(orders: T[] | undefined, event: OrderStatusEvent): T[] | undefined
export function consumeOrderStatusStream(options: {
  apiBase?: string
  accessToken?: string | null
  lastEventId?: string
  signal?: AbortSignal
  onEvent: (event: ParsedOrderStatusEvent) => void
  fetchImpl?: typeof fetch
}): Promise<void>
