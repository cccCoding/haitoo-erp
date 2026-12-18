import {test} from 'node:test'
import assert from 'node:assert/strict'
import {templateImage} from '../src/imageFormat.ts'

test('模板封面和尺码图并行上传时按内容识别格式，保留原始字节', async () => {
  const webp = Buffer.from('UklGRiQAAABXRUJQVlA4IBgAAAAwAQCdASoBAAEAAUAmJaQAA3AA/v02aAA=', 'base64')
  const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGAAAAAEAAH2FzhVAAAAAElFTkSuQmCC', 'base64')
  const [cover, chart] = await Promise.all([
    templateImage(new File([webp], 'cover.jpg', {type:'image/jpeg'})),
    templateImage(new File([png], 'chart.png', {type:'image/png'})),
  ])
  assert.equal(cover.type, 'image/webp')
  assert.equal(chart.type, 'image/png')
  assert.deepEqual(Buffer.from(await cover.arrayBuffer()), webp)
  assert.deepEqual(Buffer.from(await chart.arrayBuffer()), png)
})

test('伪装成 JPG 的未知格式在申请上传前提示文件名', async () => {
  await assert.rejects(templateImage(new File(['bad'], 'chart.jpg', {type:'image/jpeg'})), /chart.jpg/)
})
