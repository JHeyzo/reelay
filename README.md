<div align="center">

<img src="docs/assets/readme-hero.webp" width="100%" alt="NestFlix — 把消息流与资源站影视，接力成 115 媒体库">

<br>

[![CI](https://img.shields.io/github/actions/workflow/status/JHeyzo/nestflix/ci.yml?branch=main&label=CI&logo=githubactions&logoColor=white&color=1F9E8F)](https://github.com/JHeyzo/nestflix/actions/workflows/ci.yml)
[![Docker](https://img.shields.io/badge/ghcr.io-jheyzo%2Fnestflix-2496ED?logo=docker&logoColor=white)](https://github.com/JHeyzo/nestflix/pkgs/container/nestflix)
![Python](https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white)
[![License](https://img.shields.io/badge/license-MIT-64748B)](LICENSE)

**简体中文** · NestFlix（原 Reelay fork）· 基于 [Derrors/reelay](https://github.com/Derrors/reelay)（已同步至 `v1.7.4`）持续定制维护

</div>

---

## 简介

**NestFlix** 是一款面向 NAS / 家用服务器的自托管 **影视资源接力 → 115 媒体库** 整理工具。

它可以将 **Telegram 频道**、**自定义 YAML 资源站（HTML / RSS / Atom / Torznab）与外部扩展插件**、以及 **主动聚合搜片 / 手动粘贴的 115 分享、磁力、电驴链接** 统一汇聚到一条流水线：自动识别片名、季集与画质规格，经审片确认或按规则放行后完成 115 转存 / 离线下载、外挂字幕随片搬运与规范重命名，输出直接适配 Jellyfin / Emby / Infuse 等播放器的整洁媒体库。

---

## 模块化设计：按需启用，不强绑任何单一组件

除 **115 网盘** 这一核心存储外，其余能力全部解耦为独立可选模块。**主仓零硬编码具体资源站，不配 AI、不接 MoviePilot、不接 Jellyfin/Emby 也能完整运行**：

| 模块 | 是否必需 | 说明 |
| :--- | :---: | :--- |
| **115 网盘 + 确定性规则解析与整理** | **核心** | 最小可用闭环：网页端直接粘贴 115 分享 / 磁力 / 电驴链接入库，自动识别季集、规范命名、冲突处理、外挂字幕随片改名、同名剧目录复用与动漫剧集/电影自动分目录落盘。 |
| **TMDB 元数据** | 可选 | 填入 API Key 后启用中文规范片名、海报、评分、按季总集数缺集检测与二级分类落盘。 |
| **Telegram 频道监听 / 控制 Bot** | 可选 | 支持在网页端直接扫码或手机号验证码登录（含 2FA 与会话自动恢复），无需进容器跑命令行。 |
| **自定义资源站与外部扩展插件** | 可选 | 主仓零硬编码站点；仅需 **拉取仓库** 或 **上传文件** 两种方式接入个人 YAML 规则（HTML / RSS）或 Python 扩展插件，配置存于持久化目录 `./data/`，升级镜像不覆盖。 |
| **AI 辅助解析与自然语言筛选** | 可选 | **非默认依赖**：未配置 AI 时无缝走确定性规则 + TMDB；配置 OpenAI 兼容模型后按需开启复杂文本深度提取与语义筛选。 |
| **下游 STRM 同步联动** | 可选 | 不绑死特定插件：内置 MoviePilot `P115StrmHelper` 按本次入库目录 `X-API-KEY` 精准同步（未映射时受冷却保护回退全量），也支持自定义接口路径。 |
| **媒体服务器联动（Jellyfin / Emby）** | 可选 | 接入后支持入库自动触发扫库、扫描中途避让的 115 实盘精准落地核验，以及完结剧「已看完」自动归档。 |

---

## 界面预览

### 桌面端核心工作台

<p align="center">
  <img src="docs/screenshots/desktop-overview.png" width="100%" alt="NestFlix 桌面端审片工作台">
  <br>
  <sub><b>审片工作台</b> · 队列快捷键审片（J/K/Enter）、规则判定建议、批量审片/重解析与最近入库胶片轨</sub>
</p>

<p align="center">
  <img src="docs/screenshots/desktop-web-sources.png" width="100%" alt="自定义网页资源站与外部扩展插件">
  <br>
  <sub><b>网页资源站与扩展插件</b> · 极简「拉取仓库 / 同步 / 上传文件」入口、单站巡检 / 搜片 / 代理独立开关、Dry-Run 单站测通与持久化外部插件管理</sub>
</p>

<table>
  <tr>
    <td align="center" width="50%">
      <img src="docs/screenshots/desktop-search-paste.png" alt="统一搜片与粘贴链接工作台" width="100%"><br>
      <sub><b>搜片与入库工作台</b> · 跨站聚合搜片 / 磁力测活 / 每集去重择优（避开纯 DV）/ 裸链双模式直存</sub>
    </td>
    <td align="center" width="50%">
      <img src="docs/screenshots/desktop-settings.png" alt="模块化设置中心与 Telegram 网页登录" width="100%"><br>
      <sub><b>模块化设置中心</b> · 四档运行模式即点即生效 / Telegram 网页扫码或手机号登录 / 全部模块按需开关</sub>
    </td>
  </tr>
</table>

### 移动端核心页面

<table>
  <tr>
    <td align="center" width="33%">
      <img src="docs/screenshots/mobile-review.png" alt="手机端单屏审片" width="100%"><br>
      <sub><b>单屏审片</b> · 左右滑卡 / 轻便转存进度入口 / 原片名复制 / 冲突一键直达</sub>
    </td>
    <td align="center" width="33%">
      <img src="docs/screenshots/mobile-library.png" alt="影库分季缺集与网盘校准" width="100%"><br>
      <sub><b>影库详情</b> · 按季缺集网格 / 整理路径 / 一键补集 / 单作品 115 实盘校准</sub>
    </td>
    <td align="center" width="33%">
      <img src="docs/screenshots/mobile-subscriptions.png" alt="追剧三分段管理" width="100%"><br>
      <sub><b>追剧管理</b> · 追更中 / 已完结 / 不再接收三分段与按需补齐</sub>
    </td>
  </tr>
</table>

---

## 核心特性与定制增强

### 1. 桌面与移动端双端体验
- **极简三入口**：统一收口为「审片 / 影库 / 设置」，底部操作区保持单行主按钮 + `···` 更多菜单，减少视觉干扰。
- **审片提效**：手机端单屏审片支持左右滑卡、原片名复制与轻便转存进度抽屉；冲突卡片一键直达版本选择，批量洗版支持「将本次选择应用到其余冲突」；支持批量审片与收件箱批量重解析。

### 2. 精简开放的自定义资源站与扩展体系
- **主仓零硬编码站点**：所有站点规则由用户按需导入，升级容器镜像绝不覆盖个人配置。
- **仅保留 2 种添加方式**：管理台「设置 → 网页资源站」只保留 **拉取仓库**（支持公开/私有 Git 仓库与一键「同步」）和 **上传文件**（`.yaml` / `.yml` / `.py` / `.zip`），彻底告别冗杂入口。
- **单站精细控制与 Dry-Run 测通**：每个站点独立控制 **定时抓取**、**聚合搜片**、**代理模式（跟随全局 / 强制代理 / 强制直连）**；点击「测试」可原地验证列表、详情、磁力提取与搜索连通性，不写水位线、不污染审片队列；内置对 OpenSSL 3.0 兼容与短生命周期代理连接的网络加固。

### 3. 统一搜片与裸链入库工作台
- **跨站并发聚合搜片**：多站并发返回结果，支持磁力分批测活、按集去重「每集选最优 / 仅选缺集」（自动避开无 HDR10 兼容层的纯杜比视界版本，降低黑屏/发绿风险）与一键换源重搜。
- **裸链双模式预览**：粘贴 115 分享 / `ed2k://` / `magnet:?` 链接即自动解析预览（已配 AI 按需深度提取，未配 AI 无缝走规则 + TMDB），支持当场微调后直存或送审。
- **电影合集大包两段式拆分**：115 电影合集分享支持先看大包目录再勾选拆分，网页端逐部预览并在 115 内零重下原地拆分入库。

### 4. 稳健的文件名解析与目录整理
- **精细识别与落盘**：兼容常见剧集及番剧修订版命名（`08 V2.4K.mp4`、`106 V3 - 4K HDR.mp4` 等）与三位百集编号（`E001–100`）；**动漫按有无季集自动拆分「动漫剧集 / 动漫电影」保存目录**，避免媒体库混扫误判。
- **防重复、防空夹、带字幕**：自动复用 115 中唯一既有同名 / 同 TMDB ID 剧集目录；整理阶段跳过任务不遗留正式库空文件夹；外挂字幕（`.srt` / `.ass`）随视频同步搬运并保留语言标签规范改名。

### 5. 影库缺集、115 实盘校准与可选下游闭环
- **实盘对齐与追剧补齐**：按季展示已收与缺集网格，单部作品支持「校准网盘」即时核对 115 实盘文件并自动刷新界面；追剧三分段管理，按需点「补齐」实时比对 TMDB 已播缺集。
- **可选下游联动与自愈**：
  - 入库后防抖合并通知下游生成 STRM（默认按本次入库目录走 `X-API-KEY` 精准同步，未映射时受冷却保护回退全量）并联动触发 Jellyfin（兼容 12.x `MediaBrowser Token`）/ Emby 扫库；
  - 落地核验以 **115 当前实盘文件** 为基准比对媒体服务器，**自动避让 Jellyfin / Emby 正在扫库中途**以防误报缺集，告警时间按本地时区展示并随状态实时刷新；
  - 磁力离线僵死时，若收到同作品同集且画质不低于原任务的 115 分享链接，自动安全顶替并在核验入库后清理旧僵死任务。

---

## 快速部署（Docker Compose）

镜像自动构建并发布至 `ghcr.io/jheyzo/reelay:latest`（支持 `linux/amd64` / `linux/arm64`，已内置 `tzdata`）：

```yaml
services:
  web:
    image: ghcr.io/jheyzo/reelay:latest
    container_name: reelay-web
    restart: unless-stopped
    environment:
      - TZ=Asia/Shanghai
    ports:
      - "28080:8080"
    volumes:
      - ./data:/app/data
    command: ["python", "-m", "reelay.web"]

  worker:
    image: ghcr.io/jheyzo/reelay:latest
    container_name: reelay-worker
    restart: unless-stopped
    environment:
      - TZ=Asia/Shanghai
    volumes:
      - ./data:/app/data
    command: ["python", "-m", "reelay.worker"]
```

```bash
# 1. 启动服务，浏览器打开 http://<宿主机IP>:28080 完成初始化配置
docker compose up -d

# 2. 在管理台「设置」中扫码登录 115 网盘，并按需启用 Telegram、自定义资源站、TMDB、AI 或下游联动

# 3. 后续升级镜像（./data 持久化配置、站点模板与外部插件均不受影响）
docker compose pull && docker compose up -d
```

> 若偏好命令行交互登录 Telegram，也可继续使用 `docker compose run --rm --no-deps -it worker python -m reelay.login`。

---

## 自定义资源站接入指南

仓库提供唯一一份统一参考示例：[`sites/site.yaml.example`](sites/site.yaml.example)（完整涵盖 **HTML 静态站点**、**RSS / Atom / Torznab**、站内 `search:` 搜索及二层作品页规则）。

在管理台 **设置 → 全部资源渠道 → 网页资源站** 中仅需以下 **2 种方式** 之一即可接入：

### 方式一：拉取仓库（推荐，适合多站点集中维护）
1. 将自己的资源站配置放进公开或私有 Git 仓库（支持 GitHub / Gitee / GitLab），按如下结构组织：
   ```text
   my-reelay-sources/
   ├── sites/                 # 自定义 YAML 资源站（自动导入至 ./data/sites/）
   │   ├── my_rss.yaml
   │   └── my_html_site.yaml
   └── plugins/               # [可选] 外部 Python 扩展插件（自动导入至 ./data/plugins/）
       └── my_channel/
           └── __init__.py
   ```
2. 在管理台点击 **「拉取仓库」**，填入仓库链接（私有仓库一并填写只读 PAT 令牌，将加密保存）；
3. 后续仓库有更新时，直接点击顶栏 **「同步」** 即可一键拉取最新版本。

### 方式二：上传文件（适合单站快速试用）
- 在管理台点击 **「上传文件」**，直接上传本地 `.yaml` / `.yml`（站点规则）、`.py`（单文件插件）或包含 `sites/`、`plugins/` 的 `.zip` 压缩包，后端自动校验并热加载生效。

> **安全提示**：需要登录 Cookie 的站点建议通过 Docker 环境变量传入，并在 YAML 中使用 `cookie_env` 引用，避免敏感凭证写入仓库或配置文件。

---

## 致谢与声明

- 核心架构源自上游开源项目 [Derrors/reelay](https://github.com/Derrors/reelay)，遵循 [MIT License](LICENSE)。
- 请仅用于管理个人有权访问的合法媒体资源，使用前请阅读 [免责声明](DISCLAIMER.md)。
- `./data` 包含登录会话、站点模板与加密密钥，请妥善保管并切勿上传至公开仓库。
