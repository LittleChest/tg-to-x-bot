# Telegram 频道 → X 转发机器人（Python / `getUpdates` + `twifork` + Cloudflare D1）

基于 **Python 3.10+ (`asyncio`)**、**Telegram Bot API `getUpdates` 长轮询**、**Cloudflare D1 云端持久化** 以及 **[`twifork[impersonate]`](https://github.com/PawiX25/twifork)**（无需 X 官方 API Key，通过浏览器 Cookie 与 TLS 指纹伪装发推）实现的确认式转发机器人。

## 功能特性

- **无本地磁盘状态（Cloudflare D1 持久化）**：所有消息映射、相册聚合、防重状态锁与 `getUpdates` 偏移量均通过 Cloudflare D1 REST API 持久化在云端，支持随时迁移/重建运行环境而不丢失已转发记录。
  > **为什么选 D1 而不是 KV**：D1 强一致、支持原子条件更新防双击重复发推，且免费版提供每日 **500 万次读 / 10 万次写 / 5GB 存储**（KV 免费版每日仅 1,000 次写且为最终一致）。
- **讨论组按钮确认转发**：新频道消息（含多图/视频相册自动聚合）会先在绑定的讨论组回复一条带 **「转发到 X」** 按钮的提示消息，仅频道或讨论组管理员可点击。
- **自动过滤**：静默跳过转发消息（`forward_origin`）、外部引用（`external_reply`）、投票（`poll`）、转发 Story 以及无有效文本/媒体的忽略类型消息。
- **完整内容与富文本处理**：
  - 仅提取并转发 **文本 + 图片（≤5MB）+ 视频/GIF（≤20MB）**；其他附件（文档、音频、贴纸等）自动忽略并在按钮消息中给出 `⚠️` 警告。
  - `@提及` 自动转为 `@ 用户名`（防止在 X 误提及他人）；超链接转为 `文本（链接）`；引用块直接转发并与相邻正文用空行分隔。
  - 精确按 Telegram UTF-16 实体偏移计算，包含 Emoji 时不会错位。
- **自动 X 串推（Thread）**：按 X 加权字数（280 字符、URL 固定占 23、CJK/全角/Emoji 占 2）与单推媒体上限（最多 4 图或 1 视频/GIF）自动拆分，仅多条串推附带 `(i/N)` 编号，单条推文不加任何额外尾注。
- **回写原频道链接与编辑同步**：
  - 转发成功后自动删除讨论组按钮消息，并在原 Telegram 频道消息末尾无损插入：
    ```
    \n
    [**在 X 上查看**](https://x.com/<username>/status/<id>)
    ```
  - 自动忽略机器人自身回写链接触发的编辑事件；若人工编辑已转发的频道消息，讨论组会弹出 **「同步更新到 X（删旧重发）」** 按钮。
  - 若新频道消息回复了本频道已转发旧消息，自动关联为对应 X 串推的回复。
- **开机自愈与无痛切换**：启动时自动在 D1 建表/建索引、调用 `deleteWebhook` 清除旧 Webhook（避免 `getUpdates` 409 冲突），并从 D1 恢复上次中断任务与 `update_id` 偏移量。

---

## 快速开始

### 1. 安装依赖

要求 **Python 3.10+**（推荐 3.12）：

```bash
python3 -m venv .venv
source .venv/bin/activate

pip install "twifork[impersonate]"
pip install -e .
```

> 或直接执行 `pip install -r requirements.txt` 后运行 `PYTHONPATH=src python -m tg_to_x`。

### 2. 创建 Cloudflare D1 数据库与 API Token

1. 登录 [Cloudflare Dashboard](https://dash.cloudflare.com/)：
   - 进入 **Storage & Databases → D1 SQL Database → Create**，新建一个数据库（例如 `tg-to-x-bot`），复制其 **Database ID (UUID)**；
   - 在右侧或浏览器地址栏复制 **Account ID**。
2. 进入 **My Profile → API Tokens → Create Token → Create Custom Token**：
   - 权限添加：**Account → D1 → Edit**；
   - 创建并复制 `CLOUDFLARE_API_TOKEN`。

> 无需手动建表：机器人首次启动时会自动通过 D1 REST API 创建所需表与索引。

### 3. 准备 X（Twitter）Cookies

X 已下线脚本密码登录流程，`twifork` 需要使用浏览器登录后的 Cookie（只需 `auth_token` 和 `ct0`）：

1. 在浏览器登录 [x.com](https://x.com)。
2. 打开开发者工具（F12）→ **Application / 存储** → **Cookies** → `https://x.com`，复制 `auth_token` 和 `ct0` 的值。
3. 在项目根目录创建 `cookies.json`：

```json
{
  "auth_token": "你的_auth_token",
  "ct0": "你的_ct0"
}
```

> 也直接兼容浏览器插件（如 Cookie-Editor / EditThisCookie）导出的 JSON 数组格式，或者直接通过环境变量 `X_AUTH_TOKEN` / `X_CT0` 提供。

### 4. 配置 Telegram Bot 权限与环境变量

1. 在 [@BotFather](https://t.me/BotFather) 创建机器人并获取 `TELEGRAM_BOT_TOKEN`。
2. 将机器人加入**频道**设为管理员，并授予 **编辑他人消息（Edit messages）** 权限。
3. 将机器人加入频道绑定的**讨论组**设为管理员，并授予 **删除消息（Delete messages）** 权限。
4. 复制 `.env.example` 为 `.env` 并填写配置：

```bash
cp .env.example .env
```

必填项：

| 变量名 | 说明 |
| --- | --- |
| `TELEGRAM_BOT_TOKEN` | Telegram Bot Token |
| `TELEGRAM_CHANNEL_ID` | 频道 ID（通常为 `-100...`） |
| `TELEGRAM_DISCUSSION_GROUP_ID` | 绑定的讨论组 ID（通常为 `-100...`） |
| `CLOUDFLARE_ACCOUNT_ID` | Cloudflare Account ID |
| `CLOUDFLARE_D1_DATABASE_ID` | Cloudflare D1 Database UUID |
| `CLOUDFLARE_API_TOKEN` | 具备 `Account:D1:Edit` 权限的 API Token |
| `X_COOKIES_FILE` | Cookie 文件路径（默认 `cookies.json`），或改填 `X_AUTH_TOKEN` + `X_CT0` |

常用可选项：

| 变量名 | 默认值 | 说明 |
| --- | --- | --- |
| `X_IMPERSONATE` | `chrome124` | `twifork` 浏览器 TLS 指纹伪装标识 |
| `X_PROXY` / `TELEGRAM_PROXY` / `CLOUDFLARE_PROXY` | 空 | HTTP / SOCKS5 代理地址 |
| `HEALTH_PORT` / `PORT` | `10000` | 健康检查 HTTP 监听端口（监听 `0.0.0.0`，任意路径/方法均返回 `200 ok`，设 `0` 可关闭） |
| `POLL_TIMEOUT` | `30` | `getUpdates` 长轮询超时秒数 |

### 5. 启动机器人

```bash
tg-to-x-bot
# 或
python -m tg_to_x
```

启动后日志会依次显示：
1. Cloudflare D1 连接与自动建表完成；
2. X Cookie 会话校验成功及账号用户名；
3. Telegram Bot 连接成功并自动清除旧 Webhook；
4. 开始 `getUpdates` 长轮询。

---

## 运行测试

```bash
pip install -e ".[dev]"
pytest -v
```
