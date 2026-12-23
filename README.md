# Hive Atlas · Hive 数仓数据字典可视化工具

基于 **Python 3.6+ 标准库** 构建的零依赖 Hive 数据字典 Web 应用。支持从 CSV 快速解析库表结构、自动推断数仓分层与表级血缘关系，并提供 **3D 拓扑星图**、**字典检索**、**多维统计** 与 **版本变更** 四个交互视角。

## 界面预览

### 1. 3D 拓扑星图
支持拖拽旋转、滚轮缩放、流光血缘粒子，以及在 **按数仓分层 / 按 Schema 聚类 / 按数据源分组** 三种空间视角间平滑切换。

![3D 拓扑星图](docs/screenshots/3d.png)

### 2. 字典检索
支持跨 Schema、表名、字段名、注释与加工逻辑的实时高亮检索，可在 **按表卡片** 与 **按字段明细** 之间切换，点击表即可滑出详情抽屉查看上下游血缘。

![字典检索](docs/screenshots/explorer.png)

### 3. 多维统计
提供数仓分层、Schema 字段分布、数据类型占比及各 Schema 注释完整率统计，点击柱状条可直接下钻检索；并内置 **Label 数量统计（可保存筛选规则）** 面板。

- 支持按 Schema / 表名 / 字段名的包含与排除规则实时预览并统计每张表的 `COUNT(DISTINCT lower(col_name))` 及跨表去重总数。
- 通配符 `%` / `*` 匹配任意字符，`_` 按字面下划线匹配（例如 `%_id` 不会误排 `valid`），大小写不敏感；支持直接粘贴 `'col_a', 'col_b'` 等带引号 SQL 列表。
- 可选启用反连接排除（`LEFT JOIN ... IS NULL`），排除参考 Schema / 表中已存在的同名字段。
- 支持一键复制 TSV、导出 CSV，规则持久化保存在本地 `versions/filter_rules.json`（已加入 `.gitignore`，可通过 `DATADICT_RULES_PATH` 环境变量覆盖）。

![多维统计](docs/screenshots/analytics.png)

## 核心特性

- **纯 Python 3.6+ 标准库后端**：无第三方 pip 依赖，开箱即用。
- **零外部 CDN 前端**：原生 HTML5 Canvas 3D 渲染与深浅双主题支持，离线环境同样流畅运行。
- **CSV 热导入**：支持在页面右上角直接上传本地 CSV 数据字典，自动兼容中英文或空格/下划线变体表头。

## CSV 数据格式说明

默认读取项目根目录的 `sample_data.csv`，支持以下列（表头大小写与下划线/空格自动兼容）：

| 列名 | 说明 |
| --- | --- |
| `schema` | 数据库 / Schema 名称 |
| `table` | Hive 表名 |
| `columns` | 字段名称 |
| `column comment` | 字段中文注释（可选） |
| `data type` | 字段数据类型（含逗号的类型如 `"DECIMAL(18,2)"` 需加英文双引号） |
| `layer` | 自定义分层名称（可选，兼容 `domain` / `category` / `subject`；留空时按表名与 Schema 自动推断） |
| `upstream` | 显式上游/关联表名（可选，兼容 `related_tables` / `parent_table`） |
| `source` | 数据来源系统或上游表（可选） |
| `logic desc` | 字段加工 / 清洗逻辑说明（可选） |

> 若 `source`、`logic desc`、`upstream` 均未维护，系统会自动基于共享关联键字段（如 `cust_id`、`acct_id`、`prod_cd` 等，已过滤 `dt`、`status_cd` 等通用字段）推断表间关联连线；同时维护显式血缘与共享关联键时，可在 3D 视图底部切换 **血缘 / 字段关联 / 全部**。

## 版本管理与变更追踪

导入 CSV 时，系统会自动从文件名提取版本号（例如 `Data_Dict_2026-12-10.csv` → `2026-12-10`；也支持 `YYYYMMDD` 或 `v1.2` 等格式），并将快照持久化保存在本地 `versions/` 目录（已加入 `.gitignore`）。

