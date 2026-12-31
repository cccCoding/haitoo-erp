# 海拓 AI 工作台（Haitoro）

多公司、多成员的 TikTok POD 运营系统 MVP。当前版本包含：

- FastAPI + MySQL 8 后端，包含 JWT 登录、公司/角色/店铺授权边界。
- 产品模板、印花贴合模拟任务、人工选图和商品草稿 API。
- Vue 3 运营端工作台，覆盖模板库、POD 工作台、任务与草稿。

登录接口 `/auth/login` 共用于运营端和超级管理员后台。同一 IP 自首次尝试起 60 秒内可登录 20 次；同一邮箱自首次密码失败起 15 分钟内可失败 5 次。下一次请求返回 HTTP 429 和 `Retry-After`，到期后自动恢复；成功登录会清除该邮箱的失败计数。计数存于 MySQL，多个 API worker 共用。

Docker 部署默认从内部代理获取客户端 IP：Cloudflare Tunnel 使用 `CF-Connecting-IP`，腾讯云 Nginx 使用其覆写的 `X-Real-IP`。直接运行后端时默认只使用连接地址。不要将 API 容器端口直接公开到互联网。

数据库标准：MySQL 不使用外键；关联字段以普通 ID 和索引保存，所有权限、存在性及删除限制由应用层校验。

妙手接入标准：妙手 App ID 和 App Secret 归属公司级妙手账号，密钥加密后存储；店铺是通过该账号 API 同步的资源，上架也使用公司级妙手账号调用 API。

## 部署方式

本机固定使用隔离测试环境，腾讯云固定使用服务器环境。各环境分别维护配置和数据卷。
所有 Compose 操作都通过仓库内的固定入口执行，避免遗漏参数创建重复环境：

| 环境 | 固定入口 | 环境文件 | 项目名 | Compose 配置 |
| --- | --- | --- | --- | --- |
| 本机测试 | `./deploy/local.sh` | `.env.local` | `haitoo-test` | `docker-compose.yml` + `docker-compose.local.yml` |
| 腾讯云 | `sudo ./deploy/tencent.sh` | `.env` | `haitorok` | `docker-compose.yml` + `docker-compose.tencent.yml` |

例如，本机执行 `./deploy/local.sh ps`，服务器执行 `sudo ./deploy/tencent.sh ps`。
脚本自动定位项目根目录，缺少文件时停止，并拒绝覆盖环境文件、项目名、配置文件及 profile。
脚本也会清除外部设置的 `COMPOSE_FILE`、`COMPOSE_PROJECT_NAME`、`COMPOSE_PROFILES`、
`COMPOSE_ENV_FILES`。后续通用运维示例采用本机入口；服务器执行时将入口替换为
`sudo ./deploy/tencent.sh`，其余参数相同。不要直接使用省略环境参数的 Compose 命令。

### 基础镜像源切换

如果构建在 `FROM python:3.12-slim` 处出现 `auth.docker.io` 连接超时，这是基础镜像仓库的网络问题，修改 pip 源不能解决。Python、Node、Nginx 和 MySQL 统一支持 `DOCKER_REGISTRY` 配置，默认值为 `docker.io`。仓库前缀不包含 `https://` 或结尾斜杠，需要提供对应的 `library` 镜像路径。

腾讯云 CVM 服务器可尝试腾讯云镜像源（是否可用以服务器网络和镜像源服务状态为准）：

```bash
sudo DOCKER_REGISTRY=mirror.ccs.tencentyun.com ./deploy/tencent.sh build
```

本机使用 DaoCloud 国内镜像源（是否可用以镜像源服务状态为准）：

```bash
DOCKER_REGISTRY=docker.m.daocloud.io ./deploy/local.sh build
```

要持续使用替代源，在对应环境文件中设置 `DOCKER_REGISTRY`：腾讯云编辑已有 `.env`，本机编辑已有 `.env.local`，保留其他配置。只在单次命令前设置变量时，仅该命令使用替代源；后续拉取 MySQL 或腾讯云入口 Nginx 时也需要相同变量。上述构建命令不会重启服务。Cloudflare Tunnel 仍使用原有镜像地址。

### 只修改前端时

本机日常调试优先使用 Vite 热更新，保存 Vue、CSS 等文件后即可更新页面，不需要每次构建 Docker 镜像。已有 `node_modules` 且依赖未变化时，直接运行下面命令；只有首次安装或 `package-lock.json` 变化时才在对应前端目录执行 `npm ci`。

本机运营端（后端继续使用已启动的本机测试容器）：

```bash
./deploy/local.sh stop web
VITE_API_URL=http://localhost:8001 npm --prefix frontend run dev -- --host 127.0.0.1 --port 5173 --strictPort
```

本机管理端：

```bash
./deploy/local.sh stop admin-web
VITE_API_URL=http://localhost:8001 npm --prefix frontend-admin run dev -- --host 127.0.0.1 --port 5174 --strictPort
```

使用 `http://localhost:5173`、`http://localhost:5174` 访问，与本机默认 CORS 配置保持一致。调试结束按 `Ctrl+C` 关闭 Vite，恢复本次停止的容器，例如运营端执行 `./deploy/local.sh start web`；管理端执行 `./deploy/local.sh start admin-web`。恢复的是原镜像，保留最新修改需按下述方式构建。

需要验证容器部署时，本机只更新运营端：

```bash
./deploy/local.sh build --pull=false web
./deploy/local.sh up -d --no-deps --no-build --pull never web
```

腾讯云服务器只更新运营端：

```bash
sudo ./deploy/tencent.sh build --pull=false web
sudo ./deploy/tencent.sh up -d --no-deps --no-build --pull never web
```

管理端将 `web` 替换为 `admin-web`。上述命令适用于依赖服务已运行、仅修改前端的情况；后端或迁移也有改动时，仍需更新对应服务。

两个前端 Dockerfile 已将 `package*.json` 和 `npm ci` 放在源码复制之前，依赖文件未变且缓存保留时可复用依赖层。不要在日常构建时使用 `--no-cache` 或清理构建缓存。日志中的 `load metadata` / `Head ... manifests` 是基础镜像元数据检查，不代表每次都完整下载 Node；即使使用 `--pull=false`，基础镜像缺失或缓存不足时仍可能联网，因此 Docker Hub 返回 EOF 时，本机调试可先使用上面的 Vite 流程。

### 本机隔离测试环境

本机测试使用独立的 `.env.local`、Compose 项目名和 MySQL 数据卷，不修改腾讯云服务器配置，也不要连接生产数据库。下面初始化命令仅供首次建立环境；已有 `.env.local` 时保留原文件和密钥，直接使用固定入口升级。首次建立时复制配置模板并生成随机密钥：

```bash
cp deploy/env/local.env.example .env.local
credential_key=$(openssl rand -hex 32)
sed -i '' "s/^MYSQL_ROOT_PASSWORD=$/MYSQL_ROOT_PASSWORD=$(openssl rand -hex 32)/" .env.local
sed -i '' "s/^MYSQL_PASSWORD=$/MYSQL_PASSWORD=$(openssl rand -hex 32)/" .env.local
sed -i '' "s/^SECRET_KEY=$/SECRET_KEY=$credential_key/" .env.local
sed -i '' "s/^CREDENTIAL_ENCRYPTION_KEY=$/CREDENTIAL_ENCRYPTION_KEY=$credential_key/" .env.local
chmod 600 .env.local
```

上面的 `sed -i ''` 适用于 macOS。启动和检查：

```bash
./deploy/local.sh up -d --build
./deploy/local.sh ps
```

运营端为 `http://localhost:5173`，管理端为 `http://localhost:5174`，API 文档为 `http://localhost:8001/docs`。首次启动空库后创建本机超级管理员：

```bash
./deploy/local.sh exec api python -m app.admin_cli create-super-admin \
  --email test-admin@example.com --name "本机管理员"
```

本地端口只绑定 `127.0.0.1`。不要加腾讯云的 `docker-compose.tencent.yml`，也不要启用 `cloudflare` profile。`VITE_API_URL` 是前端构建参数，修改后要重新执行 `up -d --build`。若需要测试图片上传，请在 `.env.local` 中填写**独立测试 R2 Bucket** 的配置，并为本地运营端域名设置 PUT CORS；留空时上传功能不可用。真实 AI、妙手、HubStudio 操作会调用外部服务，应使用测试账号和测试数据。若要导入线上数据，应先脱敏，并清除第三方凭据与待执行任务。

停止本机环境时使用相同的参数执行 `./deploy/local.sh down`；不要加 `-v`，否则会删除测试 MySQL 数据卷。

本机 Clash / Mihomo 等代理可能将公网图片域名解析成 `198.18.0.0/15` 或
`2001:2::/48` 网段的 Fake-IP。`docker-compose.local.yml` 仅为 API 和结果 Worker
开启 `IMAGE_DOWNLOAD_ALLOW_FAKE_IP`，允许通过这些域名下载图片，仍校验连接 IP
一致性、重定向和图片大小，并拒绝直接填写的保留 IP 及其他内网地址。
此模式信任本机代理的域名映射；应用默认关闭兼容开关，腾讯云配置不启用它。
直接使用虚拟环境运行本机后端时，可按需设置 `IMAGE_DOWNLOAD_ALLOW_FAKE_IP=true`。

