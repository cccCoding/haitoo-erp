import assert from 'node:assert/strict'
import test from 'node:test'
import { printFitSecondStage } from '../src/creative-materials.ts'

const image = (id) => ({ id, name: `参考图 ${id}`, image_url: `https://example.test/${id}.png`, folderId: 10 })

test('omits the second stage when all reference selections are cleared', () => {
  assert.equal(printFitSecondStage({}, '上次填写的提示词'), null)
})

test('maps selected references to their own library IDs and trims the prompt', () => {
  assert.deepEqual(printFitSecondStage({ backgrounds: image(2) }, '  户外背景  '),
    { prompt: '户外背景', background_image_id: 2 })
  assert.deepEqual(printFitSecondStage({ poses: image(3), backgrounds: image(2), models: image(1) }, ' 商品展示 '),
    { prompt: '商品展示', model_image_id: 1, background_image_id: 2, pose_image_id: 3 })
  assert.equal(printFitSecondStage({ poses: image(3) }, '   ').prompt, '')
})
