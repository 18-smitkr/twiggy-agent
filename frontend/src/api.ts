export const API_BASE = (import.meta.env.VITE_API_BASE_URL ?? '').replace(/\/$/, '')
const accessKey = 'twiggy.access'
const refreshKey = 'twiggy.refresh'

export const tokens = {
  access: () => localStorage.getItem(accessKey),
  refresh: () => localStorage.getItem(refreshKey),
  save: (access: string, refresh?: string) => { localStorage.setItem(accessKey, access); if (refresh) localStorage.setItem(refreshKey, refresh) },
  clear: () => { localStorage.removeItem(accessKey); localStorage.removeItem(refreshKey) },
}

export class ApiError extends Error {
  status: number
  body: unknown
  constructor(status: number, body: unknown) { super(typeof body === 'object' && body && 'detail' in body ? String((body as {detail: unknown}).detail) : `Request failed (${status})`); this.status = status; this.body = body }
}

export async function refreshAccess(): Promise<boolean> {
  const refresh = tokens.refresh()
  if (!refresh) return false
  try {
    const response = await fetch(`${API_BASE}/api/auth/refresh/`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ refresh }) })
    if (!response.ok) return false
    const data = await response.json() as { access: string; refresh?: string }
    tokens.save(data.access, data.refresh)
    return true
  } catch { return false }
}

export async function api<T>(path: string, options: RequestInit = {}, retry = true): Promise<T> {
  const headers = new Headers(options.headers)
  if (!(options.body instanceof FormData)) headers.set('Content-Type', 'application/json')
  const access = tokens.access()
  if (access) headers.set('Authorization', `Bearer ${access}`)
  const response = await fetch(`${API_BASE}/api${path}`, { ...options, headers })
  if (response.status === 401 && retry) {
    if (await refreshAccess()) return api<T>(path, options, false)
    tokens.clear()
    window.dispatchEvent(new Event('twiggy:auth-expired'))
  }
  if (response.status === 204) return undefined as T
  const body = await response.json().catch(() => null)
  if (!response.ok) throw new ApiError(response.status, body)
  return body as T
}

export const post = <T>(path: string, body: unknown = {}) => api<T>(path, { method: 'POST', body: JSON.stringify(body) })
export const patch = <T>(path: string, body: unknown) => api<T>(path, { method: 'PATCH', body: JSON.stringify(body) })
export const del = <T>(path: string) => api<T>(path, { method: 'DELETE' })

export type Profile = { username: string; email: string; first_name: string; last_name: string; phone_number: string; address: string; city: string; diet: string; allergens: string[]; budget: string; delivery_latitude: string | null; delivery_longitude: string | null }
export type Conversation = { id: number; title: string; created_at: string; updated_at: string; is_archived: boolean }
export type Message = { id: number; role: 'user' | 'assistant'; content: string; created_at: string; tool_trace?: { action: string; label: string; status: 'started' | 'completed' | 'failed' }[] }
export type Restaurant = { id: number; external_id: string; name: string; cuisine: string; city: string; rating: string; is_open: boolean; available_dish_count: number; min_available_price: string | null; estimated_delivery_minutes: number | null }
export type Dish = { id: number; external_id: string; restaurant: string | number; name: string; description: string; cuisine: string; is_veg: boolean; contains_egg: boolean; is_jain_friendly: boolean; spice_level: string; allergens: string[]; allergens_known: boolean; price: string; prep_time_minutes: number; rating: string; is_available: boolean }
export type Cart = { id: number | null; restaurant: number | null; restaurant_name: string | null; items: {id: number; dish: {id: number; external_id: string; name: string; price: string; is_available: boolean}; quantity: number; subtotal: string}[]; subtotal: string; total_item_count: number }
export type Order = { id: number; restaurant_name: string; status: string; subtotal: string; delivery_fee: string; total: string; delivery_address: string; estimated_delivery_minutes: number | null; items: {dish_name_snapshot: string; unit_price_snapshot: string; quantity: number; line_total: string}[]; created_at: string }
export type CancellationPreview = { pending_action_id: number; status: string; expires_at: string; order: Order }
export type Preview = { pending_action_id: number; status: string; expires_at: string; order_preview: { restaurant?: { id: number; external_id: string; name: string }; items?: {dish_name?: string; name?: string; quantity: number; unit_price?: string; price?: string; line_total?: string}[]; subtotal: string; delivery_fee: string; total: string; delivery_address?: string; estimated_delivery_minutes?: number } }
