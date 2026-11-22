# AI 图片 WebP 和 JPG 体积对比

分两步执行：服务器只导出链接文件，本机下载图片并转换。两个脚本均不会修改数据库或上传、删除 R2 对象。

## 第一步：腾讯云服务器导出链接

在服务器项目根目录执行，复用 API 容器的数据库配置。通过标准输入运行当前脚本，无需重建或重启服务：

```sh
mkdir -p output
sudo ./deploy/tencent.sh exec -T api python - --count 1000 \
  < backend/scripts/sample_ai_images.py > output/ai-image-links.json
```

标准输出只包含 JSON，进度写入标准错误。重定向文件保存在服务器宿主机。也可用脚本的 `--output` 参数写入容器内指定路径；该文件已存在时会拒绝覆盖。

抽样范围是数据库现存 AI 任务结果，包含各任务类型、已采用与未采用图片。按唯一桶/key 去重，做蓄水池随机抽样；不在数据库执行随机排序。固定任务上界并按页查询，每页结束释放数据库连接。可用 `--company-id` 限定公司，`--seed` 设置随机种子。

做 PNG 转 JPG 对比时，在导出命令的 `--count` 后增加 `--png-only`。脚本只对现有结果中扩展名为 `.png` 且已登记的媒体类型相符的对象抽样。已转成 WebP 的任务结果无法通过这个选项导出其原始 PNG。

已永久保存的直存结果优先导出正式桶链接；未保存结果导出未过期候选桶链接。历史转存结果导出正式桶链接，第三方临时链接不纳入样本。脚本只查数据库，不向 R2 发起 HEAD、GET 或列表请求，因此文件是否真实存在由本机下载验证。少于指定数量时仍输出清单并返回非零退出码，不隐瞒样本不足。

链接文件保存随机种子、抽样总体数量、任务与公司 ID、对象位置和公网 URL，不包含数据库或 R2 密钥。相同种子只对相同查询结果可复现，严格复现实验应保留链接文件。候选链接可能随后过期，建议导出后及时下载。

将服务器上的 `output/ai-image-links.json` 下载到本机项目的 `output/ai-image-links.json`。

## 第二步：本机下载并转换

在本机项目根目录执行，使用项目虚拟环境，不需要生产数据库或 R2 凭据：

```sh
/Users/rock/codespace/haitoo-erp/.venv/bin/python backend/scripts/compare_ai_webp.py \
  --input output/ai-image-links.json \
  --output output/ai-webp-benchmark \
  --quality 90
```

也支持每行一个 HTTPS 图片链接的 UTF-8 文本文件，替换 `--input` 即可。重复链接会被拒绝。依赖为已有项目环境中的 httpx 和 Pillow。

对同一批链接生成 JPG 时，使用 `--format jpg --output output/ai-jpg-benchmark`。用 `--png-only` 导出的清单会按图片内容校验 PNG。普通清单和本地文件也可在转换时显式加上 `--png-only`。

```sh
/Users/rock/codespace/haitoo-erp/.venv/bin/python backend/scripts/compare_ai_webp.py \
  --local-files ~/Desktop/22.webp ~/Desktop/23.webp ~/Desktop/24.webp \
  --format jpg --quality 90
```

脚本在本机串行下载并转换，HTTP 临时失败最多尝试 3 次，单次下载限制 32 MiB。1000 张、每张 2 MiB 时，原图约占 1.95 GiB，另需预留转换结果的空间。下载失败或图片损坏不会中断其他样本；失败项进入 CSV，脚本最终返回非零退出码。不自动补抽链接，避免改变固定样本。

两种格式默认 `quality=90`，保留像素尺寸和 ICC 配置，按 EXIF 修正方向。WebP 使用 `method=4` 并保留透明度。JPG 使用 `4:4:4` 色度采样和优化编码，透明区域铺白底。多帧图片报失败。转换后比原图更大的文件也保留并计数。总压缩率按成功样本的合计大小计算，负值表示体积增大。脚本验证可解码和尺寸，视觉质量仍需人工检查。

输出目录包含：

- `originals/`：链接模式下载的原图及 SHA-256 校验文件。本地模式直接读取输入文件。
- `webp/` 或 `jpg/`：按输入顺序编号的转换结果。
- `comparison.csv`：逐图大小、压缩率、编码时间，以及失败阶段和异常类型。
- `summary.json`：成功/失败数量、原图和转换后的合计和平均大小、转换后的中位数与 P95、未变小数量、编码耗时和编码器版本。
- `run.json`：固定实验链接或本地文件路径及编码参数，供续跑核对。

CSV/JSON 的大小使用字节，终端显示 KiB/MiB。编码耗时不包含下载，不用于估算服务器下载带宽。

下载中断或部分失败后，用相同参数追加 `--resume`：

```sh
/Users/rock/codespace/haitoo-erp/.venv/bin/python backend/scripts/compare_ai_webp.py \
  --input output/ai-image-links.json \
  --output output/ai-webp-benchmark \
  --quality 90 --resume
```

续跑会校验下载缓存的 SHA-256，跳过有效缓存，重新转换并更新报告。本地模式会重新读取指定文件。默认拒绝非空输出目录；换输入或编码参数时请使用新的输出目录。

## 本机测试环境导出

只验证本机测试数据时，将第一步的 `sudo ./deploy/tencent.sh` 换为 `./deploy/local.sh`，读取的是本机容器配置，不是生产配置。
