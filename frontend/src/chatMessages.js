let nextOptimisticId = 0

export function createOptimisticMessage(content, conversationId, baselineMessages = [], baselineKnown = true, createdAt = Date.now()) {
  const message = {
    id: -(++nextOptimisticId),
    role: 'user',
    content,
    created_at: new Date(createdAt).toISOString(),
  }
  return {
    message,
    conversationId,
    baselineIds: baselineMessages.map(item => item.id),
    baselineKnown,
    status: 'sending',
  }
}

export function findPersistedOptimistic(pending, serverMessages) {
  return serverMessages.find(message =>
    message.id > 0
    && message.role === 'user'
    && message.content === pending.message.content
    && (pending.baselineKnown
      ? !pending.baselineIds.includes(message.id)
      : Date.parse(message.created_at) >= Date.parse(pending.message.created_at) - 2000),
  ) ?? null
}

export function mergeChatMessages(serverMessages, pendingMessages, conversationId) {
  const visibleOptimistic = pendingMessages
    .filter(pending => pending.conversationId === conversationId)
    .filter(pending => !findPersistedOptimistic(pending, serverMessages))
    .map(pending => pending.message)
  const messages = new Map()
  for (const message of [...serverMessages, ...visibleOptimistic]) messages.set(message.id, message)
  return [...messages.values()]
}

export function reconcileMessages(...groups) {
  const messages = new Map()
  for (const group of groups) for (const message of group) messages.set(message.id, message)
  return [...messages.values()]
}

export function reconcileSuccessfulMessage(previousMessages, optimisticId, persistedMessages) {
  return reconcileMessages(
    previousMessages.filter(message => message.id !== optimisticId),
    persistedMessages,
  )
}

export function markOptimisticUncertain(pendingMessages, optimisticId) {
  return pendingMessages.map(pending => pending.message.id === optimisticId
    ? { ...pending, status: 'uncertain' }
    : pending)
}

export function removeOptimisticMessage(pendingMessages, optimisticId) {
  return pendingMessages.filter(pending => pending.message.id !== optimisticId)
}

export function moveOptimisticMessage(pendingMessages, optimisticId, conversationId) {
  return pendingMessages.map(pending => pending.message.id === optimisticId
    ? { ...pending, conversationId, baselineIds: [], baselineKnown: true }
    : pending)
}