两个密码必须是至少 32 个字符的十六进制随机字符串。MySQL 只监听 Compose
内部网络的 `3306` 端口，不映射到宿主机；API 和 Worker 使用应用密码连接数据库。
第三方凭据使用 `CREDENTIAL_ENCRYPTION_KEY` 加密；未配置时沿用 `SECRET_KEY`。
已有凭据的加密密钥必须保持不变，更换登录用 `SECRET_KEY` 时仍需保留原加密密钥。

Compose 会以生产方式构建容器：API 使用两个 Uvicorn worker，两个 Vue 前端先由
Vite 生成静态文件，再由 Nginx 提供服务。`VITE_API_URL` 是前端构建参数，修改后
必须重新执行 `./deploy/local.sh up -d --build`，仅重启容器不会更新浏览器产物。
所有容器使用 Docker `json-file` 日志驱动，每个日志文件最多 10MB，并保留最近
5 个文件，避免长期运行产生的容器日志占满服务器磁盘。

产品库订单导入支持最大 30MB 的 XLSX 文件，压缩包内解压后内容合计不超过 150MB，
单次最多 20,000 条有效数据行。腾讯云 API 入口允许 31MB 请求体，为上传表单留出余量，
代理读取超时为 300 秒。修改限制后需要重新构建 API 并重建入口 Nginx 容器以生效。

产品库点击“数据统计”后会立即创建后台任务，由 `product-library-rankings-worker`
计算截至昨天的 7、15、30 天销量榜单与近 7 天销量档位。同一公司已有任务排队或运行时
复用该任务。任务提交时固定香港本地统计日期；成功后替换当期快照，失败时保留旧快照。
Worker 重启后会恢复中断任务，并定期清理超过最近 30 个统计日的快照；不会自动生成榜单。
销量统计依赖 `product-library-rankings-worker` 服务正常运行。

### 产品库订单与统计

从产品库下载导入模板，填写必需的「数量」列，导入订单并分配店铺负责人后，点击「数据统计」生成榜单。数量填写每行完整平台 SKU（含尺码）的销售件数；同订单不同尺码相加，重导仅覆盖文件内尺码的数量，未出现的尺码保留，重复导入不累加。

排行榜和榜单按公司、基础 SKU 汇总；订单数去重，销量累计，按销量降序排序。店铺多选仅汇总当前账号可见且选中的店铺，未选择表示全部可见店铺；榜单详情使用相同店铺范围及对应快照。

### 数据库迁移与服务更新

Compose 会先运行 `migrate` 服务，将数据库升级到代码要求的 Alembic 版本；成功后才启动依赖迁移的服务。API 和 Worker 自身只检查版本，不会在启动时建表或执行 DDL。

更新前备份数据库并保留原环境文件、密钥和数据卷。只构建和更新实际改动的服务，保留构建缓存；涉及数据库版本检查的后端服务应使用与迁移一致的代码。需要停写、数据清理或历史回填的发布，按该次发布单独提供的步骤执行，不能直接套用普通重启流程。迁移失败时停止后续启动操作，先修复问题。

已有环境的 MySQL 须已运行且完成初始化。以下两个命令都只构建和替换 `migrate`，不启动依赖，不重启 API、Worker 或入口。部署期间不要并行执行其他发布操作。

- `sync-migrate` 用于修复旧迁移容器。它分别从运行中的 API 和新迁移镜像只读查询数据库版本并与各自的 Alembic head 核对。版本不一致、无法连接或迁移正在运行时停止。成功后正式容器为 `Created`，未执行迁移或默认数据初始化。只修复容器时执行此命令即可。
- `migrate` 用于备份后的正式升级，会写入数据库。它重新创建正式迁移容器，等待执行结束并返回退出码，成功时为 `Exited (0)`。旧的 `run --rm migrate` 简写也走此流程。不要用 `start migrate` 重用旧镜像。全新环境仍使用完整启动流程初始化数据库。

本机测试环境只同步容器或正式升级，按需二选一：

```bash
./deploy/local.sh sync-migrate
# 正式升级才执行
# ./deploy/local.sh migrate
./deploy/local.sh ps -a migrate
```

腾讯云环境在服务器项目目录执行：

```bash
sudo ./deploy/tencent.sh sync-migrate
# 正式升级才执行
# sudo ./deploy/tencent.sh migrate
sudo ./deploy/tencent.sh ps -a migrate
```

迁移完成后，按实际改动更新对应服务并查看启动日志。API 提示“数据库版本不匹配”时，先确认运行镜像与迁移代码一致，再执行迁移；仅重启旧容器不会加载新镜像。更新后检查服务健康状态、错误日志和相关业务流程。

全新数据库和已纳入 Alembic 的数据库均使用普通迁移。只有数据库已有业务表且没有 `alembic_version`，并且迁移服务要求显式接管时，才在确认备份可恢复后使用 `--adopt-legacy`：

```bash
./deploy/local.sh run --rm migrate python -m app.db_migrate --adopt-legacy
```

修改 ORM 表结构时创建新的迁移文件，不修改已有迁移：

```bash
./deploy/local.sh run --rm api alembic revision --autogenerate -m "变更说明"
```

API 文档地址为当前环境的 API 域名加 `/docs`。

## 印尼 TikTok 本土店类目模板

公司管理员进入“类目管理 → tk本土店 → 新增类目”，上传 TikTok Shop 下载的英文 `.xlsx` 批量上传模板。建议将穆斯林、男装和女装类目库分别命名为“印尼穆斯林”“印尼男装”“印尼女装”，在商品草稿导出时选择对应类目库。

支持 Muslim Fashion、Menswear & Underwear 和 Womenswear & Underwear 英文模板。类目名称、属性名称和候选值保留模板中的英文；“属性设置”可以调整输入方式。导出使用上传的原始模板，按机器字段名定位列，并保留隐藏表、说明页和媒体。

印尼模板沿用 `tiktok_local` 类型。系统不会自动导入类目库，仍由公司管理员上传模板。

TikTok Shop 与 Tokopedia 的 Bothplatforms 双平台模板也从“tk本土店”上传。支持运输保险字段的模板会在草稿导出和货盘策略中显示“运输保险（Shipping insurance）”，默认 `Optional`，可改选 `Mandatory`；该保险仅适用于 Tokopedia。草稿下载和货盘生成均按所选值填写每个 SKU 行，单平台模板不显示此字段。导出保留上传模板中的平台标记。

## 货盘 SKU 使用上限

货盘中同一账号每个 SKU 的累计使用上限由环境配置 `SKU_USE_LIMIT` 控制，默认 `3`，必须为正整数。本机在 `.env.local`、腾讯云在 `.env` 中配置；API、货盘 Worker、素材统计 Worker 和矩阵 Worker 使用同一值。配置在进程启动时加载，修改后需重新创建对应容器；素材数量快照约每五分钟更新。

## HubStudio 与 TK 矩阵

本机只运行 HubStudio 连接器，不提供本地工作页。连接器首次启动打开 ERP 的“TK 矩阵”页面，由员工使用 ERP 账号明确授权此电脑；系统凭据库只保存电脑令牌。设备连接、Hub 团队身份、环境列表、方案、任务及运行日志统一在 ERP 管理。

平台管理员在 admin「公司与账号」的公司配置中设置「启用 TK 矩阵」；公司管理员在「企业管理 → 成员管理 → 公司成员」按内部成员设置「使用矩阵」授权，统一控制店铺采集与自动上品。新成员及货盘用户默认未授权；货盘用户可由公司管理员在「公开货盘 → 用户与代理 → 货盘用户」授予「使用矩阵」，仅可访问本人设备、任务与数据，账号停用或到期后不能继续使用。公司管理员默认获得矩阵使用权限；所有角色在 TK 矩阵中均仅查看本人的环境、采集数据、运行日志、操作方案和运营计划。员工保存当前 HubStudio 团队的稳定 ID 后，连接器每 60 秒读取当前客户端完整目录，按白名单分片上传并由服务器原子提交。完整同步失败时保留旧目录，不上传密码、2FA 密钥、代理凭据或 IP。服务器按公司、成员及设备访问关系展示环境，同团队多台电脑使用相同团队 ID。

矩阵任务由 ERP 保存并调度，本机按设备及环境串行执行，网页关闭不影响任务。矩阵上品按当前策略生成货盘，允许多条商品使用相同的 SKU 组合。新同步的环境先设置店铺类型，站点不明时一并设置。马来西亚（MY）的跨境店和本土店使用各自的卖家中心与货盘策略，实际可执行的任务以连接器上报能力和执行预览为准。方案预览列出实际环境和匹配的策略，运行后可查看进度、停止请求及人工处理。平台结果未知时保留锁与原始台账，核对后再处理，避免重复提交。“已提交”表示平台确认导入。

连接器使用协议 5 接收 ERP 矩阵任务。商品草稿提供 TikTok XLSX 手动下载，自动上品通过 TK 矩阵及货盘策略执行。设备有活动任务时先核对并处理，再切换 Hub 团队。

矩阵管理已转移到平台 admin：选择公司后可查看该公司的总览统计与全部设备，成员授权仍在 ERP 成员管理中配置。ERP 中公司管理员、成员和货盘用户的数据范围统一为本人，旧的全公司查看授权不再生效。管理员工作台与员工日常工作台使用相同的设备状态规则；日常设备弹窗仅展示本人的电脑。

成员权限在接口、方案保存与预览、创建运行、设备领取和定时调度时重新检查。收回权限会取消相关排队项并请求运行中任务停止，现有租约仅供结果收尾，不无限续租。未知提交结果继续保留锁和台账，核对后可确认已提交，或明确确认整份未提交并取消；部分商品已确认提交时禁止整份确认为未提交。

