# 住户收入差距核算台（Flask + SQLite）

住户收入调查定稿前，用来把**全市等权基尼系数**按户对收入绝对差拆成
**同区住户贡献**与**跨区住户贡献**两项；两项沿用同一个全市分母，
满足 `同区贡献 + 跨区贡献 = 全市基尼`。

## 启动

### 方式一：Docker Compose（推荐）

```bash
docker compose up --build
```

- 容器内 gunicorn 监听 `5000`；
- 宿主机同时发布 <http://127.0.0.1:5000> 与 <http://127.0.0.1:8000>（都转到容器 5000）；
- SQLite 底表绑定挂载在 `./data/survey.db`；
- `GET /health` 为健康检查。

### 方式二：本地 Python 直接运行

```bash
pip install -r requirements.txt
python app.py            # 或 python wsgi.py，默认 0.0.0.0:5000
# 也可用：flask --app app run --host=0.0.0.0 --port=5000
```

可用环境变量：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `PORT` | `5000` | `python app.py` 监听端口 |
| `GINI_DB_PATH` | `./data/survey.db` | SQLite 底表路径（Compose 中为 `/data/survey.db`） |

运行测试：

```bash
pip install pytest
python -m pytest
```

## 使用流程

1. 打开首页，初始为“无数据”。
2. 在 **“1. 导入住户底表 CSV”** 上传底表：三列 `户号,区,年收入`。
   - 户号：非空、表内不得重复（保留前导零，按文本处理）；
   - 区：非空文本；
   - 年收入：`0～10,000,000` 的整数元（容忍千分位、`￥`、结尾“元”、`120000.0` 这类整数值写法；拒绝负数、超上限、非整数）；
   - 支持带 BOM 的 UTF-8 与 GB18030（Excel 中文导出），支持常见中英文表头别名与无表头三列文件。
3. 在 **“2. 上传勘误表 CSV”** 上传同格式勘误：
   - 户号不得重复，且必须是当前底表已有户，否则**整批退回**；
   - 每行给出更正后的“区 + 年收入”；只改一项时另一项可照抄原值，也可留空（或只提供两列）表示不变；
   - 整批在**一个 SQLite 事务**内校验/更新，任一行失败全部回滚。
4. 页面显示全市基尼、同区贡献、跨区贡献、分区汇总与当前底表明细；
   也可访问 `GET /api/stats` 获取完整 JSON。
5. “可试的改收入 / 换区样例”卡片按**当前底表真实户号**实时生成单行勘误，
   可一键试用，也可下载对应 CSV 再走上传流程。空库时点击会先载入 6 户演示底表。
   配套静态文件在 `app/static/samples/`（演示底表 + 两个勘误样例）。

## 计算口径

设 `n` 为户数、`S = Σx_i` 为全市年收入合计：

```
G        = Σ_i Σ_j |x_i − x_j| / (2 n S)
C_同区   = Σ_{i,j 同区} |x_i − x_j| / (2 n S)
C_跨区   = Σ_{i,j 跨区} |x_i − x_j| / (2 n S)
```

- 三项共用同一个全市分母 `2 n S`，且 `C_同区 + C_跨区 = G`；
- 用无序户对 `i<j` 时 `G = P/(nS)`，分子分母同时减半，数值完全相同；
- “排序 + 前缀和”在 `O(n log n)` 内精确计算户对绝对差合计（Python 大整数，无累计误差），
  **不逐档扫描收入分布**（不遍历 0～1000 万的收入档）；
- 勘误写入只按主键点查/UPDATE 勘误表内户号，**不读取、不重写未更正户的明细**；
  统计时才对整批勘误后的完整样本做一次只读重算；
- 无样本（`n=0`）页面与接口标为 **无数据**；
  收入非负，`S=0` 即所有收入为 0，此时基尼与两项贡献均记 `0`；
- **仅改归区**时收入多重集不变，故全市基尼不变；同区/跨区项按新区划重新计算。

## HTTP 接口

页面（表单提交后直接回显结果页，校验失败也返回带 `role="alert"` 的 200 页面）：

