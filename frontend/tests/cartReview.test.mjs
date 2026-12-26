import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { URL } from 'node:url'
import { cartReviewState } from '../src/cartReview.js'

test('empty bag keeps review disabled and explains how to enable it', () => {
  assert.deepEqual(cartReviewState({ items: [] }), {
    disabled: true,
    label: 'Add a dish to review order',
  })
})

test('non-empty bag restores the normal review action', () => {
  assert.deepEqual(cartReviewState({ items: [{ id: 1 }] }), {
    disabled: false,
    label: 'Review order',
  })
})

test('loading bag stays disabled until item state is known', () => {
  assert.deepEqual(cartReviewState(undefined), {
    disabled: true,
    label: 'Loading your bag…',
  })
})

test('empty bag review button has a visibly muted disabled style', async () => {
  const css = await readFile(new URL('../src/styles.css', import.meta.url), 'utf8')
  assert.match(
    css,
    /\.desktop-cart-foot \.primary-btn:disabled\s*\{[^}]*background:#e8e6df[^}]*color:#77776f/s,
  )
})