平台 admin 的“矩阵管理 → 运行记录”显示排队原因、等待时间和最近心跳。设备按队首顺序领取，后续项显示前序任务的等待原因。排查离线设备时，在“设备管理 → 查看详情”核对成员、设备编号、团队和心跳。同名电脑仅作提示。确认旧设备已离线后，可预览迁移全部排队项至同一成员、同一团队且已同步相应环境的在线设备。若选择替换旧设备，确认后还会迁移未删除的运营计划并撤销旧设备授权。迁移不会重放历史结果。涉及运行中、结果未知、依赖原机文件或环境已变化的任务，先核对并处理。

执行统计按香港时间筛选运行创建日期，成功率为成功运行除以成功、失败和部分成功运行之和，取消不计入分母。设备和环境卡片显示当前状态，店铺按身份去重。TK 矩阵支持分别采集商品列表、商品分析、订单及结算单。商品详情按商品 ID 关联列表与分析，分别显示采集时间。零曝光占比为零曝光在售商品数除以有分析记录的在售商品数，无记录时显示未知。经营概览和 CSV 导出沿用已应用的筛选条件。运营端从行内「店铺详情」查看商品、订单及结算明细、秒杀活动，经营数据按各自统计周期展示，GMV 标明币种。

平台 admin 的“矩阵管理 → 连接器版本”统一维护 Windows 和 macOS 安装包、签名更新包及测试/稳定发布状态，文件保存到私有 R2。连接器版本面向全平台，不随公司筛选。员工首次安装后，连接器和站点插件仅在本设备没有排队、执行中的矩阵任务、上品任务或未过期的只读检查时自动更新，失败恢复旧版；公司端仅管理站点插件。

ERP 通过本机回环 `/health` 检测连接器是否启动，该接口不提供工作页或任务控制。连接器收到 HTTP 426 时检查版本兼容性。构建、员工安装、本机调试及日志说明见 [连接器文档](hub_agent/README.md)。

系统启动时不会创建公司、演示账号或默认超级管理员。首次部署后，通过容器内的一次性命令创建平台超级管理员；密码将在终端中安全输入两次，不会进入命令历史或环境变量：

```bash
./deploy/local.sh exec api python -m app.admin_cli create-super-admin \
  --email owner@example.com \
  --name "平台管理员"
```

超级管理员后台是独立前端项目，启动后访问当前环境的管理端域名。登录后可开通公司及其首位公司管理员，公司管理员再从运营端创建普通成员和运营组、任命运营组长。组长沿用普通运营的业务权限；删除运营组会将该组所有人恢复为未分组普通运营。

平台超级管理员的其他运维命令：

```bash
# 查看全部平台超级管理员
./deploy/local.sh exec api python -m app.admin_cli list-super-admins

# 重置密码；成功后该账号原有登录令牌立即失效
./deploy/local.sh exec api python -m app.admin_cli reset-super-admin-password \
  --email owner@example.com

# 启用或停用；系统禁止停用最后一个有效的超级管理员
./deploy/local.sh exec api python -m app.admin_cli disable-super-admin \
  --email owner@example.com
./deploy/local.sh exec api python -m app.admin_cli enable-super-admin \
  --email owner@example.com
```

超级管理员密码至少 12 个字符，并且必须包含字母、数字和特殊字符。已有数据库升级时，应用不会自动删除历史演示账号或公司；应先创建并验证正式超级管理员，再人工停用历史演示账号，确认其没有业务数据后另行清理。

## 美工部门与运营统计

公司管理员在成员管理中创建普通美工和美工组，每组指定一名美工组长。任命新组长时，原组长转为普通美工；转岗或停用现任组长前须先交接。美工组与运营组独立，两种美工角色仅可使用产品模板、AI 创作、创作资源和任务中心。

模板对美工的公开状态按公司保存，与公开货盘互不影响，默认不公开。公司管理员和美工组长可设置公开状态；普通美工仅可使用已公开模板。在 AI 创作和创作资源页，公司管理员、运营和美工（含组长）可查看并使用可见模板下本公司所有人的有效白底图、创作要求和二段提示词，选项优先展示本人资源并标注其他资源的所属人员；资源编辑、删除仍限本人或公司管理员。任务使用发起人的个人模型密钥并归属发起人，保留所选白底图对应的风格。美工组长可为模板维护最多 2000 字的美工备注，留空保存可清除；备注按公司隔离，仅普通美工和美工组长可在模板卡片及 AI 创作页查看，不随模板详情返回给其他角色，也不作为生成提示词提交。普通美工默认只看自己的任务，组长可查看组内任务；通过精确 SKU 批量查询，两者均可查看本公司相关 SKU 图任务，但不能替他人采用或重试。组长可逐张或批量标记本组结果图不合格，标记可取消，不改变采用、下载或统计。

任务中心支持将所选任务中已采用、有 SKU 的图片打包下载，每次最多 1000 个任务，文件以 SKU 命名。企业管理中的运营统计仅供公司管理员查看，按香港时间提供今天、昨天及近 7、15、30 天汇总和日曲线。采用按入库时间归创作人，下载按首次下载时间归下载人，同一成员重复下载同一 SKU 不累加。统计事件不会随素材删除而清除；历史采用只能从仍存在的 AI SKU 素材回填，历史下载无法恢复。

## 图片任务数量与采用率

`backend/scripts/image_task_statistics.py` 只读统计 SKU 图（`sku_image`）、轮播图（`carousel`）、首图（`main_image`），输出三类汇总及按创建人的明细。统一以 `selected_result_url` 非空（非 NULL 且长度大于 0）判断采用，采用率为 **采用任务数 ÷ 全部任务数**；失败、排队、生成中及未审核任务均计入分母，不关联素材库或商品发布情况。一个任务采用多张图片或重复重试仍只计一次。结果反映运行时保存的采用字段，不能还原历史采用情况；零任务显示 `0.00%`。

默认查询全部公司、全部历史；可使用 `--company-id`、`--creator-id` 筛选公司和任务创建人，`--start-date`、`--end-date` 按任务创建日期筛选。日期格式为 `YYYY-MM-DD`，采用香港时区，包含起止日期全天。明细带公司和人员 ID，同名人员分别统计；已删除的公司或人员信息不影响任务计数。

腾讯云环境（`haitorok`，脚本随 API 镜像部署后，在服务器项目目录执行）：

```bash
sudo ./deploy/tencent.sh exec -T api python scripts/image_task_statistics.py

# 按公司、创建日期筛选；结束日期包含当天全天
sudo ./deploy/tencent.sh exec -T api python scripts/image_task_statistics.py \
  --company-id 3 \
  --start-date 2026-10-01 --end-date 2026-10-11

# 导出 UTF-8 CSV，包含汇总及人员明细；文件保存在当前服务器目录
sudo ./deploy/tencent.sh exec -T api python scripts/image_task_statistics.py \
  --company-id 3 \
  --start-date 2026-10-01 --end-date 2026-10-11 \
  --format csv > image-task-statistics.csv
```

本机测试环境（`haitoo-test`）：

```bash
./deploy/local.sh exec -T api python scripts/image_task_statistics.py
```

默认输出中文终端表格，`--format csv` 输出相同统计结果的 CSV。公司和人员筛选可组合使用，不存在或无匹配数据的筛选条件输出三类零值汇总。脚本复用 API 的数据库配置，不修改业务数据或创建数据库表。

## 每张白底图大小与创作人

独立只读脚本 `backend/scripts/white_image_statistics.py` 查询数据库中当前登记的白底图，每条输出白底图 ID／名称、公司 ID／名称、创作人 ID／姓名、模板 ID／名称、图片大小、读取状态和图片链接。这里“创作人”指白底图记录的所属人员（`user_id`），数据库没有记录实际上传操作人，管理员代上传时仍显示所属人员。

脚本按公司分页读取 `template-white/company/{公司 ID}/` 的 R2 对象列表（每页最多 1000 个），用对象 key 匹配记录，不逐张调用 `HeadObject` 或下载图片。同一个对象被多条白底图记录引用时，每条记录均展示大小；某公司所需对象全部找到后停止该公司的扫描。只报告数据库已登记白底图，未登记或已删除记录的 R2 文件不在报告中。

大小仅显示 KiB／MiB／GiB／TiB，保留两位小数，不输出原始字节数。R2 对象缺失、链接不属于当前 R2、目录或公司不匹配的记录保留，大小显示 `—` 并标注状态；历史公司、人员或模板信息缺失时保留 ID。需要配置 `R2_PUBLIC_BASE_URL` 来解析图片链接，以及 R2 对象列表读取权限。扫描请求失败时返回非零退出码，不输出部分报告。

默认全部公司，支持 `--company-id`、`--creator-id`、`--template-id` 筛选，按公司、创作人、模板、白底图 ID 排序。开始、每页读取完成及统计完成时将进度打印到 stderr，不混入 CSV；`--no-progress` 可关闭进度。

腾讯云环境（`haitorok`，新版 API 镜像部署后，在服务器项目目录执行）：

```bash
sudo ./deploy/tencent.sh exec -T api python scripts/white_image_statistics.py

# 筛选指定公司和所属创作人
sudo ./deploy/tencent.sh exec -T api python scripts/white_image_statistics.py \
  --company-id 3 --creator-id 12

# 导出每张白底图明细，进度仍显示在终端
sudo ./deploy/tencent.sh exec -T api python scripts/white_image_statistics.py \
  --format csv > white-image-statistics.csv
```

