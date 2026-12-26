export function shouldShowDeliveryEta(outcomeKind, orderStatus) {
  return outcomeKind === 'placed' && orderStatus !== 'CANCELLED'
}

export function shouldShowDeliveryTimeline(orderStatus, trackingStatus) {
  return orderStatus !== 'CANCELLED' && trackingStatus !== 'CANCELLED'
}

export function orderOutcomeText(kind, order) {
  if (kind === 'cancelled') {
    return {
      eyebrow: 'CHANGE OF PLANS, CONFIRMED',
      title: 'Order cancelled.',
      message: `Order #${order.id} at ${order.restaurant_name} has been cancelled.`,
      button: 'Close',
    }
  }
  return {
    eyebrow: 'IT’S OFFICIALLY ON ITS WAY',
    title: 'Order placed with love.',
    message: `Your order #${order.id} is confirmed at ${order.restaurant_name}.`,
    button: 'Lovely, thank you',
  }
}
