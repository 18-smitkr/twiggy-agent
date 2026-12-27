export const DELIVERY_ADDRESS_REQUIRED_MESSAGE: string
export function isMissingDeliveryAddressNotice(content: string): boolean
export function isDeliveryAddressMissing(profile?: { address?: string | null }): boolean