本机测试环境（`haitoo-test`）：

```bash
./deploy/local.sh exec -T api python scripts/white_image_statistics.py
```

## 增量拉取创作素材到本机

在本机项目根目录执行，用生产后端 API 地址和超级管理员账号登录。默认归档全部公司，可重复传入 `--company-id` 只拉取指定公司。

```bash
.venv/bin/python backend/scripts/pull_creative_resources.py --api-url https://api.haitoro.com

.venv/bin/python backend/scripts/pull_creative_resources.py \
  --api-url https://api.haitoro.com --company-id 3 --output output/creative-resources-company-3
```

密码由终端隐藏输入，也可通过环境变量 `HAITOO_CREATIVE_SYNC_TOKEN` 提供已有的超级管理员访问令牌。API 地址以生产部署的 `VITE_API_URL` 为准。

默认输出目录为 `output/creative-resources`。每家公司按 ID 建目录，`prompts/` 保存创作要求 JSON，`white-images/` 保存白底图 JSON 和原图，JSON 的 `local_file` 指向同目录的图片。同步读取管理端「创作素材」当前可见的记录，线上删除后仍保留已归档的文件。

首次全量拉取。再次使用同一目录时，按公司和素材类型从上次已同步的最新更新时间往前回读五分钟，拉取新增和更新的记录，跳过已保存的原图。每次执行在终端显示分页进度和新增或更新、跳过、下载、失败数量。失败会返回非零状态，重新执行可继续。使用 `--full-scan` 可重新检查旧记录并补齐丢失的原图。归档目录绑定来源 API，不同环境使用不同输出目录。

## 按白底图统计 SKU 生成图平均大小

独立只读脚本 `backend/scripts/white_image_generation_statistics.py` 仅统计 SKU 图任务，不包含轮播图或首图。每个白底图历史版本一行，包含公司、白底图 ID／名称、所属创作人 ID／姓名及信息来源、模板、白底图链接及大小／读取状态、关联生成图总数、取样数量、成功／无法读取数量、生成图平均大小及读取状态。

来源使用任务保存的 `white_image_id`、`white_image_name`、`white_image_url`，按公司、白底图 ID、历史链接分组；同一 ID 后来替换图片时分开统计，包含当前无生成结果的白底图和可关联的已删除白底图。任务只有历史链接、没有 ID 时仍保留来源链接；缺少历史链接的任务不会用当前图片猜测来源，会向 stderr 提醒未关联任务数量。创作人优先使用白底图记录的所属人员；记录已删除时使用该版本最新来源 SKU 任务的创作人，并标明信息来源。白底图名称优先使用该版本最新任务保存的名称，无任务时使用当前名称。

所有候选结果均参与关联，不按采用状态过滤。同一白底图版本内按生成图链接去重，计算关联总数。按任务完成时间倒序（没有完成时间时使用创建时间）、任务 ID 倒序、任务内结果顺序，最多取最近 **2000 张**作为固定样本。平均大小只用样本中成功读取的大小合计除以成功读取数量；文件缺失、非当前 R2 链接、目录或公司不匹配的样本不按零计算，也不从更老结果中补取。真实零大小文件参与计算；无成功样本时显示 `—`。

白底图按公司目录、生成图按 `generated/` 批量分页读取 R2 对象列表，不下载图片、不逐张调用 `HeadObject`。只缓存目标文件大小，全部找到后停止对应目录扫描；相同对象在不同白底图版本间复用大小。**2000 限制计算样本，不限制列表返回的对象数量**，缺失目标可能导致扫描整个目录。大小仅显示 KiB／MiB／GiB／TiB，保留两位小数，不输出逐张生成图明细或最大／最小大小。统计基于现存任务结果和 R2 文件，不能恢复已清除的历史结果。

默认全部公司，可使用 `--company-id`、`--creator-id`、`--template-id`、`--white-image-id` 筛选；创作人筛选指白底图所属人员，白底图 ID 筛选包含该 ID 的各历史版本。进度写入 stderr，不混入 CSV；`--no-progress` 关闭进度，但缺少来源的任务提醒仍保留。数据库连接在 R2 扫描前关闭；数据库或 R2 请求失败返回非零退出码，不输出部分报告。

腾讯云环境（`haitorok`，新版 API 镜像部署后，在服务器项目目录执行）：

```bash
sudo ./deploy/tencent.sh exec -T api python scripts/white_image_generation_statistics.py

# 只统计指定公司的指定白底图（含历史版本）
sudo ./deploy/tencent.sh exec -T api python scripts/white_image_generation_statistics.py \
  --company-id 3 --white-image-id 12

# 导出汇总，进度仍显示在终端
sudo ./deploy/tencent.sh exec -T api python scripts/white_image_generation_statistics.py \
  --format csv > white-image-generation-statistics.csv
```

本机测试环境（`haitoo-test`）：

```bash
./deploy/local.sh exec -T api python scripts/white_image_generation_statistics.py
```

## R2 图片文件大小统计

独立脚本 `backend/scripts/r2_image_statistics.py` 使用已有 R2 配置，按对象 key 前缀分页调用 `ListObjectsV2`，每页最多返回 1000 个对象及其大小，直接累加列表里的 `Size`，不逐张调用 `HeadObject` 或 `GetObject`，不下载图片、不查询数据库、不修改或删除 R2 对象。对象列表接口不提供文件夹数量和总大小的汇总值，因此需要读取目标前缀的所有列表页。凭据需要具备目标桶的对象列表读取权限。

默认统计 `R2_BUCKET` 图片桶的全部现存对象，分别输出全部对象、图片合计、非图片对象，以及按图片 key 第一段目录（如 `generated/`、`material/`）的图片统计。每行包含文件数量、总大小、平均大小。终端与 CSV 中所有大小只显示 KiB／MiB／GiB／TiB，按 1024 自动换算并保留两位小数；不足 1 KiB（包括零值）仍使用 KiB，超过 TiB 范围仍以 TiB 展示，不输出原始字节大小列。可用 `--prefix` 限定对象 key 前缀，前缀直接传给 R2，不会自动添加斜杠。

默认在开始扫描、每页读取完成和扫描完成时向 stderr 打印进度，包含已读取页数、已扫描对象数、累计大小、图片数量和大小以及耗时，并立即刷新输出。对象总数事先未知，不展示百分比。CSV 重定向到文件时进度仍显示在终端，不混入 CSV；可用 `--no-progress` 关闭进度。失败时保留已经打印的扫描进度和错误信息，不打印“扫描完成”或最终汇总。

图片按不区分大小写的扩展名识别：JPG、JPEG、PNG、WebP、GIF、AVIF、BMP、TIF、TIFF、SVG；无扩展名或其他扩展名的对象计入非图片。数据反映扫描期间的现存对象，不代表累计上传量；扫描时若仍有上传或删除，结果可能随之变化。中途读取失败时返回非零退出码，不输出部分汇总。

腾讯云环境（`haitorok`，脚本随新版 API 镜像部署后，在服务器项目目录执行；容器内路径不带 `backend/`）：

```bash
sudo ./deploy/tencent.sh exec -T api python scripts/r2_image_statistics.py

# 只统计 AI 生成图片目录
sudo ./deploy/tencent.sh exec -T api python scripts/r2_image_statistics.py --prefix generated/

# 导出 UTF-8 CSV，保存在当前服务器目录
sudo ./deploy/tencent.sh exec -T api python scripts/r2_image_statistics.py \
  --format csv > r2-image-statistics.csv
```

本机测试环境（`haitoo-test`，使用该环境配置的 R2 图片桶）：

```bash
./deploy/local.sh exec -T api python scripts/r2_image_statistics.py
```

## 清理产品库数据

`backend/scripts/clear_product_library.py` 无需参数，运行即清空所有公司的产品库相关 9 张表（产品、来源店铺、订单及关联、SKU 数量、快照及明细、统计任务），同一事务提交，失败回滚。保留其他业务表、表结构与自增序列。清理期间暂停 API 和产品库统计 worker，避免并发写入。

本机测试环境（`haitoo-test`）：

```bash
./deploy/local.sh build api
./deploy/local.sh stop api product-library-rankings-worker
./deploy/local.sh run --rm --no-deps api python scripts/clear_product_library.py
./deploy/local.sh start api product-library-rankings-worker
```

腾讯云环境（`haitorok`，在服务器项目目录执行）：

```bash
sudo ./deploy/tencent.sh build api
sudo ./deploy/tencent.sh stop api product-library-rankings-worker
sudo ./deploy/tencent.sh run --rm --no-deps api python scripts/clear_product_library.py
sudo ./deploy/tencent.sh start api product-library-rankings-worker
```

## 历史 Cloudflare Tunnel 配置

仓库保留 Cloudflare Tunnel 的历史配置。当前本机只使用 `haitoo-test` 隔离测试环境，
服务器只使用 `haitorok` 腾讯云环境，不在这两套环境启用 `cloudflare` profile。
Cloudflare R2 图片存储可继续使用，与 Tunnel 无关。

## 通过腾讯域名部署到腾讯云

腾讯云使用额外的 `docker-compose.tencent.yml` 启动边缘 Nginx。应用容器继续只在
Docker 内部网络开放端口，只有边缘 Nginx 映射宿主机的 80 和 443。

