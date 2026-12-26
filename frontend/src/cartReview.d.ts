export type CartReviewState = {
  disabled: boolean
  label: string
}

export function cartReviewState(
  cart: { items?: readonly unknown[] } | undefined,
): CartReviewState