| 方法与路径 | 作用 |
| --- | --- |
| `GET /`（别名 `/result` `/results` `/gini` `/stats`） | 结果页 |
| `POST /households/import`（别名 `/import` `/api/import` `/api/households`） | 导入/整表替换底表 |
| `POST /errata/upload`（别名 `/errata` `/api/errata`） | 上传勘误整批更新 |
| `POST /examples/apply`（字段 `kind=income|district`，别名 `/api/example`） | 一键样例 |
| `GET /examples/income.csv`、`/examples/district.csv` | 下载与当前底表匹配的样例 |
| `GET /health` | 健康检查 |

JSON：

- `GET /api/stats`：`status = no_data | all_zero | ok`，含 `gini`、
  `same_district_contribution`、`cross_district_contribution`、统一分母、
  有序/无序两种绝对差分子及分区明细；
- `GET /api/households`：当前底表全部行；
- `POST /api/import`、`POST /api/errata`、`POST /api/example`：
  支持 multipart（字段名可为 `file/csv/upload/data` 等，缺省取第一个文件字段），
  也支持直接把 CSV 作为原始请求体；校验失败返回 `400/422` 与 `issues`，写入失败返回 `500`。
- 向页面路由发 JSON（`Accept: application/json`）或调用 `/api/*` 会得到 JSON 响应。

## 原子性保证

- 上传内容先在内存中整份解析、逐行校验（含表内户号重复），通过后才碰数据库；
- 导入：单事务 `DELETE` + 批量 `INSERT`，失败回滚，旧表保留；
- 勘误：单事务点查户号存在性 + 逐行 `UPDATE`，未知户号/重复户号/写入异常全部回滚；
- 统计结果不落地，每次从事务提交后的底表只读重算，因此“底表不变 ⇒ 结果不变”。

## 目录结构

```
app/
  __init__.py      # Flask 工厂、模板过滤器、模块级 app
  db.py            # SQLite 连接、schema、事务上下文
  parsing.py       # CSV 解码、表头识别、收入解析、整批校验
  stats.py         # 基尼与同区/跨区分解（排序+前缀和，纯函数）
  services.py      # 导入/勘误事务、样例生成、演示数据
  routes.py        # 页面与 JSON API
  templates/index.html
  static/style.css, app.js, samples/
tests/             # 49 个 pytest 用例（暴力对照、解析、HTTP、原子回滚）
Dockerfile  docker-compose.yml  requirements.txt  wsgi.py  app.py
```

## 自测情况

开发环境无 Docker 可执行文件，已在本机 Python 3.11 安装 Flask/pytest/gunicorn 后完成：

- `python -m pytest`：**49 passed**，包含：
  - 统计量与 `O(n²)` 暴力枚举随机对照、已知数值算例；
  - 无数据、全零、单户、同区/跨区边界；
  - “仅换区 ⇒ 基尼不变、拆分改变”；
  - CSV 表头别名/BOM/GB18030/无表头/重复户号/非法收入；
  - HTTP 导入、勘误、未知户号整批回滚、重复户号、留空=不变、两列勘误；
  - 样例按钮与样例下载；
  - 用约束冲突模拟真实写入失败，验证旧底表与结果不变。
- 启动真实服务（Flask dev 与 gunicorn 两种入口）用 curl 走完全流程，
  并用独立暴力脚本核对页面/API 数值一致；
- 20 万户规模 sanity：导入约 2.0s、全量统计约 0.5s、200 行勘误（含重算）约 0.6s。

## 尚未完成 / 限制

- **未在本环境实际执行 `docker compose up --build`**（沙箱内没有 docker/podman），
  仅校验了 Compose YAML、Dockerfile 与等价的 gunicorn 启动命令；需在有 Docker 的环境做最终确认。
- 未用真实浏览器（Playwright/Chromium）做点击级自动化；页面为无 JS 也可完整提交的传统表单，
  仅用少量 JS 回显文件名，关键流程已由 Flask 测试客户端与 curl 覆盖。
- 页面预览最多渲染前 500 户，全量明细走 `/api/households`；统计始终基于全量样本，不受预览上限影响。
- 未做登录鉴权（按单机/内网统计员工具定位）。