1. 首次部署时创建腾讯云环境配置并填写实际域名、随机密钥和 R2 配置；已有部署保留原 `.env` 和密钥，不重复初始化：

   ```bash
   cp deploy/env/tencent.env.example .env
   credential_key=$(openssl rand -hex 32)
   printf 'MYSQL_ROOT_PASSWORD=%s\nMYSQL_PASSWORD=%s\nSECRET_KEY=%s\nCREDENTIAL_ENCRYPTION_KEY=%s\n' \
     "$(openssl rand -hex 32)" "$(openssl rand -hex 32)" \
     "$credential_key" "$credential_key" >> .env
   chmod 600 .env
   ```

2. 在腾讯 DNS 为 `.env` 中的 `ERP_DOMAIN`、`ADMIN_DOMAIN`、`API_DOMAIN` 创建 A
   记录，全部指向服务器公网 IP。

3. 准备覆盖三个域名的有效证书和私钥，在服务器保存为普通文件：

   ```text
   /opt/haitoo/certs/fullchain.pem
   /opt/haitoo/certs/private.key
   ```

   私钥权限应设为 `600`。如使用其他目录，在 `.env` 中修改 `TLS_CERT_DIR`。

4. 启动腾讯云部署：

   ```bash
   sudo ./deploy/tencent.sh up -d --build
   ```

   如果重建 `web`、`admin-web` 或 `api` 后入口返回 502，先查看入口日志，
   再重新加载入口，让现有配置重新解析容器地址以恢复当前访问：

   ```bash
   sudo ./deploy/tencent.sh logs --tail=80 edge
   sudo ./deploy/tencent.sh exec edge nginx -t
   sudo ./deploy/tencent.sh exec edge nginx -s reload
   ```

   入口通过 Docker DNS 动态解析上游容器，单独恢复入口不会启动业务服务或触发迁移。
   如果上游也停止了，需要单独检查其状态和数据库迁移版本。恢复已有入口可执行：

   ```bash
   sudo ./deploy/tencent.sh up -d --no-deps --no-recreate edge
   ```

   修改模板、挂载或相关环境变量时先用临时容器检查配置，再重建入口（可能短暂中断）：

   ```bash
   sudo ./deploy/tencent.sh run --rm --no-deps edge nginx -t
   sudo ./deploy/tencent.sh up -d --no-deps --force-recreate edge
   ```

5. 腾讯云安全组只开放 80、443，以及仅限管理员固定 IP 的 22。不要开放 3306、
   5173、5174 或 8001。如果服务器位于中国大陆，公开访问前还需要完成 ICP 备案。

`VITE_API_URL` 会在前端构建阶段写入产物，因此两套环境切换 API 域名后都必须带
`--build` 重建前端。Cloudflare R2 与 Tunnel 相互独立；腾讯云入口仍可继续使用 R2。

### 腾讯云 Certbot 无停机续期

适用于宿主机通过 Certbot 管理的一张三域名 SAN 证书，使用支持 `reconfigure` 的
Certbot、systemd 的 `certbot.timer` 和 Ubuntu 系统工具。HTTP-01 不适用于通配符。
三个域名的公网 80 端口须能直达入口。宿主机 `/var/lib/haitoo/acme` 仅保存验证文件，
容器只读挂载到 `/var/www/acme`。仅 `/.well-known/acme-challenge/` 直接提供文件，
其他 HTTP 请求继续跳转 HTTPS。请勿将证书或私钥放入验证目录。

入口运行且挂载生效后，在项目根目录使用 `certbot certificates` 中的证书名称和
实际 `TLS_CERT_DIR` 配置续期。安装脚本会执行测试续期，保存 Webroot 设置，
安装并执行部署钩子，启用定时器。项目路径、域名、证书目录或钩子代码变更后需重新安装。
定时任务以 root 身份调用项目部署入口，项目目录和部署脚本只允许受信任的管理员写入。

```bash
sudo certbot certificates
sudo bash deploy/configure-certbot.sh erp.example.com /opt/haitoo/certs
sudo certbot renew --cert-name erp.example.com --dry-run --run-deploy-hooks
sudo systemctl list-timers --all certbot.timer
```

部署钩子只处理配置的证书，验证证书链、域名和密钥后更新文件，执行 `nginx -t`
与平滑重载，核对本机 443 端口返回的证书指纹。检查或重载失败时尝试恢复旧文件。
演练使用当前正式证书执行钩子。若签发成功但部署失败，修复原因后可直接重试钩子，
无需重新签发。检查日志和公网证书有效期，不能只看定时器状态。

```bash
sudo journalctl -u certbot.service -n 80 --no-pager
sudo env RENEWED_LINEAGE=/etc/letsencrypt/live/erp.example.com /etc/letsencrypt/renewal-hooks/deploy/haitoo-edge
openssl s_client -connect erp.example.com:443 -servername erp.example.com </dev/null 2>/dev/null | openssl x509 -noout -dates
```

## 印花贴合模型配置

超级管理员登录后可在“AI 模型管理”中启用并切换印花贴合模型，并为每个平台模型设置“单个任务印花图数量”。批量快捷操作会按该数量创建多条独立任务；只有服务商保证输出顺序与输入一致时才能把数量设为大于 1，否则必须保持默认值 1。

新环境默认使用 Grsai 的 `nano-banana-fast`。同平台的 `nano-banana-3` 和 `gpt-image-2` 初始启用，管理员可调整启用状态和默认模型。三个模型共用员工的 Grsai API Key。MySQL 中的任务记录就是队列状态源，`submit-worker` 按创建时间串行提交第三方 API，`result-worker` 独立持续查询异步结果，默认最多并发处理 5 项（包括查询、图片转存和落库），空位立即补入下一项。提交失败最多再重试 2 次，查询未完成或临时失败时重新排到队尾。启动生产服务时需要同时运行 `api`、两个 Worker 和 MySQL；任务提交间隔、全局查询启动间隔和结果并发数（1～20）可由超级管理员在线配置，结果配置通常在 1 秒内生效；原有毫秒间隔在升级中保留。每个新任务会记录实际使用的提供方、模型版本和创建人。模型平台密钥由公司管理员在“成员管理”中为每位员工单独配置，经加密保存后仅由后端按任务创建人读取，不再使用平台级共享模型密钥。

结果查询在单个 `result-worker` 内并发，复用 HTTP 连接；不要扩容此服务的容器数量，本期没有多实例领取锁。查询启动间隔限制所有查询的相邻启动时间，不代表每条任务固定多久重查一次。HTTP 429 按员工的平台凭据冷却，同一员工的各个 Grsai 模型共享该凭据的冷却状态；有效 `Retry-After` 限制为 1～300 秒，缺失时 5 秒，其他员工可继续查询。

日志每 60 秒输出“结果查询统计”：请求数、结果计数、吞吐量、队列与执行中数量，以及 `queue_wait_ms`（入队至请求启动）、`query_ms`（第三方响应）、`persist_ms`（图片转存）、`processing_ms`（槽位占用）、`poll_gap_ms`（同任务两次查询启动间隔）的平均值和 P95。P95 取窗口内最近最多 10,000 个样本，总次数和平均值完整累计；首次查询没有重查间隔，未转存时不计转存样本。普通 pending 明细为 DEBUG，超过 10 秒的查询会告警。正在执行的查询可能跨越统计窗口，因此窗口请求数和完成结果数不要求相等。统计只能反映本系统处理速度，不能精确推算第三方生成完成时间。

运行期间关注 HTTP 429、查询 P95、轮询间隔、转存耗时和数据库连接异常。需要降低负载时，可在后台降低结果并发数或增大查询启动间隔。

模型服务地址、标题生成服务及 R2 存储仍由部署环境配置：

```bash
# 可选，默认 https://grsaiapi.com；国内节点可使用 https://grsai.dakka.com.cn
export GRSAI_BASE_URL='https://grsaiapi.com'
export DEEPSEEK_API_KEY='...'
export R2_ACCOUNT_ID='...'
export R2_ACCESS_KEY_ID='...'
export R2_SECRET_ACCESS_KEY='...'
export R2_BUCKET='haitoro-images-prod'
export R2_ENDPOINT='https://<account-id>.r2.cloudflarestorage.com'
export R2_PUBLIC_BASE_URL='https://img.haitoro.com'
```

### Grsai 直存候选图片

默认保持服务器转存。启用直存时，Grsai 将原图写入独立候选桶。作图成功后，`result-worker` 将结果交给 `image-convert-worker`，运营端显示「处理中」。转换 Worker 下载并校验原图，每张最多编码一次 WebP；编码或保存 WebP 失败时使用可用原图。整单图片可用后进入待审核。直存的 WebP 写入候选桶，采用后由 `image-prepare-worker` 在 R2 内部复制到正式桶。非直存将转换结果或回退原图按内容去重后写入正式桶。

在超级管理员后台「模型管理」配置图片处理并发及下载、上传限速。默认 2 张并发、下载 8 Mbps、上传 2 Mbps，所有图片处理任务共享各方向的正文传输额度。转换 Worker 每套环境运行一个实例，使用 MySQL 租约和对象检查点恢复处理中断。可在 Admin 概览查看积压、回退数量和处理前后图片体积。

在同一 Cloudflare 账号和 jurisdiction 下建立独立 pending 桶，绑定独立 HTTPS 图片域名，配置全桶对象 30 天删除、域名短缓存（建议 5 分钟）；正式图片前缀不配置自动删除。仅向 Grsai 提供 pending 桶的对象读写凭据。ERP 另配可访问 pending 和正式图片两个桶的对象读写凭据，保留旧 R2 凭据及其他私有导出桶权限。

