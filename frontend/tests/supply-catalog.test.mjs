import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createSupplyRequestScope, createSupplySubmissionKeys, emptySupplyStrategy, supplyExpiryInput, supplyExpiryPayload, supplyFileStatus, supplyStrategyPayload, supplyTime, supplyTitleDiagnostics, unfinishedSupplyJob, validateSupplyStrategy } from '../src/supply-catalog.ts'
const valid = () => ({ ...emptySupplyStrategy(), name: '日常女装', category_catalog_id: 1, category_name: 'Dresses', template_id: 1, price: '39.90' })

test('已完成任务的标题兜底仍展示具体失败原因，保留其他提示', () => {
  const result = supplyTitleDiagnostics({ title: 'Gaun Wanita', title_source: 'fallback', title_warnings: [
    '已使用马来语兜底标题', 'AI 标题生成失败：标题遗漏选定词组：Corak Bunga',
    'AI 标题生成失败：标题遗漏选定词组：Corak Bunga', '按首图描述，请核对其他 SKU'] })
  assert.equal(result.isFallback, true)
  assert.equal(result.sourceLabel, '兜底标题')
  assert.equal(result.error, '标题遗漏选定词组：Corak Bunga')
  assert.deepEqual(result.warnings, ['已使用马来语兜底标题', '按首图描述，请核对其他 SKU'])
})

test('历史兜底可从提示识别，缺少原因时明确说明，不把未知来源当作 AI 成功', () => {
  const legacy = supplyTitleDiagnostics({ title: 'Gaun', title_warnings: ['已使用马来语兜底标题'] })
  assert.equal(legacy.isFallback, true)
  assert.equal(legacy.error, '历史记录未保存具体失败原因')
  assert.equal(supplyTitleDiagnostics({ title: 'Gaun' }).sourceLabel, '标题来源未记录')
  assert.equal(supplyTitleDiagnostics({}).sourceLabel, '等待生成')
  assert.equal(supplyTitleDiagnostics({ title_source: 'ai' }).error, '')
})

test('货盘策略不再保存或发送附加标题要求，包括编辑旧策略', () => {
  assert.equal('title_requirements' in emptySupplyStrategy(), false)
  const payload = supplyStrategyPayload({ ...valid(), title_requirements: '旧标题要求' })
  assert.equal('title_requirements' in payload, false)
})

test('Supply title markets default legacy strategies to MY and preserve ID in payloads', () => {
  assert.equal(emptySupplyStrategy().title_site, 'MY')
  const legacy = valid()
  delete legacy.title_site
  assert.equal(supplyStrategyPayload(legacy).title_site, 'MY')
  for (const title_site of ['MY', 'ID']) {
    const form = { ...valid(), title_site }
    assert.equal(supplyStrategyPayload(form).title_site, title_site)
    assert.equal(validateSupplyStrategy(form, 2), '')
  }
  assert.match(validateSupplyStrategy({ ...valid(), title_site: 'SG' }, 2), /词库站点/)
})

test('Expiry editing uses Hong Kong time across day boundaries and validates calendar dates', () => {
  const expiry = Date.parse('2027-01-31T16:00:37Z')
  assert.equal(supplyExpiryInput(expiry), '2027-02-01T00:00:37')
  assert.equal(supplyExpiryPayload(supplyExpiryInput(expiry)), '2027-01-31T16:00:37.000Z')
  assert.equal(supplyExpiryPayload('2028-02-29T12:30'), '2028-02-29T04:30:00.000Z')
  assert.equal(supplyExpiryInput(null), '')
  for (const value of ['', 'not a date', '2027-02-29T12:30', '2027-04-31T12:30', '2027-01-01T24:00', '0000-01-01T00:00']) {
    assert.equal(supplyExpiryPayload(value), null, value)
  }
})

test('New strategies filter infringement and legacy payloads preserve unrestricted selection', () => {
  assert.equal(emptySupplyStrategy().infringement_filter, 'exclude')
  const legacy = valid()
  delete legacy.infringement_filter
  assert.equal(supplyStrategyPayload(legacy).infringement_filter, 'include')
  for (const mode of ['exclude', 'include', 'only']) {
    const form = {...valid(), infringement_filter: mode}
    assert.equal(supplyStrategyPayload(form).infringement_filter, mode)
    assert.equal(validateSupplyStrategy(form, 2), '')
  }
  assert.match(validateSupplyStrategy({...valid(), infringement_filter:'invalid'}, 2), /侵权筛选/)
})

