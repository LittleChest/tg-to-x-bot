# Telegram 频道消息转发至 X 机器人（Cloudflare Workers）

基于 **Cloudflare Workers + SQLite-backed Durable Objects**、**Telegram Bot API 10.5** 与 **X API v2** 实现的确认式单频道转发机器人。

## 功能特性

- **讨论组人工确认流**：频道发帖后自动在绑定讨论组回复该消息，展示 `⚠️ 注意事项`（如有）与固定单按钮「转发到 X」（仅频道/讨论组管理员可点）。
- **智能过滤**：自动静默跳过转发消息（`forward_origin`）、外部引用（`external_reply`）、投票（`poll`）、转发 Story 及无支持内容的纯附件消息。
- **支持内容**：完整转发文本 + 图片 + 视频 + GIF（`animation`），支持多图/视频相册（`media_group_id`）自动聚合；忽略文档/音频/贴纸/位置/名片等其他附件并在带文案时提示警告。
- **富文本转换与警告**：
  - `@提及` → `@ 用户名`（防止误提及 X 用户）
  - 超链接 → `文本（链接）`
  - 引用块（`blockquote` / `expandable_blockquote`）→ 直接转发并在与非引用块文本之间换行分隔
  - 剧透文本、媒体剧透遮罩、代码块、超 20MB 媒体、被忽略附件、自动拆串推均在按钮消息顶部列出 ⚠️ 警告
- **普通 X 账号自动串推**：严格按 X 加权字数（280 上限，URL 固定 23，中文/Emoji 权重 2）及单条媒体限额（最多 4 图或 1 视频/GIF）自动拆分，多条时附 `(1/N)` 编号，单条不附加额外文本。
- **转发后自动回写与清理**：删除讨论组按钮消息，并在原 Telegram 频道消息末尾无损插入：
  ```
  \n
  [**在 X 上查看**](https://x.com/<username>/status/<id>)
  ```
  若追加后超出 Telegram 1024/4096 字符上限，不截断原频道文案，改为在讨论组提示 X 链接。
- **编辑消息完整闭环**：
  - 转发前编辑原频道消息：自动更新最新内容与按钮警告。
  - 转发后编辑原频道消息（自动屏蔽机器人回写触发的自编辑）：在讨论组提供「同步更新到 X（删旧重发）」按钮，确认后先上传新媒体、删除旧推、重发最新内容并更新频道链接。
- **同频道回复关联**：回复本频道已转发旧消息时，自动在 X 上回复对应推文链末尾。
- **X OAuth 2.0 PKCE**：内置 `/oauth/x/start` 与 `/oauth/x/callback` 一次性授权流，Durable Object 单线程原子轮换刷新 `refresh_token`。

---

## 本地 Cloudflare Agent Setup（可选）

如果你也在本地终端使用 Antigravity CLI（`agy`），可按 Cloudflare 官方 `https://developers.cloudflare.com/agent-setup/prompt.md` 运行：

```bash
agy plugin install cloudflare@antigravity-plugins-partners
```

随后重启 `agy` 并运行 `/mcp` 完成 Cloudflare 浏览器授权。

---

## 部署与配置指南

### 1. Telegram 机器人权限准备
1. 在 `@BotFather` 创建机器人获取 `TELEGRAM_BOT_TOKEN`。
2. 将机器人添加为 **目标频道管理员**，必须勾选：
   - **编辑他人消息（Edit Messages of Others）**（用于末尾插入 `[**在 X 上查看**](...)`）
3. 将机器人添加为 **绑定讨论组管理员**，必须勾选：
   - **删除消息（Delete Messages）**（用于转发后删除按钮消息）
4. 获取频道 ID（`TELEGRAM_CHANNEL_ID`，如 `-100...`）和讨论组 ID（`TELEGRAM_DISCUSSION_GROUP_ID`，如 `-100...`）。

### 2. X Developer Console 配置（OAuth 2.0 PKCE）
1. 在 [console.x.com](https://console.x.com) 打开你的 App → **User authentication settings**：
   - App permissions：**Read and write**
   - Type of App：**Web App, Automated App or Bot**（Confidential client）
   - Callback URI：`https://<你的Worker域名>/oauth/x/callback`
2. 记录 `Client ID`（`X_CLIENT_ID`）和 `Client Secret`（`X_CLIENT_SECRET`）。

### 3. 部署到 Cloudflare Workers（任选其一）

#### 方式一：Cloudflare 控制台一键关联 GitHub 仓库（推荐，无需本地终端）
1. 打开 [Cloudflare Dashboard](https://dash.cloudflare.com) → **Workers & Pages** → **Create** → **Import a repository**，选择本仓库 `tg-to-x-bot`。
2. Build command 留空（或填 `npm run typecheck && npm test`），Deploy command 保持 `npx wrangler deploy`。
3. 首次部署完成后，进入该 Worker → **Settings** → **Variables and Secrets**，添加以下配置：
   - **Plaintext / Text 变量**：
     - `TELEGRAM_CHANNEL_ID`（如 `-1001234567890`）
     - `TELEGRAM_DISCUSSION_GROUP_ID`（如 `-1009876543210`）
     - `X_CLIENT_ID`（X Developer Console 的 OAuth 2.0 Client ID）
     - `X_REDIRECT_URI`（`https://<你的Worker域名>/oauth/x/callback`）
   - **Secret（加密密钥）**：
     - `TELEGRAM_BOT_TOKEN`
     - `TELEGRAM_WEBHOOK_SECRET`（自行生成一段随机字母数字字符串，如 32 位十六进制）
     - `X_CLIENT_SECRET`
     - `ADMIN_SETUP_SECRET`（自行生成一段管理员操作随机密钥）

#### 方式二：GitHub Actions 手动部署
1. 在 GitHub 仓库 → **Settings → Secrets and variables → Actions** 中添加 `CLOUDFLARE_API_TOKEN`（及多账号时的 `CLOUDFLARE_ACCOUNT_ID`）。
2. 在 **Actions → Deploy to Cloudflare Workers** 点击 **Run workflow** 即可触发部署；随后在 Cloudflare 控制台或本地 Wrangler 填入上述变量与 Secrets。

#### 方式三：本地 Wrangler CLI 部署
1. 在 `wrangler.jsonc` 的 `vars` 中填入 `TELEGRAM_CHANNEL_ID`、`TELEGRAM_DISCUSSION_GROUP_ID`、`X_CLIENT_ID`、`X_REDIRECT_URI`。
2. 设置 Secrets：
   ```bash
   npx wrangler secret put TELEGRAM_BOT_TOKEN
   npx wrangler secret put TELEGRAM_WEBHOOK_SECRET
   npx wrangler secret put X_CLIENT_SECRET
   npx wrangler secret put ADMIN_SETUP_SECRET
   ```
3. 部署 Worker：
   ```bash
   npm run deploy
   ```

### 4. 注册 Telegram Webhook & 完成 X 一次性授权
1. 注册 Telegram Webhook：
   ```bash
   curl -X POST "https://<你的Worker域名>/admin/setup-webhook" \
     -H "Authorization: Bearer <你的ADMIN_SETUP_SECRET>"
   ```
2. 在浏览器打开：
   ```
   https://<你的Worker域名>/oauth/x/start?secret=<你的ADMIN_SETUP_SECRET>
   ```
   完成 X 账号登录授权后，访问 `GET https://<你的Worker域名>/health` 确认返回 `"xConnected": true` 即可开始使用！