配置 `R2_AI_PENDING_BUCKET`、`R2_AI_PENDING_PUBLIC_BASE_URL`、`R2_AI_STORAGE_ACCESS_KEY_ID`、`R2_AI_STORAGE_SECRET_ACCESS_KEY` 后，才启用 `GRSAI_DIRECT_STORAGE_ENABLED=true`。在 Grsai 控制台配置 R2 存储库并检测，取得的存储库 ID 填入公司成员管理的默认存储库。成员可继承默认、单独配置或保留原转存方式；全员恢复公司默认不会修改 API Key。不同 ID 也必须指向本环境的候选桶。

提交前冻结存储配置和执行路径，后续修改设置不影响已提交任务。审核时显示图片准备进度，复制成功后才提交采用；停止等待或关闭页面不会取消后台准备，再次确认可复用已准备文件。临时失败可重试，不会重新付费生成。未采用候选满 30 天禁止采用，R2 实际删除可能延迟；已永久保存的图片继续可用，取消采用不删除共享文件。

新候选在登记时生成并持久化随机存储标识，正式路径为 `images/company/{company_id}/ai/{storage_uid}.{扩展名}`，重试与重复采用复用同一路径。历史候选和正式图片继续使用原路径，不重命名；对象名不作为访问鉴权。正式对象按不可变文件缓存，修改内容时应保存为新文件。已有随机存储标识后不可删除该字段回退到按编号命名的代码，以免丢失复制恢复所需身份。

R2 请求失败日志记录 `operation`、`stage`、`error_code`、`http_status`、`request_id`、源/目标桶及对象 key；Worker 同时记录候选 ID 和重试结果。`target_head`、`source_head`、`copy`、`verify_target` 分别对应目标探测、源检查、内部复制和复制核验。正常的目标不存在不会触发告警；日志不输出密钥、签名 URL 或第三方错误消息。

复制队列使用 MySQL 租约恢复，默认全局并发 4、单公司并发 2，可通过 `IMAGE_PREPARE_CONCURRENCY` 和 `IMAGE_PREPARE_COMPANY_CONCURRENCY` 调整。`IMAGE_PREPARE_LEASE_SECONDS` 默认 90，须大于固定的 15 秒续租间隔。关闭直存开关只影响新提交任务，仍须保留已提交直存任务与准备 Worker 的处理能力；存在无哈希正式文件后，不能直接回退到要求 SHA256 必填的旧版本。

## 商品草稿图片制作

任务中心按 `SKU图`、`轮播图`、`首图` 三个子 Tab 展示任务。内部稳定值分别为 `sku_image`、`carousel`、`main_image`；历史任务和缺少类型的任务会迁移为 `sku_image`。每个 Tab 独立保留状态、创作人、日期和分页条件，当前条件同步到 URL。三类任务中的失败项均可多选后批量重试。

SKU 图任务支持批量审核：弹窗默认选中全部结果图，可全选或取消选择；确认后只将采用的图片加入素材库，全部不采用的任务也会完成。未采用图片仍保留在任务中，已有素材不受影响；部分失败时只重试失败任务。

新创建的商品草稿默认进入“待处理”。在待处理 Tab 选择一条或多条草稿后，可统一分发到“待制作轮播图”“待制作主图”或“待发布”；分发到图片制作阶段后，可进入对应工作台：

- 选择最多 9 个 SKU，每个 SKU 创建一条独立轮播图任务；每个 SKU 最多采用一张结果。
- SKU 图是商品规格的原始图片；没有自定义轮播图时，系统自动以 SKU 图顺序作为轮播图，并把第 1 张作为首图。
- 轮播图与首图的采用、拖拽排序和移除先在弹窗本地暂存，点击最终确认后一次写入草稿。
- 轮播图生成可跳过；首图可从已采用轮播图或原始 SKU 图随机参考最多 3 张，也可从两类图片中手动混选 1–9 张。随机轮播图模式遇到空轮播图时自动改用 SKU 图；单条和批量入口采用相同规则。
- 首图就是最终轮播列表第 1 张。重新生成的首图会放在第 1 位，商品最终仍最多 9 张。
- 相关任务由用户手动刷新，刷新只更新任务列表，不覆盖当前弹窗暂存的图片编排。
- 最终预览确认后才更新草稿正式发布图片；未进入新版流程的历史草稿继续沿用原图片。
- 已发布到妙手或 TikTok 的草稿仍可继续编辑、生成并重新编排本地图片；保存不会自动同步已发布的外部商品。

发布和 TikTok 表格导出均使用同一套正式轮播顺序，第 1 张即首图；SKU 规格关联始终继续使用原 SKU 图，不会被轮播图覆盖。

用户上传的图片不经过 API 容器，直接上传至 Cloudflare R2，数据库保存完整公网 URL；单图上限 5MB，签名同时绑定文件大小、类型、公司目录和 15 分钟有效期。AI 模型、DeepSeek 标题生成和妙手均通过该地址读取图片。无需配置或持久化本地 `uploads` 目录。公司管理员可在“成员管理”向普通运营、运营组长独立授予或撤销“标题词库管理权限”，与货盘管理权限互不关联。公司管理员默认拥有该权限；获授权人员可管理本公司的关键词、分类、标签、模板词库配置、导入任务，并查看公司词库使用统计；普通运营保留查询和标题生成权限。撤销后管理接口立即拒绝后续请求，后台导入在下一次权限检查时停止。拥有管理权限的人员在“标题词库”选择马来西亚马来语（MY/ms）或印尼印尼语（ID/id）词库，导入 UTF-8 CSV 或 XLSX 商品标题或已整理词库，通过页面右上角“上传并预览”导入，弹窗随导入内容展示必填列；两种导入方式的选填列均为商品ID和链接，经后台提词后，管理员确认选中结果入库即视为审核通过并启用，无需再次审核；新建词和本次合并的已有词均设为启用，重复提交已完成的入库请求不会改变后续启停决定。“导入记录”展示上传时间及选填备注；页面不要求手填数据来源或日期，后台按香港时区的上传日期归档。导入原文作为数据处理，词语保留原始短语与来源位置；关键词列表展示原文频次并支持词源追溯，暂不展示关联销量和搜索热度；新导入会忽略旧文件中的销量、搜索热度等指标列，不要求填写搜索来源或周期，历史指标保留在原记录中。每批最多 10,000 行，文件最多 20MB。新页面按文件内容和导入类型复用重复文件的原任务及备注，改备注或再次上传的日期变化不会重复提词。同一商品在同一导入归档日不重复累计词频；旧客户端和历史记录仍保留原来源及数据周期规则。

已整理关键词导入的必填列为“马来语词语、中文释义、产品分类、标签”，兼容旧列名“适用品类、属性分类”。每行只填写一个标签，可填写品类、性别、年龄或已启用的标签名称，面料按材质标签校验。同一词需要多个标签时，拆分为多行填写；导入后按“词语＋标签”分别保存词条。

导入预览按不同分类名称汇总行数。标准名称和已维护的别名自动归入对应产品分类；匹配只统一大小写、全半角及空白，不自动认定同义关系。陌生名称必须先选择已有分类或明确新建，再开始提词；相似候选仅供参考。选择已有分类时可将原名称保存为别名，也可只对本次导入生效。预览及提词不创建分类或别名，确认入库时只保存实际选中结果涉及的分类和别名；已提词的历史任务可补充归类而无需重新提词。原始分类保留用于追溯，入库前重新校验目标状态及名称冲突。

产品分类支持维护多个别名，别名用于导入识别和分类搜索，不自动作为标题用词，也不会自动从马来西亚名称生成。标准名称与别名在所属词库中共用唯一约束；已停用分类及其别名不能通过导入另建同名分类。对已有的同义分类，可勾选多个源分类，预览影响后合并到一个已启用目标：关键词和模板引用迁至目标，源名称及别名继续指向目标，保留目标的站点名称和说明。合并保留操作者、时间及影响记录，不提供自动撤销；原始导入、历史证据和已提交标题快照保持原样。

“导入记录”按任务编号、文件名称、导入内容、状态、处理进度、提取词数、上传时间及备注分列展示，默认每页 20 条，可按任务中心的分页方式切换每页条数和翻页。点击“查看详情”在弹窗中查看完整备注、提词结果和失败原因，并执行审核入库、取消或失败重试；关闭弹窗后回到原列表页。后台标题任务沿用同一分页和详情弹窗。

标题词库各管理列表、词源证据及提词审核列表使用统一分页，默认每页 20 条，可选择 20、50、100、500、1000 条，筛选或改变每页条数后回到第一页。关键词列表以启用、停用管理词条，管理员可直接点击“停用”或“启用”，不再单独审核；词源证据仍可从“来源”查看，编辑只维护词条内容。启停操作校验当前词条版本，避免覆盖其他管理员刚保存的修改；只有公司管理员及获授标题词库管理权限的人员能执行导入入库和启停。品牌仅在模板中由人工确认后参与词库标题选词；营销修饰、目标市场中已启用且适用于当前品类的词，按当前公司、站点及语言词库自动进入候选，无需模板确认；商品事实词优先，遵守同义去重、冲突及字符预算约束。营销修饰每条最多自动选择一个，作为可省略表达，遗漏不触发重试或兜底；目标市场维持必含规则。存在显式营销必用词时不额外自动选择营销词。搜索语言、关键词热度、关键词竞争度、待分类退出日常标签和语义选项，不再供新导入或新归类使用；历史词条、来源及任务快照保留。导入提词直接丢弃缺少标签、标签不在允许范围或无法明确归类的词，不再使用“待分类”兜底；一行没有可归类词时按零词完成，不影响其他行。历史未入库的待分类结果也不再写入关键词库，已有待分类词不参与自动选词。已提交标题任务保留提交时的商品及词库快照，未完成执行采用当前校验策略，保留已消耗调用次数。

