import type { Message } from './api'

export type OptimisticMessage = {
  message: Message
  conversationId: number | null
  baselineIds: number[]
  baselineKnown: boolean
  status: 'sending' | 'uncertain'
}

export function createOptimisticMessage(
  content: string,
  conversationId: number | null,
  baselineMessages?: Message[],
  baselineKnown?: boolean,
  createdAt?: number,
): OptimisticMessage
export function findPersistedOptimistic(pending: OptimisticMessage, serverMessages: Message[]): Message | null
export function mergeChatMessages(serverMessages: Message[], pendingMessages: OptimisticMessage[], conversationId: number | null): Message[]
export function reconcileMessages(...groups: Message[][]): Message[]
export function reconcileSuccessfulMessage(previousMessages: Message[], optimisticId: number, persistedMessages: Message[]): Message[]
export function markOptimisticUncertain(pendingMessages: OptimisticMessage[], optimisticId: number): OptimisticMessage[]
export function removeOptimisticMessage(pendingMessages: OptimisticMessage[], optimisticId: number): OptimisticMessage[]
export function moveOptimisticMessage(pendingMessages: OptimisticMessage[], optimisticId: number, conversationId: number): OptimisticMessage[]
