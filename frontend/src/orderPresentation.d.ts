import type { Order } from './api'

export function shouldShowDeliveryEta(
  outcomeKind: 'placed' | 'cancelled',
  orderStatus: string,
): boolean

export function shouldShowDeliveryTimeline(
  orderStatus: string,
  trackingStatus: string,
): boolean

export function orderOutcomeText(
  kind: 'placed' | 'cancelled',
  order: Order,
): { eyebrow: string; title: string; message: string; button: string }