关键词列表支持勾选当前页词条后批量启用或停用，混合选择时只更新需要变更的状态；翻页或重新搜索会清空勾选。批量操作仅限管理员，统一检查词库归属、词条版本及启用所需的分类和标签；任一项校验失败时整批不修改。

“标题词库”的“产品分类”和“标签”用于维护关键词字典，管理员可以新增、编辑说明、启停及删除未引用的自定义条目；普通运营可查询。产品分类独立于平台类目映射，只管理分类和站点名称，不在分类上设置性别。分类保留运营名称，并按所属站点及语言维护站点名称，按所选站点填写确认表达，例如马来西亚名称 Baju、印尼名称 Daster；站点名称可在已有引用时修改，旧数据不自动翻译。词库标题的核心品类采用已填写的站点名称，修改后新请求重新识别，已提交快照保持原值。“关键词引用”统计列可查看本分类适用的关键词，数量排除已合并词；删除保护仍检查完整引用。产品分类、性别和年龄属于模板基础配置，不作为内置标签；词语仍保留相应内部语义及来源，以便提词和历史记录继续使用。标签对应关键词属性分类，自定义标签须关联内置语义，保留面料、功能、品牌等事实与选词约束。内置标签及被关键词、模板或可恢复导入引用的条目不能改名或删除，避免破坏现有引用；停用后不再用于后续词库选词，已提交任务保留原快照。关键词筛选和编辑直接使用该字典。

词库标题按公司、站点和语言隔离，TikTok 与 Shopee 暂时共用词库和模板属性配置，无需公司级启停，按每次生成操作选择方式。“标题词库”最左侧的“模板配置”以列表展示当前公司可用的全部模板，支持搜索、分类与配置状态筛选及分页；平台模板的词库配置也按公司隔离。管理员在此选择产品分类、使用性别（男、女、中性）、年龄（成人、儿童），并维护面料和其他确认标签，普通运营可查看。面料通过搜索下拉框多选当前产品分类下已导入并启用的面料关键词，选项显示中文释义和所选站点语言的原词，排除停用及已合并词；未确认时留空。每条词库标题独立随机选取一个可用的已选面料关键词供 AI 成文参考，重试及任务恢复沿用该条标题已选定的面料；全部已选面料不可用时提示重新配置。旧单值面料配置继续兼容，匹配到可用词后可在多选控件中维护。面料下方依次展示“工艺（选填，可多选）”和“品牌（选填，可多选）”，选项来自当前产品分类下已启用的对应语义关键词，自定义语义标签同样适用。每条标题分别从已选工艺、品牌中随机选取一个，提示 AI 保留原词及品牌大小写，重试和任务恢复沿用已选结果。工艺、品牌和面料均须人工确认，未填写时 AI 不推断；工艺、品牌不再通过“其他标签”添加。旧工艺、品牌确认值可匹配关键词时回显，存在冲突或无法匹配时须重新选择或清除。面料、工艺、品牌和其他标签均支持搜索下拉选择，其他标签的确认值来自当前产品分类下、对应已启用标签的关键词；旧确认值可匹配关键词时自动选中，无法匹配时提示重新选择或清除。模板不提供禁用词设置，关键词优先级仅提供普通词和优先词；历史禁用字段及优先级仅保留兼容，已取消候选过滤、标题删词及相关冲突检查，旧禁用优先级按普通词处理。保存后取消旧平台类目映射与必用词配置。词库生成前检查分类、性别及年龄完整性，未配置时引导到该入口；普通提示词生成不受此限制。界面统一使用“面料”，未知时可留空，兼容历史属性名称。已有模板中明确填写的性别和年龄可迁入对应字段，不根据分类或模特外观推断；面料配置值冲突时须人工确认。货盘不再提供素材库词库配置入口。公开货盘和 TK 矩阵自动上品按货盘策略选择词库生成或个人标题。公开货盘策略支持马来西亚和印尼，TK 矩阵自动上品支持马来西亚；旧策略缺少站点时默认马来西亚。选择词库生成时，货盘执行和矩阵预览前须完善对应站点的模板词库配置。管理员在模板配置中填写的站点兜底标题保存后即可使用，无需审核；生成失败时使用站点兜底，未设置时使用公开货盘中的英文兜底。货盘执行准备时校验实际选用的兜底标题长度及格式，保留其内容词。货盘开始执行时读取当前策略、在架素材和词库配置。恢复时继续使用已经选定的组合和标题配置，上传重试复用已生成的文件。模板编辑的“AI提示词”页提供选填的“AI生成标题要求”，作为模板默认要求；词库方式仅将其用于表达偏好，不能覆盖确认事实、选定词组和所选站点语言规则。首图仅识别允许的可见属性，工艺、品牌、面料和隐藏功能取人工确认事实。系统先匹配词库，再选词成文；单条返回一个标题，批量任务和导入任务由 `title-worker` 持久化执行，支持进度、取消及失败重试，刷新页面后可在词库使用统计中查看任务。已手动修改或锁定的批量标题不会自动覆盖。默认目标不超过 200 字符，草稿硬限制 25–255 字符；货盘正文 25–230 字符，词库生成的货盘标题保留链接编号。无匹配词时显示提示；标题不做相似度检测，允许相同或相近的标题；素材库单条和组合创建草稿保留“AI 生成标题”，并在右侧提供“词库生成标题”；前者使用模板提示词与本次补充要求，后者使用本次所选站点的词库。内部商品草稿的生成接口默认提示词方式，只有显式选择词库才进入词库流程。历史英文草稿和已完成的货盘任务保留原记录。

公司管理员和获授权的货盘管理员可在「模板标题库」按站点和公开模板维护共享标题。「我的标题」中的个人库由本人管理。两种库均支持逐行粘贴、预览导入 Excel 和导出。点击「查看」可按关键词搜索、全选本页或跨页勾选后批量删除。切换搜索条件会清空删除选择。删除模板标题不会删除个人副本。标题正文为 25～230 个字符，单次粘贴或 Excel 导入最多 10,000 行，XLSX 文件最大 20 MB。每个产品模板、每个站点分别计数，公司模板库最多 5,000 条，每位用户的个人库最多 2,000 条。先去重再计算新增量，超出剩余额度时整批不写入。已有超限标题仍可使用、编辑和删除。整库同步不占个人库额度。

- **一次性导入**　点击「从模板库导入」，可搜索、跨页勾选。表头复选框只选本页，「选中全部」跨页勾选当前搜索结果中的未导入标题，未搜索时覆盖整库。确认选择后点击「导入选中」。已有标题自动跳过，个人副本可独立编辑，后续不跟随模板库修改。
- **整库同步**　在「我的标题」按站点单独或批量设置模板开关，默认关闭。开启后「从我的标题选用」会合并最新模板标题和个人标题，忽略大小写、全半角和空白差异，重复时保留个人版本。关闭后只使用个人库。开关与一次性导入互不影响，词库生成不受影响。
- **任务生成**　公开货盘和 TK 矩阵共用设置，每次按链接数量随机抽取不同标题，后续批次可复用。矩阵确认前切换开关或修改、删除已选标题需重新预览。已提交任务使用选中的标题快照。Excel 保留正文，生成记录显示链接编号和来源。

“生成记录”支持单条删除、全选本页和跨页批量删除已完成、失败或已取消的记录。确认后仅当前账号无法再从公开货盘查看或下载该记录，其他用户、统计、SKU 用量、矩阵任务和文件到期清理不受影响。

公开货盘的公司管理员及获授权货盘管理员可在“生成记录 → 公司任务 → 详情”查看本公司任务的任务错误、每条标题的来源、兜底数量及 AI 生成失败原因，任务已完成时也保留标题兜底原因；历史兜底记录缺少具体原因时明确提示未保存。普通用户只可查看自己的任务，其他公司的任务不可访问。

词库标题逐轮诊断保存在标题记录快照的 `title_diagnostics` 中，记录校验策略版本、模型原始标题、基础格式整理后的标题、选定关键词及标签、必含词组、可选营销词及未采用情况、字符数、失败阶段和原因。程序只去除标题首尾空白，不按内置词表或导入标签删除内容词；历史删除诊断原样保留。调用前先保存本轮记录，任务恢复时将未完成轮次标记为中断，不覆盖已保存的历史；兜底标题沿用同一标题记录，保留 AI 失败诊断。公开货盘可携带正常登录凭据调用 `GET /supply/jobs/{任务ID}/title-diagnostics` 查询，权限与任务详情一致；接口只返回诊断及关联的标题事实，不返回完整配置或密钥。常规任务详情不附带逐轮原文。历史标题未保存诊断时返回 `diagnostics: null`，不能还原未记录的模型输出；诊断时间使用 UTC。原词未匹配仅记录诊断，不触发成文失败；新生成结果及历史记录展示均不再附带“按首图描述，请核对其他 SKU”提示。