- **自动归属新增版本**：按时间顺序计算每张表和每个字段首次出现的版本（`added_in`），即使先导入较新版本再补导旧版本也能自动重算。
- **版本变更视图**：在顶部 **版本变更** 标签页查看版本时间线、切换历史快照、对比任意两个版本的新增/移除表与字段，或点击 **3D 高亮新增** 在拓扑图中突出显示新增表与新增字段所在表。
- **检索与重置**：支持在字典检索中按 **新增版本** 筛选；点击右上角 **重置** 仅切回内置示例数据，不会删除已保存的历史版本快照。

## 快速启动

```bash
python3 app.py
```

默认监听 `http://127.0.0.1:8080`，可通过环境变量调整监听地址、端口与上传上限：

```bash
PORT=9000 python3 app.py
# 局域网访问
HOST=0.0.0.0 PORT=9000 python3 app.py
# 调整 CSV 上传大小上限（单位 MB，默认 50）
DATADICT_MAX_UPLOAD_MB=100 python3 app.py
```

### 在 Cloudera CML / CDSW 中作为 Application 部署

- 自动读取 `CDSW_APP_PORT`（优先级高于 `PORT` 和 `CDSW_READONLY_PORT`），无需硬编码端口。
- 默认绑定 `127.0.0.1`，跳过容器内可能阻塞的反向 DNS 查询（`getfqdn`），并在启动时立即刷新 stdout 日志。
- 内置 `/healthz` 健康检查端点（同时支持 `GET` / `HEAD` 返回 `200 OK`），默认根路径 `/` 和 `/?...` 同样返回 `200 OK`。

## Apache Atlas 直连同步（Kerberos SPNEGO）

除 CSV 上传外，可在右上角点击 **Atlas 同步**，在界面中配置并保存 **Database / Table 白名单**，直接从 Apache Atlas REST API 拉取 `hive_table` 字段结构（含分区键、自动跳过已删除列与 0 字段空表）以及真实表级血缘（`hive_process` / `spark_process`），同步结果自动写入 `versions/` 快照并激活版本对比与 3D 血缘视图。

- **依赖按需加载**：未调用 Atlas 同步时保持纯标准库零依赖启动；开启 Kerberos 直连时使用环境中的 `requests` 与 `requests_kerberos`（Cloudera CML 默认已预装）。
- **地址自动探测**：优先读取 `DATADICT_ATLAS_URL` / `ATLAS_URL` 环境变量，其次扫描常见 Cloudera 配置目录（`/etc/hive`、`/etc/spark`、`/etc/atlas`、`/etc/hadoop`、`/opt/cloudera`）中的 `atlas.rest.address`。支持逗号分隔的 HA 地址。
- **白名单配置持久化**：保存在 `versions/atlas_config.json`（已随 `versions/` 加入 `.gitignore`，可通过 `DATADICT_ATLAS_CONFIG_PATH` 覆盖）。支持勾选整库（可叠加表名通配符/排除规则）或展开某库精确勾选指定表。
- **分层策略（Layer）**：支持读取 Atlas `classifications` / `meanings` / `labels` 并提供 5 种分层策略：`auto`（默认：自定义规则 → Atlas 标签 → 数仓前缀 → 多库按 Schema / 单库按表前缀）、`schema`、`prefix`（3 段及以上取前 2 段如 `dep_account_cash` → `DEP_ACCOUNT`，2 段取第 1 段）、`lineage`（按血缘层级 `L0`..`L10` 自底向上分层）、`dw_only`；可叠加自定义规则（如 `raw_*, stg_* = STG`、`mart_db.* = MART`）。
- **可选定时同步（CML Job）**：可复用页面保存的同一份白名单配置，通过 CML Job 定时运行：

```bash
python3 atlas_sync.py
# 可选指定快照版本名
python3 atlas_sync.py 2026-12-23
```
