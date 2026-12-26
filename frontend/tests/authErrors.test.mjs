import assert from 'node:assert/strict'
import test from 'node:test'
import { registrationErrors } from '../src/authErrors.js'

test('registration password validation stays under its matching field', () => {
  const error = new Error('Request failed (400)')
  error.body = { password: ['The password is too similar to the username.'] }

  assert.deepEqual(registrationErrors(error), {
    fieldErrors: { password: 'The password is too similar to the username.' },
    formError: '',
  })
})

test('multiple registration field errors are mapped separately', () => {
  const error = new Error('Request failed (400)')
  error.body = {
    username: ['This field is required.'],
    email: ['Enter a valid email address.'],
  }

  assert.deepEqual(registrationErrors(error), {
    fieldErrors: {
      username: 'This field is required.',
      email: 'Enter a valid email address.',
    },
    formError: '',
  })
})

test('non-field and unknown validation messages remain visible in the form error area', () => {
  const error = new Error('Request failed (400)')
  error.body = {
    non_field_errors: ['Registration is not available.'],
    delivery_latitude: ['Invalid location.'],
  }

  assert.deepEqual(registrationErrors(error), {
    fieldErrors: {},
    formError: 'Registration is not available. Invalid location.',
  })
})

test('errors without a validation body keep the generic request message', () => {
  assert.deepEqual(registrationErrors(new Error('Request failed (500)')), {
    fieldErrors: {},
    formError: 'Request failed (500)',
  })
})
