import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { Link, Navigate, Route, Routes, useNavigate } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useGSAP } from '@gsap/react'
import gsap from 'gsap'
import { ArrowLeft, ArrowRight, Check, CheckCircle2, ChefHat, ChevronDown, CircleHelp, Clock3, Compass, LogOut, MapPin, Menu, MessageCircle, Minus, Plus, Send, Settings2, ShoppingBag, Sparkles, UtensilsCrossed, X } from 'lucide-react'
import { API_BASE, api, post, patch, del, refreshAccess, tokens, type CancellationPreview, type Cart, type Conversation, type Dish, type Message, type Order, type Preview, type Profile, type Restaurant } from './api'
import { SafeMarkdown } from './SafeMarkdown'
import { cartReviewState } from './cartReview.js'
import { checkoutAction, claimRequest, previewIsExpired, releaseRequest, requestHighValueApproval } from './checkoutFlow.js'
import type { ApprovalResponse } from './checkoutFlow.js'
import { registrationErrors } from './authErrors.js'
import { defaultDietaryFilter, dietaryFilterOptions, isDietaryFilterAllowed } from './dietaryFilter.js'
import { consumeOrderStatusStream, isStatusTransition, rememberStatusEvent, updateOrderStatus, type OrderStatusEvent } from './orderStatusStream.js'
import { createOptimisticMessage, findPersistedOptimistic, markOptimisticUncertain, mergeChatMessages, moveOptimisticMessage, reconcileMessages, reconcileSuccessfulMessage, removeOptimisticMessage } from './chatMessages.js'
import type { OptimisticMessage } from './chatMessages.js'
import { postConversationMessageStream } from './conversationStream'
import { markProgressUncertain, mergeProgressEvent, type ToolProgress } from './sseProgress.js'
import { orderOutcomeText, shouldShowDeliveryEta, shouldShowDeliveryTimeline } from './orderPresentation.js'
import { DELIVERY_ADDRESS_REQUIRED_MESSAGE, isDeliveryAddressMissing, isMissingDeliveryAddressNotice } from './deliveryAddress.js'

const money = (v?: string | null) => v == null ? '—' : `₹${Number(v).toLocaleString('en-IN', { minimumFractionDigits: 0, maximumFractionDigits: 2 })}`
const errorText = (e: unknown) => e instanceof Error ? e.message : 'Something went wrong. Please try again.'
const queryKeys = { profile: ['profile'], cart: ['cart'], conversations: ['conversations'], orders: ['orders'], restaurants: ['restaurants'] }
const messageQueryKey = (id: number | null) => ['conversation-messages', id] as const
const EMPTY_MESSAGES: Message[] = []
type LiveOrderStatusNotice = { eventId: string; conversationId: number; orderId: number; status: string; createdAt: number }

export default function App() {
  const [authed, setAuthed] = useState(Boolean(tokens.access() || tokens.refresh()))
  const [mobileMenu, setMobileMenu] = useState(false)
  const queryClient = useQueryClient()
  const handleLogout = useCallback(() => { tokens.clear(); setAuthed(false); queryClient.clear() }, [queryClient])
  useEffect(() => { window.addEventListener('twiggy:auth-expired', handleLogout); return () => window.removeEventListener('twiggy:auth-expired', handleLogout) }, [handleLogout])
  return <Routes><Route path="/login" element={authed ? <Navigate to="/" replace /> : <AuthPage onAuth={() => setAuthed(true)} />} /><Route path="/register" element={authed ? <Navigate to="/" replace /> : <AuthPage register onAuth={() => setAuthed(true)} />} /><Route path="*" element={authed ? <Workspace onLogout={handleLogout} mobileMenu={mobileMenu} setMobileMenu={setMobileMenu} /> : <Navigate to="/login" replace />} /></Routes>
}

function AuthPage({ register = false, onAuth }: { register?: boolean; onAuth: () => void }) {
  const [error, setError] = useState('')
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState(false)
  const navigate = useNavigate()
  function clearFieldError(field: string) {
    setFieldErrors(current => {
      if (!current[field]) return current
      const next = { ...current }
      delete next[field]
      return next
    })
  }
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault(); setError(''); setFieldErrors({}); setBusy(true)
    const data = Object.fromEntries(new FormData(e.currentTarget).entries()) as Record<string, string>
    try {
      if (register) await post('/auth/register/', { ...data, diet: data.diet || 'veg', allergens: [] })
      const result = await post<{access: string; refresh: string}>('/auth/login/', { username: data.username, password: data.password })
      tokens.save(result.access, result.refresh); onAuth(); navigate('/', { replace: true })
    } catch (err) {
      if (register) {
        const validation = registrationErrors(err)
        setFieldErrors(validation.fieldErrors)
        setError(validation.formError)
      } else setError(errorText(err))
    } finally { setBusy(false) }
  }
  return <main className="auth-shell"><div className="auth-art"><Link to="/login" className="brand"><span className="brand-mark"><Sparkles size={21} /></span><span>twiggy<span className="brand-light"> genie</span></span></Link><div className="auth-copy"><span className="eyebrow light">A LITTLE MAGIC, EVERY MEAL</span><h1>Good food<br />finds its way<br /><em>to you.</em></h1><p>Tell us what you’re craving. We’ll take it from there.</p><div className="art-orbit"><span>✳</span><div className="orb orb-one">🥗</div><div className="orb orb-two">🍜</div><div className="orb orb-three">🥟</div></div></div><span className="art-caption">Thoughtful picks, made just for you.</span></div><div className="auth-form-side"><div className="auth-form-wrap"><span className="eyebrow">YOUR TABLE IS WAITING</span><h2>{register ? 'Let’s get to know you.' : 'Welcome back.'}</h2><p className="muted">{register ? 'Create an account to start discovering.' : 'Sign in and let’s find something lovely.'}</p><form onSubmit={submit} className="form-stack">{register && <><label>Your name<input name="first_name" autoComplete="given-name" placeholder="First name" aria-invalid={Boolean(fieldErrors.first_name)} aria-describedby={fieldErrors.first_name ? "register-first_name-error" : undefined} onChange={() => clearFieldError("first_name")} />{fieldErrors.first_name && <small id="register-first_name-error" className="field-error" role="alert">{fieldErrors.first_name}</small>}</label><label>Email<input name="email" type="email" required autoComplete="email" placeholder="you@example.com" aria-invalid={Boolean(fieldErrors.email)} aria-describedby={fieldErrors.email ? "register-email-error" : undefined} onChange={() => clearFieldError("email")} />{fieldErrors.email && <small id="register-email-error" className="field-error" role="alert">{fieldErrors.email}</small>}</label><label>City<input name="city" placeholder="Where are you ordering?" aria-invalid={Boolean(fieldErrors.city)} aria-describedby={fieldErrors.city ? "register-city-error" : undefined} onChange={() => clearFieldError("city")} />{fieldErrors.city && <small id="register-city-error" className="field-error" role="alert">{fieldErrors.city}</small>}</label></>}<label>Username<input name="username" required autoComplete="username" placeholder="Your username" aria-invalid={Boolean(fieldErrors.username)} aria-describedby={fieldErrors.username ? "register-username-error" : undefined} onChange={() => clearFieldError("username")} />{fieldErrors.username && <small id="register-username-error" className="field-error" role="alert">{fieldErrors.username}</small>}</label><label>Password<input name="password" type="password" required minLength={8} autoComplete={register ? 'new-password' : 'current-password'} placeholder="At least 8 characters" aria-invalid={Boolean(fieldErrors.password)} aria-describedby={fieldErrors.password ? "register-password-error" : undefined} onChange={() => clearFieldError("password")} />{fieldErrors.password && <small id="register-password-error" className="field-error" role="alert">{fieldErrors.password}</small>}</label>{register && <label>Dietary preference<select name="diet" defaultValue="veg" aria-invalid={Boolean(fieldErrors.diet)} aria-describedby={fieldErrors.diet ? "register-diet-error" : undefined} onChange={() => clearFieldError("diet")}><option value="veg">Vegetarian</option><option value="jain">Jain</option><option value="eggetarian">Eggetarian</option><option value="nonveg">Non-vegetarian</option></select>{fieldErrors.diet && <small id="register-diet-error" className="field-error" role="alert">{fieldErrors.diet}</small>}</label>}{error && <p className="form-error" role="alert">{error}</p>}<button className="primary-btn wide" disabled={busy}>{busy ? 'One moment…' : register ? 'Create account' : 'Sign in'}<ArrowRight size={17} /></button></form><p className="auth-switch">{register ? 'Already have an account?' : 'New to Twiggy?'} <Link to={register ? '/login' : '/register'}>{register ? 'Sign in' : 'Create an account'}</Link></p><span className="secure-note"><CheckCircle2 size={14} /> Your details stay private and secure</span></div></div></main>
}

