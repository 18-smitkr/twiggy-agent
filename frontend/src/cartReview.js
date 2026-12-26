export function cartReviewState(cart) {
  if (cart === undefined) {
    return { disabled: true, label: 'Loading your bag…' }
  }

  const hasItems = Array.isArray(cart.items) && cart.items.length > 0
  return {
    disabled: !hasItems,
    label: hasItems ? 'Review order' : 'Add a dish to review order',
  }
}