test('Statistics refreshes and closed dialogs reject late responses independently', async () => {
  const statistics = createSupplyRequestScope(), detail = createSupplyRequestScope()
  const oldStatistics = statistics.start(), activeDetail = detail.start()
  let resolveOld
  const lateResponse = new Promise(resolve => { resolveOld = resolve }).then(() => oldStatistics.isCurrent())
  const newStatistics = statistics.start()
  resolveOld()
  assert.equal(await lateResponse, false)
  assert.equal(oldStatistics.signal.aborted, true)
  assert.equal(newStatistics.isCurrent(), true)
  assert.equal(activeDetail.isCurrent(), true)
  detail.invalidate()
  assert.equal(activeDetail.signal.aborted, true)
  assert.equal(activeDetail.isCurrent(), false)
  assert.equal(newStatistics.isCurrent(), true)
  statistics.invalidate()
  assert.equal(newStatistics.isCurrent(), false)
})

test('Supply quantities and expanded row capacity are independently enforced', () => {
  assert.equal(validateSupplyStrategy({ ...valid(), sku_count: 9, link_count: 50 }, 8), '')
  assert.match(validateSupplyStrategy({ ...valid(), link_count: 51 }, 1), /10–50/)
  assert.match(validateSupplyStrategy({ ...valid(), sku_count: 4 }, 1), /5–9/)
  assert.match(validateSupplyStrategy({ ...valid(), sku_count: 9, link_count: 50 }, 12), /4,994/)
  assert.equal(validateSupplyStrategy({ ...valid(), sku_count: 9, link_count: 50 }, 11), '')
})
test('Supply prices, inventory, and mandatory category attributes are checked', () => {
  assert.match(validateSupplyStrategy({ ...valid(), price: 'NaN' }, 8), /售价/)
  assert.match(validateSupplyStrategy({ ...valid(), stock: 0.5 }, 8), /库存/)
  assert.match(validateSupplyStrategy(valid(), 8, [{ field: 'material', label: '材质', required: true }]), /材质/)
  assert.equal(validateSupplyStrategy({ ...valid(), attributes: { material: 'Cotton' } }, 8, [{ field: 'material', required: true }]), '')
})
test('Uncertain submit retries reuse an idempotency key, successful submissions do not', () => {
  let value = 0
  const keys = createSupplySubmissionKeys(() => `key-${++value}`)
  assert.equal(keys.forStrategy(1), 'key-1')
  assert.equal(keys.forStrategy(1), 'key-1')
  assert.equal(keys.forStrategy(2), 'key-2')
  keys.complete()
  assert.equal(keys.forStrategy(2), 'key-3')
})
test('Editing a persisted strategy does not send read-only metadata to a strict API', () => {
  const payload = supplyStrategyPayload({ ...valid(), name: ' 策略 ', id: 12, created_at: 1234, user_id: 9 })
  assert.equal(payload.name, '策略')
  assert.equal(payload.price, '39.90')
  assert.equal('id' in payload, false)
  assert.equal('created_at' in payload, false)
  assert.equal('user_id' in payload, false)
})
test('Download status distinguishes expiry, completion, and unfinished states', () => {
  const now = Date.parse('2026-10-14T00:00:00Z')
  assert.equal(supplyFileStatus({ state: 'completed', file_expired: true }, now), '文件已过期')
  assert.equal(supplyFileStatus({ state: 'completed', output_expires_at: '2026-10-13T00:00:00Z' }, now), '文件已过期')
  assert.equal(supplyFileStatus({ state: 'completed', output_expires_at: '2026-10-15T00:00:00Z' }, now), '可下载')
  assert.equal(supplyFileStatus({ state: 'running' }, now), '')
  assert.equal(unfinishedSupplyJob({ state: 'retry_wait' }), true)
  assert.equal(unfinishedSupplyJob({ state: 'cancelled' }), false)
  assert.equal(supplyTime(null), '—')
  assert.equal(supplyTime('not a date'), '—')
})

test('混合抽取保留来源，旧版我的标题沿用个人来源', () => {
  const personal = { title: 'Gaun Wanita', title_source: 'my_titles' }
  assert.equal(supplyTitleDiagnostics(personal).sourceLabel, '个人标题')
  assert.equal(supplyTitleDiagnostics({ ...personal, title_origin: 'template' }).sourceLabel, '模板标题')
})
