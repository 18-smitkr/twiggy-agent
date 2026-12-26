import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const testDirectory = dirname(fileURLToPath(import.meta.url))
const css = readFileSync(join(testDirectory, '../src/styles.css'), 'utf8')
const html = readFileSync(join(testDirectory, '../index.html'), 'utf8')

test('mobile sidebar stays within dynamic viewport and reserves safe areas', () => {
  assert.match(html, /name="viewport"[^>]*viewport-fit=cover/)
  assert.match(css, /\.workspace\s*\{[^}]*height:\s*100vh;[^}]*height:\s*100dvh;[^}]*max-height:\s*100dvh;/s)
  assert.match(css, /\.sidebar\s*\{[^}]*height:\s*100vh;[^}]*height:\s*100dvh;[^}]*max-height:\s*100dvh;/s)
  assert.match(css, /padding-top:\s*calc\(22px\s*\+\s*env\(safe-area-inset-top/)
  assert.match(css, /padding-bottom:\s*calc\(13px\s*\+\s*env\(safe-area-inset-bottom/)
  assert.match(css, /padding-left:\s*calc\(14px\s*\+\s*env\(safe-area-inset-left/)
  assert.match(css, /padding-right:\s*calc\(14px\s*\+\s*env\(safe-area-inset-right/)
})

test('only recent conversation history scrolls inside the sidebar', () => {
  assert.match(css, /\.sidebar\s*\{[^}]*overflow:\s*hidden;/s)
  assert.match(css, /\.history-list\s*\{[^}]*flex:\s*1 1 0;[^}]*min-height:\s*0;[^}]*overflow-x:\s*hidden;[^}]*overflow-y:\s*auto;/s)
  assert.match(css, /\.sidebar > \.sidebar-bottom\s*\{\s*flex:\s*0 0 auto;/)
})

test('conversation rows use a shared compact top-aligned layout at every viewport size', () => {
  const sharedHistory = css.slice(css.indexOf('.history-list {'), css.indexOf('.workspace-main {'))
  assert.match(sharedHistory, /\.history-list\s*\{[^}]*align-content:\s*start;[^}]*grid-auto-rows:\s*44px;[^}]*gap:\s*0;/s)
  assert.match(sharedHistory, /\.history-item\s*\{[^}]*height:\s*44px;[^}]*min-height:\s*44px;/s)

  const mobileRules = css.slice(css.lastIndexOf('@media (max-width: 700px)'))
  assert.doesNotMatch(mobileRules, /\.history-list\s*\{[^}]*\b(?:align-content|grid-auto-rows|gap|height|min-height)\s*:/s)
  assert.doesNotMatch(mobileRules, /\.history-item\s*\{[^}]*\b(?:height|min-height|margin|padding)\s*:/s)
})