function Workspace({ onLogout, mobileMenu, setMobileMenu }: { onLogout: () => void; mobileMenu: boolean; setMobileMenu: (v: boolean) => void }) {
  const [section, setSection] = useState<'genie' | 'discover' | 'orders' | 'profile'>('genie')
  const [conversationId, setConversationId] = useState<number | null>(null)
  const [preview, setPreview] = useState<Preview | null>(null)
  const [cancellationPreview, setCancellationPreview] = useState<CancellationPreview | null>(null)
  const [orderOutcome, setOrderOutcome] = useState<{ kind: 'placed' | 'cancelled'; order: Order } | null>(null)
  const [notice, setNotice] = useState('')
  const [cartOpen, setCartOpen] = useState(false)
  const [liveOrderStatusNotices, setLiveOrderStatusNotices] = useState<LiveOrderStatusNotice[]>([])
  const page = useRef<HTMLDivElement>(null)
  const sidebar = useRef<HTMLElement>(null)
  const qc = useQueryClient()
  const profile = useQuery({ queryKey: queryKeys.profile, queryFn: () => api<Profile>('/profile/') })
  const cart = useQuery({ queryKey: queryKeys.cart, queryFn: () => api<Cart>('/cart/') })
  const conversations = useQuery({ queryKey: queryKeys.conversations, queryFn: () => api<Conversation[]>('/conversations/') })
  const orders = useQuery({ queryKey: queryKeys.orders, queryFn: () => api<Order[]>('/orders/') })
  const knownOrderStatuses = useRef(new Map<number, string>())
  const seenOrderStatusEvents = useRef(new Set<string>())
  const lastOrderStatusEventId = useRef('')
  useEffect(() => {
    for (const order of orders.data ?? []) knownOrderStatuses.current.set(order.id, order.status)
  }, [orders.data])
  useEffect(() => {
    if (!orders.isSuccess) return
    const controller = new AbortController()
    let retryDelay = 1000
    let retryTimer: ReturnType<typeof setTimeout> | undefined

    const waitToReconnect = (milliseconds: number) => new Promise<void>(resolve => {
      const onAbort = () => {
        if (retryTimer !== undefined) clearTimeout(retryTimer)
        resolve()
      }
      controller.signal.addEventListener('abort', onAbort, { once: true })
      retryTimer = setTimeout(() => {
        controller.signal.removeEventListener('abort', onAbort)
        resolve()
      }, milliseconds)
    })

    async function connect() {
      while (!controller.signal.aborted) {
        try {
          await consumeOrderStatusStream({
            apiBase: API_BASE,
            accessToken: tokens.access(),
            lastEventId: lastOrderStatusEventId.current,
            signal: controller.signal,
            onEvent: ({ id, type, data }: { id: string; type: string; data: OrderStatusEvent }) => {
              if (type !== 'order_status' || !data || !rememberStatusEvent(seenOrderStatusEvents.current, id)) return
              lastOrderStatusEventId.current = id
              const previousStatus = knownOrderStatuses.current.get(data.order_id)
              const transitioned = isStatusTransition(previousStatus, data)
              knownOrderStatuses.current.set(data.order_id, data.status)
              void qc.cancelQueries({ queryKey: queryKeys.orders, exact: true }).then(() => {
                const cached = qc.getQueryData<Order[]>(queryKeys.orders)
                if (cached?.some(order => order.id === data.order_id)) {
                  qc.setQueryData<Order[]>(queryKeys.orders, updateOrderStatus(cached, data))
                } else {
                  void qc.invalidateQueries({ queryKey: queryKeys.orders, exact: true })
                }
              })
              if (transitioned && data.conversation_id !== null) {
                setLiveOrderStatusNotices(current => [
                  ...current.filter(item => item.eventId !== id).slice(-19),
                  { eventId: id, conversationId: data.conversation_id!, orderId: data.order_id, status: data.status, createdAt: Date.now() },
                ])
              }
            },
          })
          retryDelay = 1000
        } catch (error) {
          if (controller.signal.aborted) return
          const status = typeof error === 'object' && error !== null && 'status' in error
            ? Number((error as { status: unknown }).status)
            : 0
          if (status === 401) {
            if (!await refreshAccess()) {
              tokens.clear()
              window.dispatchEvent(new Event('twiggy:auth-expired'))
              return
            }
          } else if (status === 403) {
            setNotice('Live order updates are unavailable for this account. Refresh My Orders to check the latest status.')
            return
          }
        }
        await waitToReconnect(retryDelay)
        retryDelay = Math.min(retryDelay * 2, 30000)
      }
    }

    void connect()
    return () => {
      controller.abort()
      if (retryTimer !== undefined) clearTimeout(retryTimer)
    }
  }, [orders.isSuccess, qc])
  useGSAP(() => { const main = page.current?.querySelector<HTMLElement>('.workspace-main'); if (!main) return; const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches; gsap.fromTo(main, { opacity: reduced ? 1 : 0, y: reduced ? 0 : 12 }, { opacity: 1, y: 0, duration: reduced ? 0 : 0.5, ease: 'power2.out' }) }, { scope: page, dependencies: [section], revertOnUpdate: true })
  useGSAP(() => { if (!sidebar.current || window.innerWidth > 700) return; gsap.to(sidebar.current, { x: mobileMenu ? 0 : -sidebar.current.offsetWidth - 8, duration: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : 0.23, ease: 'power2.out' }) }, { scope: page, dependencies: [mobileMenu], revertOnUpdate: true })
  const newConversation = async () => {
    try { const c = await post<Conversation>('/conversations/', { title: 'A new craving' }); setConversationId(c.id); setSection('genie'); setPreview(null); setCancellationPreview(null); qc.invalidateQueries({ queryKey: queryKeys.conversations }) } catch (e) { setNotice(errorText(e)) }
  }
  const startCheckout = async () => {
    setCartOpen(false)
    if (profile.data && isDeliveryAddressMissing(profile.data)) {
      setNotice(DELIVERY_ADDRESS_REQUIRED_MESSAGE)
      setSection('profile')
      return
    }
    try {
      let id = conversationId
      if (!id) { const c = await post<Conversation>('/conversations/', { title: 'My order' }); id = c.id; setConversationId(id); await qc.invalidateQueries({ queryKey: queryKeys.conversations }) }
      const p = await post<Preview>(`/conversations/${id}/order-previews/`)
      setPreview(p)
      setSection('genie')
    } catch (e) {
      const message = errorText(e)
      setNotice(message)
      if (isMissingDeliveryAddressNotice(message)) setSection('profile')
    }
  }
  const selectConversation = (c: Conversation) => { setConversationId(c.id); setSection('genie'); setPreview(null); setCancellationPreview(null); setMobileMenu(false) }
  const nav = (s: typeof section) => { setSection(s); setMobileMenu(false); if (s !== 'genie') { setPreview(null); setCancellationPreview(null) } }
  const activeConversation = conversations.data?.find(c => c.id === conversationId)
  return <div ref={page} className="workspace">
    {mobileMenu && <button className="mobile-scrim" aria-label="Close navigation" onClick={() => setMobileMenu(false)} />}
    <aside ref={sidebar} className={`sidebar ${mobileMenu ? 'sidebar-open' : ''}`}><Link to="/" className="brand"><span className="brand-mark"><Sparkles size={19} /></span><span>twiggy<span className="brand-light"> genie</span></span></Link><button className="new-chat" onClick={newConversation}><Plus size={17} /> New conversation <span>⌘ K</span></button><div className="side-label">YOUR SPACE</div><nav className="main-nav"><button className={section === 'discover' ? 'selected' : ''} onClick={() => nav('discover')}><Compass size={18} /> Discover <span className="nav-dot" /></button><button className={section === 'genie' ? 'selected' : ''} onClick={() => nav('genie')}><MessageCircle size={18} /> Genie chat</button><button className={section === 'orders' ? 'selected' : ''} onClick={() => nav('orders')}><ShoppingBag size={18} /> My orders</button></nav><div className="side-label history-label">RECENT CONVERSATIONS <button aria-label="New conversation" onClick={newConversation}><Plus size={14} /></button></div><div className="history-list">{conversations.data?.slice(0, 8).map(c => <button key={c.id} title={c.title} className={`history-item ${c.id === conversationId ? 'history-active' : ''}`} onClick={() => selectConversation(c)}><span className="history-icon">↗</span>{c.title}</button>)}{conversations.isLoading && <span className="muted tiny">Loading conversations…</span>}{conversations.data?.length === 0 && <span className="muted tiny">Your conversations will appear here.</span>}</div><div className="sidebar-bottom"><button className="profile-button" onClick={() => nav('profile')}><div className="avatar">{profile.data?.first_name?.[0] || profile.data?.username?.[0] || 'G'}</div><div className="profile-mini"><strong>{profile.data?.first_name || profile.data?.username || 'Your profile'}</strong><span>{profile.data?.city || 'Add your city'}</span></div><Settings2 size={17} /></button><button className="logout-link" onClick={onLogout}><LogOut size={15} /> Sign out</button></div></aside>
    <main className="workspace-main"><header className="topbar"><button className="mobile-menu-btn icon-btn" aria-label="Open navigation" onClick={() => setMobileMenu(true)}><Menu size={20} /></button><div className="breadcrumb">{section === 'genie' ? <><span>Workspace</span><span className="crumb-slash">/</span><strong>{activeConversation?.title || 'Genie chat'}</strong></> : <strong>{section === 'discover' ? 'Discover' : section === 'orders' ? 'My orders' : 'Your profile'}</strong>}</div><button className="cart-shortcut" onClick={() => setCartOpen(true)}><ShoppingBag size={17} /><span>My bag</span><b>{cart.data?.total_item_count || 0}</b></button></header><div className="main-scroll">
      {section === 'genie' && <ChatPage conversationId={conversationId} setConversationId={setConversationId} setPreview={setPreview} setCancellationPreview={setCancellationPreview} setNotice={setNotice} onOpenProfile={() => nav('profile')} onDiscover={() => setSection('discover')} liveOrderStatusNotices={liveOrderStatusNotices} />}
      {section === 'discover' && <DiscoverPage onNotice={setNotice} profile={profile.data} profileLoading={profile.isLoading} profileError={profile.isError} onOpenProfile={() => nav('profile')} />}
      {section === 'orders' && <OrdersPage onNotice={setNotice} onCancellationStart={() => setOrderOutcome(null)} onCancellationSuccess={order => setOrderOutcome({ kind: 'cancelled', order })} />}
      {section === 'profile' && <ProfilePage />}
    </div></main>
    <CartColumn cart={cart.data} onCheckout={() => void startCheckout()} onNotice={setNotice} />
    <CartPanel cart={cart.data} open={cartOpen} onClose={() => setCartOpen(false)} onCheckout={() => void startCheckout()} onNotice={setNotice} />
    {preview && <CheckoutModal preview={preview} conversationId={conversationId} setPreview={setPreview} onClose={() => setPreview(null)} onSuccess={async (order, assistantMessage) => {
      setPreview(null)
      setOrderOutcome({ kind: 'placed', order })
      if (conversationId) {
        const key = messageQueryKey(conversationId)
        qc.setQueryData<Message[]>(key, previous => reconcileMessages(previous ?? [], [assistantMessage]))
      }
      await Promise.all([
        qc.invalidateQueries({ queryKey: queryKeys.cart }),
        qc.invalidateQueries({ queryKey: queryKeys.orders }),
        ...(conversationId ? [qc.invalidateQueries({ queryKey: messageQueryKey(conversationId), exact: true })] : []),
      ])
    }} onError={setNotice} />}
    {cancellationPreview && <CancellationPreviewModal preview={cancellationPreview} conversationId={conversationId} onClose={() => setCancellationPreview(null)} onError={setNotice} onSuccess={async order => {
      setCancellationPreview(null)
      setOrderOutcome({ kind: 'cancelled', order })
      await qc.invalidateQueries({ queryKey: queryKeys.orders })
      if (conversationId) void qc.invalidateQueries({ queryKey: messageQueryKey(conversationId), exact: true })
    }} />}
    {orderOutcome && <OrderOutcomeModal kind={orderOutcome.kind} order={orderOutcome.order} onClose={() => setOrderOutcome(null)} />}
    {notice && <div className="toast" role="status"><CircleHelp size={17} />{notice}<button onClick={() => setNotice('')} aria-label="Dismiss"><X size={16} /></button></div>}
  </div>
}

