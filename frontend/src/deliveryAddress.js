export const DELIVERY_ADDRESS_REQUIRED_MESSAGE =
  'Add a delivery address in Profile settings before placing your order.'

export function isMissingDeliveryAddressNotice(content) {
  return content === DELIVERY_ADDRESS_REQUIRED_MESSAGE
}

export function isDeliveryAddressMissing(profile) {
  return typeof profile?.address !== 'string' || profile.address.trim().length === 0
}
