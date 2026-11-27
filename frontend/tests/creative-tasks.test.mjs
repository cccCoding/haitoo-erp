import assert from 'node:assert/strict'
import test from 'node:test'
import { creativeSourceFolder, creativeTaskLabel } from '../src/creative-tasks.ts'

test('only a batch entirely from the same creative folder can be linked', () => {
  const roses = { source: { folderId: 12 } }
  const orchids = { source: { folderId: 13 } }
  const local = {}
  assert.equal(creativeSourceFolder([roses, { ...roses }]), 12)
  assert.equal(creativeSourceFolder([roses, orchids]), null)
  assert.equal(creativeSourceFolder([roses, local]), null)
  assert.equal(creativeSourceFolder([local, roses]), null)
  assert.equal(creativeSourceFolder([]), null)
})

test('the label distinguishes separate assignments for the same folder', () => {
  const folder_path = '花纹 / 花卉 / 玫瑰'
  assert.equal(creativeTaskLabel({ id: 42, name: '春季印花', folder_path }), '#42 · 春季印花 · 花纹 / 花卉 / 玫瑰')
  assert.equal(creativeTaskLabel({ id: 43, name: '秋季印花', folder_path }), '#43 · 秋季印花 · 花纹 / 花卉 / 玫瑰')
})