function storedToolTrace(trace: Message['tool_trace']): ToolProgress[] {
  return (trace ?? []).reduce<ToolProgress[]>(
    (events, event, index) => mergeProgressEvent(events, { ...event, sequence: index + 1 }),
    [],
  )
}

function ToolTrace({ events }: { events: ToolProgress[] }) {
  if (events.length === 0) return null
  return <div className="tool-trace" aria-label="Genie activity">
    <span className="tool-trace-title">Genie activity</span>
    {events.map(event => <div key={event.sequence} className={`tool-trace-item tool-trace-${event.status}`}>
      <i aria-hidden="true" />
      <span>{event.label}</span>
      <small>{event.status === 'started' ? 'In progress' : event.status === 'completed' ? 'Done' : event.status === 'failed' ? 'Could not finish' : 'Status unavailable'}</small>
    </div>)}
  </div>
}

function ChatPage({ conversationId, setConversationId, setPreview, setCancellationPreview, setNotice, onOpenProfile, onDiscover, liveOrderStatusNotices }: { conversationId: number | null; setConversationId: (id: number) => void; setPreview: (p: Preview) => void; setCancellationPreview: (p: CancellationPreview) => void; setNotice: (s: string) => void; onOpenProfile: () => void; onDiscover: () => void; liveOrderStatusNotices: LiveOrderStatusNotice[] }) {
  const [draft, setDraft] = useState('')
  const [busy, setBusy] = useState(false)
  const [sendingConversationId, setSendingConversationId] = useState<number | null>(null)
  const [optimisticMessages, setOptimisticMessages] = useState<OptimisticMessage[]>([])
  const [streamActivity, setStreamActivity] = useState<{ optimisticId: number; conversationId: number | null; events: ToolProgress[] } | null>(null)
  const sending = useRef(false)
  const draftRevision = useRef(0)
  const currentConversationId = useRef(conversationId)
  currentConversationId.current = conversationId
  const optimisticMessagesRef = useRef<OptimisticMessage[]>([])
  const end = useRef<HTMLDivElement>(null)
  const area = useRef<HTMLDivElement>(null)
  const queryClient = useQueryClient()
  function updateOptimisticMessages(update: (current: OptimisticMessage[]) => OptimisticMessage[]) {
    const next = update(optimisticMessagesRef.current)
    optimisticMessagesRef.current = next
    setOptimisticMessages(next)
  }
  const { data: profile } = useQuery({ queryKey: queryKeys.profile, queryFn: () => api<Profile>('/profile/') })
  const messagesQuery = useQuery({
    queryKey: messageQueryKey(conversationId),
    queryFn: () => api<Message[]>(`/conversations/${conversationId}/messages/`),
    enabled: conversationId !== null,
  })
  const serverMessages = conversationId === null ? EMPTY_MESSAGES : messagesQuery.data ?? EMPTY_MESSAGES
  const messages = useMemo(
    () => mergeChatMessages(serverMessages, optimisticMessages, conversationId),
    [serverMessages, optimisticMessages, conversationId],
  )
  const visibleOrderNotices = useMemo(
    () => liveOrderStatusNotices.filter(item => item.conversationId === conversationId),
    [liveOrderStatusNotices, conversationId],
  )
  const displayMessages = useMemo(() => [
    ...messages,
    ...visibleOrderNotices.map(item => ({
      id: `order-status:${item.eventId}`,
      role: 'assistant' as const,
      content: `Order #${item.orderId} is now ${item.status.replaceAll('_', ' ').toLowerCase()}.`,
      created_at: new Date(item.createdAt).toISOString(),
    })),
  ], [messages, visibleOrderNotices])
  const activeStreamActivity = streamActivity?.conversationId === conversationId ? streamActivity : null
  const activePendingMessage = activeStreamActivity
    ? optimisticMessages.find(item => item.message.id === activeStreamActivity.optimisticId)
    : undefined
  const activeStreamMessageId = activePendingMessage
    ? findPersistedOptimistic(activePendingMessage, serverMessages)?.id ?? activePendingMessage.message.id
    : null
  const uncertainMessageIds = useMemo(() => {
    const ids = new Set<number>()
    for (const pending of optimisticMessages) {
      if (pending.status !== 'uncertain' || pending.conversationId !== conversationId) continue
      ids.add(findPersistedOptimistic(pending, serverMessages)?.id ?? pending.message.id)
    }
    return ids
  }, [optimisticMessages, serverMessages, conversationId])
  const messageAnimationKey = displayMessages.map(message => message.id).join(':')
  useGSAP(() => {
    const rows = area.current?.querySelectorAll<HTMLElement>('.message-row')
    if (!rows?.length) return
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    gsap.fromTo(rows, { opacity: reduced ? 1 : 0, y: reduced ? 0 : 8 }, { opacity: 1, y: 0, duration: reduced ? 0 : 0.25, stagger: reduced ? 0 : 0.04, ease: 'power2.out' })
  }, { scope: area, dependencies: [messageAnimationKey], revertOnUpdate: true })
  useEffect(() => { end.current?.scrollIntoView({ behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth', block: 'end' }) }, [conversationId, displayMessages, busy])
  async function send(content?: string) {
    const submitted = (content ?? draft).trim()
    if (!submitted || sending.current) return
    const submittedDraft = content === undefined ? draft : null
    const submittedDraftRevision = draftRevision.current
    sending.current = true
    setBusy(true)
    setSendingConversationId(conversationId)
    if (submittedDraft !== null) setDraft('')
    let id = conversationId
    const key = messageQueryKey(id)
    const baseline = id === null ? EMPTY_MESSAGES : queryClient.getQueryData<Message[]>(key)
    const optimistic = createOptimisticMessage(
      submitted,
      id,
      baseline ?? EMPTY_MESSAGES,
      id === null || baseline !== undefined,
    )
    updateOptimisticMessages(current => [...current, optimistic])
    const requestId = crypto.randomUUID()
    setStreamActivity({ optimisticId: optimistic.message.id, conversationId, events: [] })
    try {
      if (!id) {
        const c = await post<Conversation>('/conversations/', { title: submitted.slice(0, 80) })
        id = c.id
        updateOptimisticMessages(current => moveOptimisticMessage(current, optimistic.message.id, id!))
        if (currentConversationId.current === null) {
          setSendingConversationId(id)
          currentConversationId.current = id
          setConversationId(id)
        }
      }
      const response = await postConversationMessageStream(
        id,
        submitted,
        requestId,
        event => setStreamActivity(current => current?.optimisticId === optimistic.message.id
          ? { ...current, conversationId: id, events: mergeProgressEvent(current.events, event) }
          : current),
      )
      const conversationKey = messageQueryKey(id)
      await queryClient.cancelQueries({ queryKey: conversationKey, exact: true })
      queryClient.setQueryData<Message[]>(conversationKey, previous => reconcileSuccessfulMessage(
        previous ?? EMPTY_MESSAGES,
        optimistic.message.id,
        [response.user_message, response.assistant_message],
      ))
      updateOptimisticMessages(current => removeOptimisticMessage(current, optimistic.message.id))
      setStreamActivity(null)
      void queryClient.invalidateQueries({ queryKey: conversationKey, exact: true })
      void queryClient.invalidateQueries({ queryKey: queryKeys.cart })
      if (currentConversationId.current === id && response.pending_action_id && response.order_preview) setPreview({ pending_action_id: response.pending_action_id, status: response.status || 'AWAITING_CONFIRMATION', expires_at: response.expires_at || '', order_preview: response.order_preview })
      if (currentConversationId.current === id && response.cancellation_preview) setCancellationPreview(response.cancellation_preview)
    } catch (e) {
      updateOptimisticMessages(current => markOptimisticUncertain(current, optimistic.message.id))
      setStreamActivity(current => current?.optimisticId === optimistic.message.id
        ? { ...current, events: markProgressUncertain(current.events) }
        : current)
      if (id !== null) void queryClient.invalidateQueries({ queryKey: messageQueryKey(id), exact: true })
      void queryClient.invalidateQueries({ queryKey: queryKeys.cart })
      if (currentConversationId.current === id && draftRevision.current === submittedDraftRevision) {
        setDraft(current => current || submitted)
      }
      const failure = errorText(e)
      const recovery = /your message (?:was|may have been) saved/i.test(failure)
        ? ''
        : ' Your message may have been saved; check the conversation before retrying.'
      setNotice(`${failure}${recovery}`)
    } finally {
      sending.current = false
      setSendingConversationId(null)
      setBusy(false)
    }
  }
  const starters = ['Find me something comforting', 'What’s good for a quick lunch?', 'Show me vegetarian favourites']
  return <div ref={area} className="chat-page"><div className="chat-topline"><div className="genie-presence"><span className="presence-orb"><Sparkles size={16} /></span><div><strong>Genie is here</strong><span>Ready when you are</span></div></div><div className="delivery-pill"><MapPin size={14} />{profile?.city || 'Set your location'}<ChevronDown size={14} /></div></div>
    {messagesQuery.isLoading && conversationId !== null && messages.length === 0 ? <div className="conversation chat-loading" role="status">Loading this conversation…</div> : messagesQuery.isError && messages.length === 0 ? <div className="conversation chat-load-error" role="alert"><p>{errorText(messagesQuery.error)}</p><button className="soft-btn" onClick={() => void messagesQuery.refetch()}>Try again</button></div> : messages.length === 0 ? <div className="welcome"><div className="welcome-spark"><Sparkles size={19} /></div><span className="eyebrow">YOUR PERSONAL FOOD GENIE</span><h1>What sounds<br />good <em>today?</em></h1><p>Tell me what you’re in the mood for, and I’ll find something you’ll love.</p><div className="starter-grid">{starters.map((s, i) => <button key={s} className="starter-card" onClick={() => send(s)}><span>{['✳', '☼', '♡'][i]}</span>{s}<ArrowRight size={15} /></button>)}</div><button className="discover-inline" onClick={onDiscover}><Compass size={16} /> Browse restaurants instead</button></div> : <div className="conversation" aria-live="polite"><div className="date-chip">TODAY</div>{displayMessages.map(m => <div key={m.id} className={`message-row ${m.role === 'user' ? 'message-user' : 'message-assistant'}`}><div className={`message-avatar ${m.role === 'user' ? 'user-avatar' : ''}`}>{m.role === 'user' ? (profile?.first_name?.[0] || profile?.username?.[0] || 'Y') : <Sparkles size={14} />}</div><div className="message-content"><div className="message-meta"><strong>{m.role === 'user' ? 'You' : 'Genie'}</strong><span>{new Date(m.created_at).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}</span></div>{m.role === 'assistant' ? <><SafeMarkdown content={m.content} />{isMissingDeliveryAddressNotice(m.content) && <button type="button" className="text-btn" onClick={onOpenProfile}>Profile settings <ArrowRight size={13} /></button>}<ToolTrace events={storedToolTrace('tool_trace' in m ? m.tool_trace : undefined)} /></> : <><p className="message-bubble">{m.content}</p>{activeStreamMessageId === m.id && activeStreamActivity && <ToolTrace events={activeStreamActivity.events} />}</>}{typeof m.id === 'number' && uncertainMessageIds.has(m.id) && <span className="message-send-status" role="status">Send status uncertain.</span>}</div></div>)}{messagesQuery.isError && <div className="chat-inline-error" role="status">Could not refresh conversation history. Showing the latest available messages.<button onClick={() => void messagesQuery.refetch()}>Retry</button></div>}{busy && sendingConversationId === conversationId && <div className="message-row message-assistant" aria-label="Genie is thinking"><div className="message-avatar"><Sparkles size={14} /></div><div className="typing-bubble"><i /><i /><i /></div></div>}<div ref={end} /></div>}
      <div className="composer-wrap"><form className="composer" onSubmit={e => { e.preventDefault(); void send() }}><textarea aria-label="Message Genie" value={draft} onChange={e => { draftRevision.current += 1; setDraft(e.target.value) }} placeholder="Tell Genie what you’re craving…" rows={1} onKeyDown={e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); void send() } }} /><div className="composer-tools"><span><Sparkles size={13} /> Genie understands your preferences</span><button type="submit" className="send-btn" aria-label="Send message" disabled={!draft.trim() || busy}><Send size={16} /></button></div></form><span className="composer-legal">Genie can make mistakes. Always check dish details and allergens.</span></div>
    </div>
}

function CartColumn({ cart, onCheckout, onNotice }: { cart?: Cart; onCheckout: () => void; onNotice: (s: string) => void }) {
  const qc = useQueryClient()
  const review = cartReviewState(cart)
  async function quantity(id: number, n: number) { try { if (n <= 0) await del(`/cart/items/${id}/`); else await patch(`/cart/items/${id}/`, { quantity: n }); await qc.invalidateQueries({ queryKey: queryKeys.cart }) } catch (e) { onNotice(errorText(e)); await qc.invalidateQueries({ queryKey: queryKeys.cart }) } }
  return <aside className="desktop-cart"><header className="desktop-cart-head"><div><span className="eyebrow">THE GOOD STUFF</span><h2>Your bag <span>{cart?.total_item_count || 0}</span></h2></div><ShoppingBag size={18} /></header>{cart?.restaurant_name && <div className="desktop-cart-restaurant"><ChefHat size={14} />{cart.restaurant_name}</div>}<div className="desktop-cart-items">{cart?.items.map(item => <article className="desktop-cart-item" key={item.id}><div className="desktop-cart-item-line"><strong>{item.dish.name}</strong><b>{money(item.subtotal)}</b></div><div className="desktop-cart-item-controls"><span>{money(item.dish.price)} each</span><div className="quantity-control"><button onClick={() => void quantity(item.id, item.quantity - 1)} aria-label={`Decrease ${item.dish.name}`}><Minus size={12} /></button><b>{item.quantity}</b><button onClick={() => void quantity(item.id, item.quantity + 1)} aria-label={`Increase ${item.dish.name}`}><Plus size={12} /></button></div></div></article>)}{!cart?.items.length && <div className="desktop-cart-empty"><div><ShoppingBag size={19} /></div><strong>Your bag is taking a little break.</strong><span>Add something delicious to begin.</span></div>}</div><div className="desktop-cart-foot"><div><span>Subtotal</span><strong>{money(cart?.subtotal || '0')}</strong></div><p>Delivery and final total are calculated in your order preview.</p><button className="primary-btn wide" disabled={review.disabled} onClick={onCheckout}>{review.label} <ArrowRight size={15} /></button><span className="cart-foot-note"><CheckCircle2 size={12} /> Secure checkout, confirmed by you</span></div></aside>
}

function DiscoverPage({ onNotice, profile, profileLoading, profileError, onOpenProfile }: { onNotice: (s: string) => void; profile?: Profile; profileLoading: boolean; profileError: boolean; onOpenProfile: () => void }) {
  const page = useRef<HTMLElement>(null)
  const [search, setSearch] = useState('')
  const [selected, setSelected] = useState<Restaurant | null>(null)
  const [filterOverride, setFilterOverride] = useState<string | null>(null)
  const [blockedFilter, setBlockedFilter] = useState<string | null>(null)
  const dietaryFilter = filterOverride ?? defaultDietaryFilter(profile?.diet)
  const qc = useQueryClient()
  const params = new URLSearchParams(); if (search) params.set('cuisine', search); params.set('diet_filter', dietaryFilter)
  const restaurants = useQuery({ queryKey: [...queryKeys.restaurants, search, dietaryFilter, profile?.city], queryFn: () => api<Restaurant[]>(`/restaurants/?${params}`), enabled: Boolean(profile) })
  const menuParams = new URLSearchParams({ diet_filter: dietaryFilter })
  const menu = useQuery({ queryKey: ['menu', selected?.external_id, dietaryFilter], queryFn: () => api<Dish[]>(`/restaurants/${encodeURIComponent(selected!.external_id)}/menu/?${menuParams}`), enabled: Boolean(selected && profile) })
  useGSAP(() => { const cards = page.current?.querySelectorAll<HTMLElement>('.restaurant-card, .dish-card'); if (!cards?.length) return; const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches; gsap.fromTo(cards, { opacity: reduced ? 1 : 0, y: reduced ? 0 : 10 }, { opacity: 1, y: 0, duration: reduced ? 0 : 0.32, stagger: reduced ? 0 : 0.055, ease: 'power2.out' }) }, { scope: page, dependencies: [restaurants.data, menu.data, selected], revertOnUpdate: true })
  async function add(d: Dish) { try { await post('/cart/items/', { dish_id: d.external_id, quantity: 1 }); await qc.invalidateQueries({ queryKey: queryKeys.cart }); onNotice(`${d.name} added to your bag.`) } catch (e) { onNotice(errorText(e)) } }
  const profileDietLabel = dietaryFilterOptions.find(option => option.value === profile?.diet)?.label || 'saved dietary'
  const blockedFilterLabel = dietaryFilterOptions.find(option => option.value === blockedFilter)?.label || 'that filter'
  function chooseDietaryFilter(value: string) {
    if (!profile || !isDietaryFilterAllowed(profile.diet, value)) { setBlockedFilter(value); return }
    setFilterOverride(value)
    setBlockedFilter(null)
  }
  return <section ref={page} className="discover-page"><div className="page-heading"><div><span className="eyebrow">A GOOD PLACE TO START</span><h1>{selected ? selected.name : 'Find your next favourite.'}</h1><p>{selected ? `${selected.cuisine} · ${selected.city}` : 'A few lovely kitchens, picked around your preferences.'}</p></div>{selected ? <button className="soft-btn" onClick={() => setSelected(null)}><ArrowLeft size={16} /> All restaurants</button> : <div className="live-tag"><span /> LIVE MENU</div>}</div>{!selected && <><div className="discover-tools"><label className="search-field"><span>⌕</span><input value={search} onChange={e => setSearch(e.target.value)} placeholder="Try a cuisine, like South Indian" aria-label="Search cuisine" /></label><label className="dietary-filter-control diet-filter-active"><span className="sr-only">Dietary filter</span><select className="dietary-filter" value={dietaryFilter} disabled={!profile || profileLoading} onChange={e => chooseDietaryFilter(e.target.value)}>{dietaryFilterOptions.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}</select><ChevronDown aria-hidden="true" size={14} /></label></div>{blockedFilter && profile && <div className="dietary-restriction" role="status"><span>Your saved {profileDietLabel} preference prevents browsing {blockedFilterLabel}. Change it in your profile settings to use this filter.</span><button type="button" className="text-btn" onClick={onOpenProfile}>Profile settings <ArrowRight size={13} /></button></div>}{profileError ? <div className="empty-state"><CircleHelp /><h3>We couldn’t load your dietary profile</h3><p>Restaurant results stay unavailable until your saved preferences can be checked.</p><button className="soft-btn" onClick={onOpenProfile}>Open profile settings</button></div> : profileLoading || restaurants.isLoading ? <div className="restaurant-grid">{[0,1,2].map(n => <div key={n} className="restaurant-skeleton"><div /><i /><i /></div>)}</div> : restaurants.error ? <div className="empty-state"><CircleHelp /><h3>We couldn’t load restaurants</h3><p>{errorText(restaurants.error)}</p><button className="soft-btn" onClick={() => void restaurants.refetch()}>Try again</button></div> : restaurants.data?.length ? <div className="restaurant-grid">{restaurants.data.map((r, i) => <RestaurantCard key={r.id} item={r} index={i} onClick={() => setSelected(r)} />)}</div> : <div className="empty-state"><UtensilsCrossed /><h3>No matches just yet</h3><p>Try another cuisine or check your city and preferences in your profile.</p></div>}</>}{selected && <>{menu.isLoading ? <div className="dish-grid">{[0,1,2,3].map(n => <div className="dish-skeleton" key={n} />)}</div> : menu.error ? <div className="empty-state"><h3>Menu unavailable</h3><p>{errorText(menu.error)}</p><button className="soft-btn" onClick={() => void menu.refetch()}>Try again</button></div> : menu.data?.length ? <div className="dish-grid">{menu.data.map(d => <DishCard key={d.id} dish={d} onAdd={() => add(d)} />)}</div> : <div className="empty-state"><h3>No available dishes</h3><p>This menu has no dishes that match your current preferences.</p></div>}</>}</section>
}

function RestaurantCard({ item, index, onClick }: { item: Restaurant; index: number; onClick: () => void }) { return <button className="restaurant-card" onClick={onClick}><div className={`restaurant-visual visual-${index % 4}`}><span className="restaurant-monogram">{item.name.slice(0,1)}</span><span className="open-badge"><i /> Open now</span><span className="visual-deco">✳</span></div><div className="restaurant-info"><div><h3>{item.name}</h3><span className="cuisine">{item.cuisine} <b>·</b> {item.city}</span></div><span className="rating">★ {Number(item.rating).toFixed(1)}</span></div><div className="restaurant-meta"><span><UtensilsCrossed size={13} /> {item.available_dish_count} dishes</span><span><Clock3 size={13} /> {item.estimated_delivery_minutes ? `${item.estimated_delivery_minutes} min` : 'ETA varies'}</span><strong>from {money(item.min_available_price)}</strong></div><span className="card-arrow"><ArrowRight size={16} /></span></button> }
function DishCard({ dish, onAdd }: { dish: Dish; onAdd: () => void }) { return <article className="dish-card"><div className={`dish-art dish-art-${dish.is_veg ? 'veg' : 'other'}`}><span className="dish-emoji">{dish.is_veg ? '🥬' : '🍽️'}</span><span className="dish-type"><i className={dish.is_veg ? 'veg-dot' : 'nonveg-dot'} />{dish.is_veg ? 'Vegetarian' : 'Chef’s pick'}</span></div><div className="dish-details"><div className="dish-title-row"><h3>{dish.name}</h3><strong>{money(dish.price)}</strong></div><p>{dish.description || `${dish.cuisine} · ${dish.prep_time_minutes} min preparation`}</p><div className="dish-tags">{dish.is_jain_friendly && <span>Jain friendly</span>}{dish.spice_level && <span>{dish.spice_level} spice</span>}{dish.allergens_known && dish.allergens.length > 0 && <span>Contains {dish.allergens.join(', ')}</span>}</div><button className="add-dish" onClick={onAdd}><Plus size={15} /> Add to bag</button></div></article> }

function CartPanel({ cart, open, onClose, onCheckout, onNotice }: { cart?: Cart; open: boolean; onClose: () => void; onCheckout: () => void; onNotice: (s: string) => void }) {
  const qc = useQueryClient(); const panel = useRef<HTMLDivElement>(null)
  useGSAP(() => { const target = open ? panel.current : null; if (!target) return; const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches; gsap.fromTo(target, { x: reduced ? 0 : 24, opacity: reduced ? 1 : 0.6 }, { x: 0, opacity: 1, duration: reduced ? 0 : 0.24, ease: 'power2.out' }) }, { scope: panel, dependencies: [open], revertOnUpdate: true })
  async function quantity(id: number, n: number) { try { if (n <= 0) await del(`/cart/items/${id}/`); else await patch(`/cart/items/${id}/`, { quantity: n }); await qc.invalidateQueries({ queryKey: queryKeys.cart }) } catch (e) { onNotice(errorText(e)); await qc.invalidateQueries({ queryKey: queryKeys.cart }) } }
  if (!open) return null
  return <div className="panel-overlay" onMouseDown={e => { if (e.target === e.currentTarget) onClose() }}><div ref={panel} className="cart-panel" role="dialog" aria-modal="true" aria-label="Your shopping bag"><header><div><span className="eyebrow">GOOD THINGS INSIDE</span><h2>Your bag <span>{cart?.total_item_count || 0}</span></h2></div><button className="icon-btn" onClick={onClose} aria-label="Close bag"><X /></button></header>{cart?.restaurant_name && <div className="cart-restaurant"><ChefHat size={16} /> From <strong>{cart.restaurant_name}</strong></div>}<div className="cart-items">{cart?.items.map(item => <div className="cart-item" key={item.id}><div className="cart-item-art">{item.dish.name.slice(0,1)}</div><div className="cart-item-info"><strong>{item.dish.name}</strong><span>{money(item.dish.price)} each</span><div className="quantity-control"><button onClick={() => void quantity(item.id, item.quantity - 1)} aria-label="Decrease quantity"><Minus size={13} /></button><b>{item.quantity}</b><button onClick={() => void quantity(item.id, item.quantity + 1)} aria-label="Increase quantity"><Plus size={13} /></button></div></div><strong className="cart-item-price">{money(item.subtotal)}</strong></div>)}{!cart?.items.length && <div className="cart-empty"><div><ShoppingBag size={22} /></div><h3>A little room for something good.</h3><p>Pick a dish and it’ll show up here.</p><button className="soft-btn" onClick={onClose}>Explore the menu <ArrowRight size={14} /></button></div>}</div>{Boolean(cart?.items.length) && <div className="cart-summary"><div><span>Subtotal</span><strong>{money(cart?.subtotal)}</strong></div><p>Delivery and final total are calculated in your order preview.</p><button className="primary-btn wide" onClick={onCheckout}>Review your order <ArrowRight size={16} /></button></div>}</div></div>
}

function CheckoutModal({ preview, conversationId, onClose, onSuccess, onError, setPreview }: { preview: Preview; conversationId: number | null; onClose: () => void; onSuccess: (o: Order, message: Message) => void | Promise<void>; onError: (s: string) => void; setPreview: (p: Preview) => void }) {
  const [approved, setApproved] = useState(preview.status !== 'AWAITING_HIGH_VALUE_APPROVAL')
  const [approvalRecorded, setApprovalRecorded] = useState(preview.status !== 'AWAITING_HIGH_VALUE_APPROVAL')
  const [busy, setBusy] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const [confirmed, setConfirmed] = useState(false)
  const [error, setError] = useState('')
  const [mustRefresh, setMustRefresh] = useState(false)
  const [now, setNow] = useState(() => Date.now())
  const requestInFlight = useRef(false)
  useEffect(() => { const alreadyApproved = preview.status !== 'AWAITING_HIGH_VALUE_APPROVAL'; setApproved(alreadyApproved); setApprovalRecorded(alreadyApproved); setConfirmed(false) }, [preview.pending_action_id, preview.status])
  useEffect(() => { const timer = window.setInterval(() => setNow(Date.now()), 1000); return () => window.clearInterval(timer) }, [])
  const highValue = preview.status === 'AWAITING_HIGH_VALUE_APPROVAL'
  const expired = previewIsExpired(preview.expires_at, now)

  async function execute() {
    const action = checkoutAction({ conversationId, approved, highValue, approvalRecorded, confirmed })
    if (!action || !conversationId || busy || mustRefresh || expired || !claimRequest(requestInFlight)) return
    setBusy(true)
    setError('')
    try {
      if (action === 'approve') {
        const approval = await requestHighValueApproval<ApprovalResponse>(
          path => post<ApprovalResponse>(path),
          conversationId,
          preview.pending_action_id,
        )
        setPreview({ ...preview, status: approval.status, expires_at: approval.expires_at })
        setApprovalRecorded(true)
        setConfirmed(false)
        return
      }
      const result = await post<{order: Order; assistant_message: Message}>(`/conversations/${conversationId}/pending-actions/${preview.pending_action_id}/confirm-via-mcp/`)
      if (!result.order || !result.assistant_message) throw new Error('The backend did not confirm the order and save its conversation message. Refresh the conversation before retrying.')
      await onSuccess(result.order, result.assistant_message)
    } catch (e) {
      setError(errorText(e))
      setMustRefresh(true)
      onError(`${errorText(e)} Review a fresh preview before another attempt.`)
    } finally {
      releaseRequest(requestInFlight)
      setBusy(false)
    }
  }

  async function refreshPreview() {
    if (!conversationId || refreshing || busy) return
    setRefreshing(true)
    try {
      const fresh = await post<Preview>(`/conversations/${conversationId}/order-previews/`)
      setError('')
      setMustRefresh(false)
      setPreview(fresh)
      onError('A fresh order preview is ready. Check its details before confirming.')
    } catch (e) {
      setError(errorText(e))
      onError(`Could not refresh the preview: ${errorText(e)}`)
    } finally {
      setRefreshing(false)
    }
  }

  const p = preview.order_preview
  return <div className="modal-overlay"><div className="checkout-modal" role="dialog" aria-modal="true" aria-labelledby="checkout-title"><header className="modal-header"><div><span className="eyebrow">ONE LAST LOOK</span><h2 id="checkout-title">Your order preview</h2></div><button className="icon-btn" onClick={onClose} aria-label="Close preview" disabled={busy}><X /></button></header><div className="preview-ribbon"><CheckCircle2 size={16} /> Details calculated by Twiggy</div>{p.restaurant?.name && <div className="preview-restaurant"><ChefHat size={17} /><strong>{p.restaurant.name}</strong></div>}<div className="preview-lines">{p.items?.map((item, i) => <div key={i}><span>{item.quantity} × {item.dish_name || item.name || 'Dish'}</span><strong>{money(item.line_total || item.unit_price || item.price)}</strong></div>)}</div><div className="preview-totals"><div><span>Subtotal</span><strong>{money(p.subtotal)}</strong></div><div><span>Delivery</span><strong>{money(p.delivery_fee)}</strong></div><div className="grand-total"><span>Total</span><strong>{money(p.total)}</strong></div></div><div className="preview-delivery"><MapPin size={16} /><div><strong>Delivering to</strong><span>{p.delivery_address || 'Address on your profile'}</span></div>{p.estimated_delivery_minutes && <em>{p.estimated_delivery_minutes} min</em>}</div>{highValue && !approvalRecorded && <label className="approval-check"><input type="checkbox" checked={approved} onChange={e => setApproved(e.target.checked)} /><span><strong>Approve this high-value order</strong><small>Please review the total carefully before proceeding.</small></span></label>}{(!highValue || approvalRecorded) && <label className="approval-check final-check"><input type="checkbox" checked={confirmed} onChange={e => setConfirmed(e.target.checked)} /><span><strong>I confirm this order</strong><small>This submits the order to the restaurant.</small></span></label>}{error && <p className="form-error" role="alert">{error}</p>}{expired && <p className="form-error" role="alert">This order preview has expired. Refresh it before continuing.</p>}{(mustRefresh || expired) && <button className="soft-btn refresh-preview" onClick={() => void refreshPreview()} disabled={busy || refreshing}>{refreshing ? 'Refreshing preview…' : 'Refresh order preview'}</button>}<div className="checkout-actions"><button className="soft-btn" onClick={onClose} disabled={busy}>Keep browsing</button><button className="primary-btn" onClick={() => void execute()} disabled={busy || mustRefresh || expired || !conversationId || !approved || ((highValue && !approvalRecorded) ? false : !confirmed)}>{busy ? (highValue && !approvalRecorded ? 'Saving approval…' : 'Confirming…') : highValue && !approvalRecorded ? 'Approve high-value order' : 'Confirm order'}{!busy && <ArrowRight size={16} />}</button></div><p className="preview-expiry">{expired ? 'Preview expired' : `Preview expires ${new Date(preview.expires_at).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}`}</p></div></div>
}

function CancellationPreviewModal({ preview, conversationId, onClose, onSuccess, onError }: { preview: CancellationPreview; conversationId: number | null; onClose: () => void; onSuccess: (order: Order) => void | Promise<void>; onError: (message: string) => void }) {
  const [confirmed, setConfirmed] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [now, setNow] = useState(() => Date.now())
  const requestInFlight = useRef(false)
  useEffect(() => { const timer = window.setInterval(() => setNow(Date.now()), 1000); return () => window.clearInterval(timer) }, [])
  const expired = previewIsExpired(preview.expires_at, now)

  async function confirmCancellation() {
    if (!confirmed || !conversationId || busy || expired || !claimRequest(requestInFlight)) return
    setBusy(true)
    setError('')
    try {
      const response = await post<{order: Order}>(`/conversations/${conversationId}/pending-actions/${preview.pending_action_id}/confirm-via-mcp/`)
      if (response.order?.status !== 'CANCELLED') throw new Error('The order was not cancelled. Refresh your orders to check its status.')
      await onSuccess(response.order)
    } catch (e) {
      const message = errorText(e)
      setError(message)
      onError(`${message} The order was not confirmed as cancelled.`)
    } finally {
      releaseRequest(requestInFlight)
      setBusy(false)
    }
  }

  const order = preview.order
  return <div className="modal-overlay"><div className="checkout-modal" role="dialog" aria-modal="true" aria-labelledby="cancellation-preview-title"><header className="modal-header"><div><span className="eyebrow">CHANGE OF PLANS?</span><h2 id="cancellation-preview-title">Cancellation preview</h2></div><button className="icon-btn" onClick={onClose} aria-label="Close cancellation preview" disabled={busy}><X /></button></header><div className="preview-ribbon"><CheckCircle2 size={16} /> Review before confirming</div><div className="preview-restaurant"><ChefHat size={17} /><strong>{order.restaurant_name}</strong></div><div className="preview-lines"><div><span>Order #{order.id}</span><strong>{order.status.replaceAll('_', ' ')}</strong></div><div><span>Order total</span><strong>{money(order.total)}</strong></div></div><p>This preview does not cancel your order. Confirm below only if you want to cancel it.</p><label className="approval-check final-check"><input type="checkbox" checked={confirmed} onChange={event => setConfirmed(event.target.checked)} /><span><strong>I confirm that I want to cancel this order</strong><small>This is a separate final confirmation.</small></span></label>{error && <p className="form-error" role="alert">{error}</p>}{expired && <p className="form-error" role="alert">This cancellation preview has expired. Ask Genie for a fresh preview.</p>}<div className="checkout-actions"><button className="soft-btn" onClick={onClose} disabled={busy}>Keep my order</button><button className="danger-btn" onClick={() => void confirmCancellation()} disabled={busy || expired || !confirmed || !conversationId}>{busy ? 'Confirming…' : 'Confirm cancellation'}</button></div><p className="preview-expiry">{expired ? 'Preview expired' : `Preview expires ${new Date(preview.expires_at).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}`}</p></div></div>
}

function OrderOutcomeModal({ kind, order, onClose }: { kind: 'placed' | 'cancelled'; order: Order; onClose: () => void }) {
  const dialog = useRef<HTMLDivElement>(null)
  useGSAP(() => { const root = dialog.current; const check = root?.querySelector<HTMLElement>('.success-check'); if (!root || !check) return; const copy = root.querySelectorAll<HTMLElement>('.success-copy > *'); const ctx = gsap.context(() => { const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches; gsap.fromTo(check, { scale: reduce ? 1 : 0.65, opacity: reduce ? 1 : 0 }, { scale: 1, opacity: 1, duration: reduce ? 0 : 0.5, ease: 'back.out(1.8)' }); if (!reduce && copy.length) gsap.fromTo(copy, { opacity: 0, y: 8 }, { opacity: 1, y: 0, stagger: 0.06, delay: 0.12, duration: 0.3 }) }, root); return () => ctx.revert() }, { scope: dialog })
  const outcome = orderOutcomeText(kind, order)
  return <div className="modal-overlay"><div ref={dialog} className="success-modal" role="dialog" aria-modal="true"><div className="success-check"><Check size={26} /></div><div className="success-copy"><span className="eyebrow">{outcome.eyebrow}</span><h2>{kind === 'placed' ? <>Order placed<br /><em>with love.</em></> : <>Order<br /><em>cancelled.</em></>}</h2><p>{outcome.message}</p>{shouldShowDeliveryEta(kind, order.status) && <div className="success-detail"><Clock3 size={17} /><span>Estimated delivery</span><strong>{order.estimated_delivery_minutes ? `${order.estimated_delivery_minutes} min` : 'Coming soon'}</strong></div>}<div className="success-detail"><ShoppingBag size={17} /><span>Order total</span><strong>{money(order.total)}</strong></div><button className="primary-btn wide" onClick={onClose}>{outcome.button} <ArrowRight size={16} /></button></div></div></div>
}

function OrdersPage({ onNotice, onCancellationStart, onCancellationSuccess }: { onNotice: (s: string) => void; onCancellationStart: () => void; onCancellationSuccess: (order: Order) => void }) {
  const page = useRef<HTMLElement>(null)
  const orders = useQuery({ queryKey: queryKeys.orders, queryFn: () => api<Order[]>('/orders/') })
  const [tracking, setTracking] = useState<number | null>(null)
  const [trackingData, setTrackingData] = useState<{status: string; created_at: string; status_updated_at: string} | null>(null)
  const [cancelOrder, setCancelOrder] = useState<Order | null>(null)
  const [conversationId, setConversationId] = useState<number | null>(null)
  const qc = useQueryClient()
  const steps = ['PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED']
  useEffect(() => {
    const current = orders.data?.find(order => order.id === tracking)
    if (current) setTrackingData(previous => previous && previous.status !== current.status
      ? { ...previous, status: current.status }
      : previous)
  }, [orders.data, tracking])
  useGSAP(() => { const line = trackingData ? page.current?.querySelector<HTMLElement>('.tracking-line') : null; if (!line || !trackingData) return; const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches; const current = Math.max(0, steps.indexOf(trackingData.status)); gsap.fromTo(line, { scaleX: 0 }, { scaleX: current / (steps.length - 1), duration: reduced ? 0 : 0.45, ease: 'power2.out', transformOrigin: 'left center' }) }, { scope: page, dependencies: [tracking, trackingData?.status], revertOnUpdate: true })
  async function track(id: number) { if (tracking === id) { setTracking(null); return }; try { const d = await api<{status: string; created_at: string; status_updated_at: string}>(`/orders/${id}/track/`); setTracking(id); setTrackingData(d) } catch (e) { onNotice(errorText(e)) } }
  async function cancel() { if (!cancelOrder) return; onCancellationStart(); try { let cid = conversationId; if (!cid) { const c = await post<Conversation>('/conversations/', { title: `Cancel order #${cancelOrder.id}` }); cid = c.id; setConversationId(cid) }; const p = await post<{pending_action_id: number}>(`/conversations/${cid}/orders/${cancelOrder.id}/cancellation-previews/`); const r = await post<{order: Order}>(`/conversations/${cid}/pending-actions/${p.pending_action_id}/confirm-cancellation/`); if (r.order.status !== 'CANCELLED') throw new Error('Cancellation could not be confirmed. Refresh My Orders to check the current status.'); setCancelOrder(null); if (tracking === r.order.id) { setTracking(null); setTrackingData(null) }; onCancellationSuccess(r.order); await qc.invalidateQueries({ queryKey: queryKeys.orders }) } catch (e) { setCancelOrder(null); onNotice(errorText(e)) } }
  return <section ref={page} className="orders-page"><div className="page-heading"><div><span className="eyebrow">FROM OUR KITCHEN TO YOUR DOOR</span><h1>My orders</h1><p>Every good meal has a story. Here are yours.</p></div></div>{orders.isLoading ? <div className="order-skeleton" /> : orders.error ? <div className="empty-state"><CircleHelp /><h3>Orders aren’t available</h3><p>{errorText(orders.error)}</p></div> : orders.data?.length ? <div className="orders-list">{orders.data.map(o => <article key={o.id} className="order-card"><div className="order-card-top"><div className="order-restaurant-icon"><ChefHat size={19} /></div><div className="order-title"><h3>{o.restaurant_name}</h3><span>Order #{o.id} · {new Date(o.created_at).toLocaleDateString()}</span></div><span className={`status-badge status-${o.status.toLowerCase()}`}><i />{o.status.replaceAll('_', ' ')}</span></div><div className="order-card-body"><div className="order-items-text">{o.items?.map(i => `${i.quantity} × ${i.dish_name_snapshot}`).join(' · ') || 'Order details'}</div><strong>{money(o.total)}</strong></div><div className="order-actions"><button className="soft-btn" onClick={() => void track(o.id)}><MapPin size={14} />{tracking === o.id ? 'Hide tracking' : 'Track order'}</button>{['PLACED','ACCEPTED'].includes(o.status) && <button className="text-btn" onClick={() => setCancelOrder(o)}>Cancel order</button>}</div>{tracking === o.id && trackingData && shouldShowDeliveryTimeline(o.status, trackingData.status) && <div className="tracking"><div className="tracking-line" />{steps.map((s, i) => <div className={`tracking-step ${steps.indexOf(trackingData.status) >= i ? 'tracking-done' : ''}`} key={s}><span>{steps.indexOf(trackingData.status) >= i ? <Check size={12} /> : null}</span><small>{s.replaceAll('_', ' ')}</small></div>)}</div>}</article>)}</div> : <div className="orders-empty"><div className="empty-illustration">♡</div><span className="eyebrow">YOUR NEXT GOOD MEAL STARTS HERE</span><h2>No orders just yet.</h2><p>When you find something delicious, your order will be waiting here.</p></div>}{cancelOrder && <div className="modal-overlay"><div className="checkout-modal confirm-cancel"><span className="eyebrow">CHANGE OF PLANS?</span><h2>Cancel this order?</h2><p>We’ll ask the restaurant to stop preparing your order. This may no longer be possible if it has progressed.</p><div className="cancel-order-summary"><strong>{cancelOrder.restaurant_name}</strong><span>Order #{cancelOrder.id} · {money(cancelOrder.total)}</span></div><div className="checkout-actions"><button className="soft-btn" onClick={() => setCancelOrder(null)}>Keep my order</button><button className="danger-btn" onClick={() => void cancel()}>Confirm cancellation</button></div></div></div>}</section>
}

function ProfilePage() {
  const qc = useQueryClient(); const profile = useQuery({ queryKey: queryKeys.profile, queryFn: () => api<Profile>('/profile/') }); const [saved, setSaved] = useState(false); const [error, setError] = useState('')
  async function submit(e: FormEvent<HTMLFormElement>) { e.preventDefault(); setSaved(false); setError(''); const f = Object.fromEntries(new FormData(e.currentTarget).entries()) as Record<string,string>; try { await api('/profile/', { method: 'PATCH', body: JSON.stringify({ first_name: f.first_name, last_name: f.last_name, email: f.email, phone_number: f.phone_number, address: f.address, city: f.city, diet: f.diet, budget: f.budget || '0', allergens: f.allergens.split(',').map(x => x.trim()).filter(Boolean) }) }); await qc.invalidateQueries({ queryKey: queryKeys.profile }); setSaved(true) } catch (e) { setError(errorText(e)) } }
  if (!profile.data) return <div className="profile-page"><div className="order-skeleton" /></div>
  const p = profile.data
  return <section className="profile-page"><div className="page-heading"><div><span className="eyebrow">MAKE IT YOURS</span><h1>Your profile</h1><p>Help Genie find meals that fit your life.</p></div></div><form className="profile-form" onSubmit={submit}><div className="profile-form-section"><h3>About you</h3><div className="form-grid"><label>First name<input name="first_name" defaultValue={p.first_name} /></label><label>Last name<input name="last_name" defaultValue={p.last_name} /></label><label>Email<input name="email" type="email" defaultValue={p.email} /></label><label>Phone number<input name="phone_number" defaultValue={p.phone_number} /></label></div></div><div className="profile-form-section"><h3>Delivery details</h3><div className="form-grid"><label className="grid-span">Address<textarea name="address" defaultValue={p.address} /></label><label>City<input name="city" defaultValue={p.city} /></label></div></div><div className="profile-form-section"><h3>Your food preferences</h3><div className="form-grid"><label>Diet<select name="diet" defaultValue={p.diet}><option value="veg">Vegetarian</option><option value="jain">Jain</option><option value="eggetarian">Eggetarian</option><option value="nonveg">Non-vegetarian</option></select></label><label>Budget per dish (₹)<input name="budget" type="number" min="0" step="1" defaultValue={Number(p.budget) || ''} placeholder="No limit" /></label><label className="grid-span">Allergens <small>Separate each with a comma</small><input name="allergens" defaultValue={p.allergens.join(', ')} placeholder="Peanuts, shellfish…" /></label></div></div>{saved && <p className="success-inline"><CheckCircle2 size={16} /> Your preferences are saved.</p>}{error && <p className="form-error" role="alert">{error}</p>}<div className="profile-submit"><button className="primary-btn">Save preferences <ArrowRight size={16} /></button></div></form></section>
}
