import test from 'node:test'
import assert from 'node:assert/strict'
import {
  DELIVERY_ADDRESS_REQUIRED_MESSAGE,
  isDeliveryAddressMissing,
  isMissingDeliveryAddressNotice,
} from '../src/deliveryAddress.js'

test('checkout requires a non-whitespace profile address but not coordinates', () => {
  assert.equal(isDeliveryAddressMissing({ address: '' }), true)
  assert.equal(isDeliveryAddressMissing({ address: ' \t\r\n ' }), true)
  assert.equal(isDeliveryAddressMissing({ address: '12 Test Road', delivery_latitude: null, delivery_longitude: null }), false)
})

test('only the known missing-address message displays the Profile settings action', () => {
  assert.equal(isMissingDeliveryAddressNotice(DELIVERY_ADDRESS_REQUIRED_MESSAGE), true)
  assert.equal(isMissingDeliveryAddressNotice('Your cart is unavailable.'), false)
})
