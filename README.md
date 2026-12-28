# MOZA RACING US Price Monitor

美国渠道价格自动监控系统，每日自动抓取 Amazon/BestBuy/B&H/Newegg/Adorama/Walmart/官方站 的 MOZA RACING 产品价格，对比 MSRP，检测异常，可视化展示。

---

## 快速启动

### Windows
双击运行：
```
start.bat
```

### macOS / Linux
```bash
chmod +x start.sh
./start.sh
```

启动后自动打开浏览器访问：**http://127.0.0.1:5000**

---

## 目录结构

```
PriceMonitor/
├── start.bat              # Windows 一键启动
├── start.sh               # macOS/Linux 一键启动
├── webapp/
│   └── index.html         # 前端 WebApp（双模式：在线/离线）
└── backend/
    ├── app.py             # Flask 主程序 + 所有 API 接口
    ├── database.py        # SQLite 初始化 + 种子数据
    ├── crawl_engine.py    # 爬取引擎（调度各渠道爬虫）
    ├── requirements.txt   # Python 依赖
    ├── data/
    │   └── price_monitor.db    # SQLite 数据库（自动生成）
    └── scrapers/
        ├── __init__.py    # 爬虫注册表
        ├── base.py        # 基类（重试/延时/请求头轮换）
        ├── amazon.py      # Amazon US
        ├── bestbuy.py     # Best Buy
        ├── bhphoto.py     # B&H Photo
        ├── newegg.py      # Newegg
        ├── adorama.py     # Adorama
        ├── walmart.py     # Walmart
        └── mozaofficial.py  # MOZA 官方站
```

---

## API 接口一览

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/dashboard` | 仪表盘统计数据 |
| GET | `/api/prices` | 价格快照列表（支持搜索/筛选/分页） |
| GET | `/api/history?product_code=X&channel=Y&days=30` | 历史价格趋势 |
| GET | `/api/products` | 产品列表 |
| POST | `/api/products` | 新增产品 |
| PUT | `/api/products/:id` | 更新产品 |
| DELETE | `/api/products/:id` | 删除产品 |
| GET | `/api/channels` | 渠道列表 |
| POST | `/api/channels` | 新增渠道 |
| PUT | `/api/channels/:id` | 更新渠道 |
| DELETE | `/api/channels/:id` | 删除渠道 |
| GET | `/api/tasks` | 任务日志 |
| POST | `/api/crawl` | 手动触发爬取 |
| GET | `/api/crawl/status` | 爬取任务状态 |
| GET | `/api/settings` | 获取设置 |
| POST | `/api/settings` | 保存设置 |
| GET | `/api/export?format=csv` | 导出 CSV |

---

## 离线模式

如果后端未启动，直接双击 `webapp/index.html` 打开，WebApp 会自动切换到**离线模拟模式**：
- 所有数据保存在浏览器 localStorage
- "Run Crawl" 按钮生成模拟随机价格数据
- 功能完整，但不连接真实电商网站

---

## 技术栈

- **前端**：纯 HTML + CSS + JavaScript（Chart.js 4.4）
- **后端**：Python 3.10+ / Flask 3.0 / APScheduler
- **数据库**：SQLite（本地文件，无需安装）
- **爬虫**：requests + BeautifulSoup4

---

## 定时爬取

系统默认每天 **08:00 美东时间（ET）** 自动执行爬取。可在 WebApp 的 **Settings** 页面修改时间和时区。

---

## 注意事项

1. **反爬**：Amazon 等平台有较强的反爬机制，首次可能返回空数据，属正常现象
2. **频率**：建议保持每天一次，避免过于频繁触发封禁
3. **抓取失败**：没有成功观测的 SKU 标记为 Missing；如果全部渠道失败，保留上次观测快照。线上不再自动生成模拟价格。
4. **数据库**：位于 `backend/data/price_monitor.db`，可用 DB Browser for SQLite 直接查看


## 运营与数据完整性

- 本次版本只向后端写入实际抓取的报价。旧数据库未标记来源的记录迁移为 `unverified`，保留历史记录以供审计，但不会参与实时告警、趋势或 CSV。首次成功抓取后替换旧快照。
- 直接用文件方式打开页面仍可体验离线模拟；该模式不会向服务端写入模拟报价。
- `PRICE_MONITOR_DB_PATH` 可指定持久化 SQLite 路径；Render 临时磁盘不能保证重启时保留数据库。备份数据库后再部署。
- 建议在生产环境设置 `PRICE_MONITOR_WRITE_TOKEN`（随机高熵密钥）。启用后，写入 / 删除 / 抓取等操作要求 Bearer token；页面会在需要时询问并仅在当前页面内存保留。读接口保持公开。未设置该变量时兼容原有客户端，写 API 仍无身份验证。
- 如需 GitHub Pages 等跨域前端，配置 `PRICE_MONITOR_ALLOWED_ORIGINS` 为逗号分隔的精确来源（例如 `https://diorleo.github.io`）。默认仅允许同源写入。
- Render 当前使用单 worker，进程内抓取锁依赖该配置；不要直接增加 workers 而不采用跨进程任务锁。

### 回归测试（无需访问零售商）

```bash
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

离线测试验证数据来源、全失败保留快照、分页校验、设置校验、鉴权、价格币种及型号匹配。真实电商端到端测试仍需在合法可访问的运行环境中执行。


### 实时来源与图表

- 官方 US 店铺先验证活动币种为 USD，再从公开 Shopify 目录读取当前可售变体价格；拒绝将原价、其他版本、配件或重复商品链接当作同一 SKU 的真实报价。覆盖率不足时保留 Missing。
- 图表库 Chart.js 4.4.0 及 MIT 许可随 webapp 静态文件提供，无需浏览器访问外部 CDN。

### 部署预检与来源覆盖（P0）

- Render 可使用只读 `/healthz` 检查 SQLite 可读性；返回服务名及部署 commit（若有），不执行采集、不写入数据库。
- Newegg 使用新版商品卡片中独立的 current-price 字段，不使用促销差价、价格范围或原价作为当前成交报价。MOZA 官方商品名称映射同时校验已审阅的 SKU、原始目录名、handle 和商品标题，变更后仍需重新核对。
- Amazon、Best Buy、B&H、Adorama 等未取得可靠报价时继续显示 Missing。Best Buy 官方开发者产品 API 可用于有权限的进一步集成（需自备开发者 API key）：https://developer.bestbuy.com/apis 。
- 生产持久化需要实际 Render 服务的磁盘/数据库配置；默认 SQLite 本地路径不等于持久磁盘。不要在未知磁盘配置下直接部署替换。
