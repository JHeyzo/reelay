<div align="center">

<img src="docs/assets/readme-hero.webp" width="100%" alt="Reelay — 把 Telegram 与资源站影视，接力成 115 媒体库">

<br>

[![CI](https://img.shields.io/github/actions/workflow/status/JHeyzo/reelay/ci.yml?branch=main&label=CI&logo=githubactions&logoColor=white&color=1F9E8F)](https://github.com/JHeyzo/reelay/actions/workflows/ci.yml)
[![Docker](https://img.shields.io/badge/ghcr.io-jheyzo%2Freelay-2496ED?logo=docker&logoColor=white)](https://github.com/JHeyzo/reelay/pkgs/container/reelay)
![Python](https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white)
[![License](https://img.shields.io/badge/license-MIT-64748B)](LICENSE)

**简体中文** · 基于 [Derrors/reelay](https://github.com/Derrors/reelay) 深度定制维护

</div>

---

## 这是什么

**Reelay** 是一套面向 NAS / 家用服务器的自托管 **影视资源接力 → 115 媒体库** 整理工具：

- **默认以 Telegram 频道监听为核心渠道**，同时支持按需扩展第三方网页资源站（RSS / HTML 通用 YAML 模板、以及可选的内置站点）；
- 自动识别片名、年份、季集与画质版本，接入 TMDB 元数据与 AI 辅助研判；
- 经你在手机/桌面端「审片」或按规则放行后，自动完成 **115 转存 / 离线云下载 → 核验 → 规范重命名整理**，直出适配 Jellyfin / Emby / Infuse 的媒体库目录。

---

## 本分支主要更新一览

相较于上游版本，本仓库重点围绕**手机端顺手操作、资源搜补闭环、追剧/系列追更与通用扩展性**做了全面重构与增强：

### 1. 手机端单屏审片与极简导航
- **三段式精简底部 Dock**：`审片` / `影库` / `设置` 三主入口，贴合移动端单手操作；
- **单屏卡片审片**：审片卡片精准锚定视口高度，直接展示完整剧情概览、海报、画质标签、原片名一键复制与「取消任务 / 换源重搜 / 确认入库」操作栏，支持左右滑动切换与手势返回；
- **智能兜底元数据**：TMDB 暂缺数据时，自动回退展示来源站点抓到的剧情、海报与演员信息，不再空白。

### 2. 聚合搜片、换源重搜与补集闭环
- **多源聚合搜片直入 115**：支持按中文名或原片名聚合搜索，选片选集后直接推送 115 入库，无需再走一遍审片；
- **换源重搜 & 加集数/补集**：磁力死链/下载极慢或剧集缺集时，可在审片页与影库详情页一键换源重搜或按已有集数精准补集，并保留原片名快捷切换；
- **入库错误一键清理**：支持在影库详情页直接删除错误入库的 115 记录或重新触发核验。

### 3. 影库增强、电影系列追更与 Jellyfin 自动完结清理
- **影片类型与总集数**：影库详情页展示中文类型标签（剧情 / 悬疑 / 喜剧等），电视剧/动漫自动显示 `已收录 X / Y 集`、`已收齐` 与分季进度；
- **电影同系列合集与续集追更**：依托 TMDB 合集自动展示同 IP 前传/正传/续集/待上映影片，已入库一目了然，未入库可一键搜片，未上映/待出源可点「追更新」自动放行入库；
- **Jellyfin 12.4+ / Emby 观看记录联动**：兼容新版 Jellyfin `Authorization: MediaBrowser Token="..."` 认证头；订阅剧集完结且全集播完后自动取消追剧并归入「待清理」分组。

### 4. 设置页重构与隐私安全
- **4 档运行模式总控**（保守审片 / 智能自动 / 只收 4K / 仅追剧）点选即刻生效；
- **4 大清晰分组**（全部资源渠道 / 网盘与整理 / 外部服务 / 外观与运维），115 登录与目录合并一屏，低频技术参数自动折叠；
- **敏感凭证脱敏保护**：密钥与 Cookie 展示为锁定掩码胶囊（支持一键更换/清除），局域网地址与敏感字段自动打码。

### 5. 通用资源站 YAML 模板引擎（不绑定小众站点、升级不覆盖）
- 支持将任意 **RSS / Atom / Torznab** 或 **静态 HTML** 影视站写成独立的 `.yaml` 文件，放入持久化数据目录 `data/sites/` 即可自动加载；
- **完全解耦仓库代码**：以后 `docker compose pull` 拉取新镜像或同步仓库更新时，你本地 `data/sites/` 里的自定义模板以及现有已配置的站点（如 BT影视、YYSUB）**完全不受影响**。

---

## 快速部署（Docker Compose）

本分支镜像自动构建推送至 GitHub Container Registry：`ghcr.io/jheyzo/reelay:latest`（支持 `amd64` / `arm64`）。

```yaml
services:
  web:
    image: ghcr.io/jheyzo/reelay:latest
    container_name: reelay-web
    restart: unless-stopped
    ports:
      - "28080:8080"
    volumes:
      - ./data:/app/data
    command: ["python", "-m", "reelay.web"]

  worker:
    image: ghcr.io/jheyzo/reelay:latest
    container_name: reelay-worker
    restart: unless-stopped
    volumes:
      - ./data:/app/data
    command: ["python", "-m", "reelay.worker"]
```

启动与更新：

```bash
# 首次启动管理台，打开 http://<你的NAS地址>:28080 完成向导配置
docker compose up -d web

# 如需启用 Telegram 频道监听，执行一次交互登录
docker compose run --rm --no-deps -it worker python -m reelay.login

# 启动完整服务
docker compose up -d

# 后续一键拉取最新镜像更新（不会覆盖 ./data 中的配置、密钥与自定义站点模板）
docker compose pull && docker compose up -d
```

---

## 通用资源站模板接入指南（支持交给 AI 自动配）

Telegram 频道是默认主渠道；如果你还想额外挂载其他影视站、字幕组或 Jackett / Prowlarr 的 RSS 源，**不需要改任何 Python 代码**，只需放一份 YAML 到 `./data/sites/`（容器内为 `/app/data/sites/`）即可：

- **HTML 静态站点完整示例**：[`sites/custom_site.yaml.example`](sites/custom_site.yaml.example)
- **RSS / Atom / Torznab 最简示例**：[`sites/rss_site.yaml.example`](sites/rss_site.yaml.example)

### 接入只需 3 步

1. 把示例文件复制一份到你的持久化目录，去掉 `.example` 后缀（例如 `./data/sites/my_site.yaml`）；
2. 按目标站点修改 `id`、`base_url` 与提取规则（需要登录 Cookie 时，建议放进容器环境变量，在 YAML 中通过 `cookie_env` 引用，避免密钥明文进配置文件）；
3. 打开管理台 **设置 → 全部资源渠道 → BT影视 / 网页资源源**，即可看到带有 **`YAML 模板`** 标记的新站点，随时启用/停用、修改镜像域名或点击「立即抓取一次」。

### 不想手动写 YAML？直接交给 AI 配置！

两份示例 YAML 里已经把每个字段的含义、正则捕获组规范和注意事项写清楚了。你只需要：

1. 打开 [`sites/custom_site.yaml.example`](sites/custom_site.yaml.example)（如果是 RSS 站就用 [`sites/rss_site.yaml.example`](sites/rss_site.yaml.example)），复制全文；
2. 附上你想接入的网站列表页 HTML 源码（或 RSS 地址/前 20 行 XML）和一条详情页 HTML 源码；
3. 把下面这段提示词连同模板发给任意 AI（ChatGPT / Claude / Gemini / DeepSeek 等）：

> 请严格参考这份 Reelay 通用资源站 YAML 模板，结合我提供的网站列表页与详情页 HTML（或 RSS 片段），帮我生成一份可直接放入 `/app/data/sites/` 的 `.yaml` 配置文件：
> 1. 保留所有必填字段，输出合法的纯 YAML；
> 2. 如果该站有 RSS / Atom 订阅，优先给我 `mode: rss` 版本；
> 3. HTML 模式下 `listing.link_pattern` 必须包含命名捕获组 `(?P<url>...)`、`(?P<title>...)` 和尽量包含 `(?P<id>...)`；
> 4. 详情页默认会自动抓取标准 `magnet:` 和 `ed2k://` 链接，只有页面仅展示 40 位 infohash 或格式特殊时才需要填写 `detail.infohash_pattern` / `detail.magnet_pattern`。

把 AI 生成的 YAML 保存为 `./data/sites/<站点名>.yaml`，刷新管理台即可生效。

---

## 致谢与免责声明

- 核心架构与大量基础能力源自上游开源项目 [Derrors/reelay](https://github.com/Derrors/reelay)，遵循 [MIT License](LICENSE)；
- 请仅用于整理你有权访问与保存的个人合法媒体资源，使用前请阅读 [免责声明](DISCLAIMER.md)；
- `./data` 目录包含 115 凭证、Telegram 会话与加密密钥，请妥善备份、切勿公开发布。