马来西亚与印尼的分类、别名、标签、关键词、模板词库配置、导入记录、统计及生成缓存按公司和站点独立保存；印尼首次使用为空库，仅在首次保存或导入时初始化内置标签，不复制或自动翻译马来西亚数据。导入弹窗可下载当前站点模板，已整理关键词的词语列分别为“马来语词语”和“印尼语词语”；从商品标题提词时仅提取对应语言原文中的连续词组。词库管理页、单条和批量草稿弹窗分别选择站点，默认马来西亚，语言随站点确定。批量所有组合共用本次选择的站点；切换后保留标题文本、清除旧生成关联，旧词库结果须重新生成或手动编辑确认后提交。普通提示词生成行为保持原样。

标题 Worker 默认并发处理 3 个后台任务（`TITLE_WORKER_CONCURRENCY`），同一进程内的标题生成和提词请求共享最多 10 个处理槽位（`TITLE_ITEM_CONCURRENCY`），并发上限不会按任务数相乘。批量标题在任务内并发生成，各组合使用独立数据库会话，每完成一项即保存结果并更新进度；单项生成失败不阻塞其他组合。导入任务内部仍逐行提词，可与其他后台任务同时处理。任务领取、进度保存和心跳续租保留数据库租约校验，取消或接管后拒绝旧执行者回写；进程停止时不再领取新任务，意外中断的任务通过租约过期接管恢复。两个并发设置分别允许 1–20 和 1–10，每个 Worker 进程独立计数。

标题生成固定使用 `deepseek-flash` 并关闭思考，词库方式每条最多四次成文请求，调用前记录次数。公司管理员在“成员管理”为每位员工配置个人 DeepSeek 密钥；货盘继续使用公司货盘密钥，密钥加密保存，不写入任务快照。词库属性识别结果、选词、来源、相似提示和实际采纳记录可追溯。近 90 天同市场同品类的已采纳标题参与相似度检查，`TITLE_JACCARD_THRESHOLD`（默认 0.85）和 `TITLE_TEXT_THRESHOLD`（默认 0.90）可用于校准。普通提示词标题及人工标题不会自动套用词库校验；关联词库生成记录的内部草稿标题保存后才计入词库采纳统计，货盘标题在表格成功导出后计入。

词库请求仅发送已确认属性、首图、筛选后的适用词组、模板标题要求及本次表达偏好，不发送整库。词组匹配由后端执行，属性冲突需要运营确认；没有视觉能力时退回模板事实。仅接受完整的 JSON 响应，成文后检查站点语言参数、字符限制和单行纯文本格式。核心品类、选定词组及品牌原词通过提示词约束，程序不再因原词缺失、拼写形式或品牌大小写变化而拒绝标题；人工修改标题同样不做原词保留校验。原词匹配仍用于诊断和关键词采纳统计，不将改写内容自动计为原词采纳。目标语言及未确认属性通过提示词约束，不按常见词表、内置材质功能词或导入工艺品牌词进行字面拒绝，也不执行禁用词处理。自动检查不能替代对应语言的运营抽检，模拟测试也不证明真实模型的语言质量。

批量任务在后端逐组处理并持久化记录。运营端关闭弹窗会请求取消任务，保留已生成结果；刷新或断开页面本身不会删除后端任务，可在“标题词库 → 使用统计”查看。手动编辑后如需 AI 重写，先点击“允许 AI 重写”。标题通过校验后由用户确认创建草稿，不自动发布。前端测试在 `frontend` 目录运行 `npm test`，需要 Node.js 22.6 或更新版本，不调用真实 AI。

前端先换取预签名地址，再并发 PUT 到 R2，最后提交保存。

| 场景 | 入口 | 并发 |
| --- | --- | --- |
| TK 采集箱移入草稿 | `POST /tk-collection/presign` → PUT → `POST /tk-collection/finish-image` | 6 件商品，每件 3 张，合计最多 18 张 |
| 素材库批量上传 | `POST /material-assets/presign` → PUT → `POST /material-assets/commit` | 8 路 |
| 新增模板的模板图 + 尺码图 | `POST /uploads/presign`（category 为 `template` / `template-size-chart`）→ PUT → 随模板提交 | 两张并行 |
| 产品白底图 | `POST /uploads/presign`（category 为 `template-white`）→ PUT → 随白底图提交 | 单张 |
| AI 创作页印花图 | `POST /uploads/creative-asset/presign` → PUT | 4 路 |

TK 采集箱设置模板只生成临时 SKU 并保存模板信息。直接导出和随机导出可使用未转存的原图链接及临时 SKU，原链接可能过期。移入草稿时，同公司同模板下内容相同的 SKU 图复用已有素材编码，其余生成正式编码。

TK 采集箱移入草稿期间须保持页面打开。浏览器下载并解码图片、检查大小和像素数、计算 SHA-256，直传时携带签名绑定的 `x-amz-checksum-sha256`。API 核对临时对象信息后，通过 R2 桶内复制保存正式文件，不回读文件正文。需为 API 配置对应桶的读写和复制权限，临时目录 `image-upload-tmp/` 可配置过期规则。失败后重试会复用已登记图片。跨域下载受限时由已绑定的插件协助下载。

按[采集插件说明](chrome-extension/README.md)绑定账号并刷新页面，在商品采集箱点击「采集」可批量提交 TikTok 商品链接和分享短链。插件在本机浏览器执行采集，ERP「采集记录」保存本人各批次进度和结果，支持重试失败项及继续未处理项。

在商品采集箱的「随机导出」中，先新增并保存个人策略，再点击策略旁的导出按钮下载 Excel。策略按账号保存，可编辑或删除。每次从所选产品模板下的全部可用商品中随机抽取 1–100 条，不受采集箱列表筛选影响，同批不重复，跨批可重复。商品不足时仍可保存策略，生成前需补足商品或编辑策略调整数量。

单张失败只重试该张，素材库已成功的地址会保留，重新提交时不会重复上传。

**商品草稿没有独立的尺码图上传。** 草稿一律沿用所选产品模版的 `size_chart_url`，由 `POST /drafts/from-material-assets` 在服务端从模板取值写入，前端不再提交该字段；如需更换尺码图，请修改产品模版。

商品标题去除首尾空白后必须为 25-255 个字符。创建商品草稿只保存本地记录，不会自动调用妙手；用户需要在商品草稿列表点击“发布至妙手”，系统才会创建妙手公共草稿箱商品并继续认领到 TikTok 采集箱。任一步失败时本地草稿都会保留，可从列表重试。

发布至妙手及导出 TikTok、Shopee 表格时，Color 属性值按草稿原始 SKU 图顺序使用 `Color 1`、`Color 2` 等名称，每个商品从 1 开始；同一 SKU 图的所有尺码共用一个 Color 值。规格图片继续关联原始 SKU 图，最终货号/卖家 SKU 仍为 `基础 SKU-尺码`（例如 `M05LRKJLCUYC-S`）；无尺码时只使用基础 SKU。首图和轮播图的编排不影响 Color 编号。此规则用于新建妙手采集箱商品和新导出的表格，不会自动修改已有外部商品。

直传后图片地址由前端提交，服务端在落库处兜底校验：`/material-assets/commit` 校验地址落在当前公司 `material/company/{id}/` 下；模板新增/更新校验 `cover_url`、`size_chart_url` 落在当前公司 `template/` 或 `template-size-chart/` 下。为兼容 R2 之前的历史地址，更新时若字段值与库中现有值一致则直接放行，不强制回溯改造。

`POST /uploads/presign` 的 `category` 走服务端白名单（当前为 `template`、`template-size-chart`、`template-white`），签名本身始终绑定调用方公司。

部署前需在 R2 Bucket 的 **Settings → CORS Policy** 配置前端域名的 PUT 跨域权限，例如：

```json
[
  {
    "AllowedOrigins": [
      "https://erp.haitoro.com",
      "http://localhost:5173"
    ],
    "AllowedMethods": ["PUT"],
    "AllowedHeaders": ["Content-Type", "Content-Length", "x-amz-checksum-sha256"],
    "ExposeHeaders": ["ETag"],
    "MaxAgeSeconds": 3600
  }
]
```

生产环境删除 `http://localhost:5173`；如果 Cloudflare 控制台拒绝 `Content-Length`，可将 `AllowedHeaders` 改为 `["*"]`。修改 CORS 后需要重新生成预签名 URL 再测试，旧签名不要复用。

超级管理员后台“平台概览”会显示待处理、运行中、重试中、最终失败、最早排队时长、每模型积压、近一小时吞吐和近 15 分钟失败率。默认在待处理超过 200 个任务、最早排队超过 10 分钟或近 15 分钟失败率超过 10% 时标红。

正式桶中的历史图片和已采用图片不设置自动过期，不能仅依据 `generated/` 等历史路径判断是否仍被引用。直存候选使用独立 pending 桶，在 **Settings → Object Lifecycle Rules** 配置全桶 30 天删除；采用后由系统复制到正式桶，原候选等待生命周期清理。

两段式印花贴合的中间图统一写入 `print-fit-intermediate/` 前缀，直存时位于候选桶，服务器转存时位于图片桶。可在对应桶中按此前缀设置较短的删除周期，例如 3 天。重试时若中间图已失效，任务会重新执行第一段。

> Docker Compose 中的密码仅用于本地开发。生产环境必须通过密钥管理服务配置数据库密码、JWT 密钥和妙手凭据加密密钥。

矩阵使用的货盘 XLSX 和连接器发布包保存在私有 R2 桶。通过 `R2_HUB_EXPORT_BUCKET` 配置该桶。
