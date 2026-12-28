<div align="center">

<img src="docs/assets/readme-hero.webp" width="100%" alt="Reelay — 把消息流与资源站影视，接力成 115 媒体库">

<br>

[![CI](https://img.shields.io/github/actions/workflow/status/JHeyzo/reelay/ci.yml?branch=main&label=CI&logo=githubactions&logoColor=white&color=1F9E8F)](https://github.com/JHeyzo/reelay/actions/workflows/ci.yml)
[![Docker](https://img.shields.io/badge/ghcr.io-jheyzo%2Freelay-2496ED?logo=docker&logoColor=white)](https://github.com/JHeyzo/reelay/pkgs/container/reelay)
![Python](https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white)
[![License](https://img.shields.io/badge/license-MIT-64748B)](LICENSE)

**简体中文** · 基于 [Derrors/reelay](https://github.com/Derrors/reelay)（已同步至 `v1.7.4`）持续定制维护

</div>

---

## 简介

**Reelay** 是面向 NAS / 家用服务器的自托管 **影视资源接力 → 115 媒体库** 整理工具：自动汇聚 Telegram 频道、自定义 YAML 资源站（RSS / HTML）以及主动搜片与手动粘贴的 115 分享 / 磁力 / 电驴链接，识别片名、季集与画质版本，经审片确认或按规则自动放行后完成转存 / 离线下载、外挂字幕随片搬运与规范重命名，输出直接适配 Jellyfin / Emby / Infuse 等播放器的整洁媒体库。

---

## 模块化设计：按需启用，不强绑任何单一组件

除 **115 网盘** 这一核心存储外，其余能力全部解耦为独立可选模块，**不配 AI、不接 MoviePilot、不接 Jellyfin/Emby 也能零依赖完整运行**：

| 模块 | 是否必需 | 说明 |
| :--- | :---: | :--- |
| **115 网盘 + 确定性规则解析与整理** | **核心** | 最小可用闭环：支持网页直接粘贴 115 分享 / 磁力 / 电驴链接入库，自动识别季集、规范命名、冲突处理、外挂字幕随片改名、同名剧目录安全复用。 |
| **TMDB 元数据** | 可选 | 填入 API Key 后启用中文规范片名、海报、评分、按季总集数缺集检测与二级分类落盘。 |
| **Telegram 频道监听 / 控制 Bot** | 可选 | 支持在网页端直接扫码或手机号验证码登录（含 2FA 与会话自动恢复），无需进容器跑命令行。 |
| **自定义资源站 YAML 引擎** | 可选 | 零代码接入任意 RSS / Atom / Torznab / 静态 HTML 资源站及聚合搜片，配置存在持久化目录，升级镜像不覆盖。 |
| **AI 辅助解析与自然语言筛选** | 可选 | **绝非默认依赖**：未配置 AI 时无缝走确定性规则 + TMDB；配置 OpenAI 兼容模型后按需启用复杂文本识别与语义筛选。 |
| **下游 STRM 同步联动** | 可选 | 不绑死特定插件：内置 MoviePilot `P115StrmHelper` 按入库目录精准同步（+ 冷却保护回退全量），也支持自定义接口路径。 |
| **媒体服务器联动（Jellyfin / Emby）** | 可选 | 接入后支持入库后自动触发扫库、以 115 实盘为准的精准落地核验，以及完结剧「已看完」自动归档。 |

---

## 界面预览

### 桌面端核心工作台

<p align="center">
  <img src="docs/screenshots/desktop-overview.png" width="100%" alt="Reelay 桌面端审片工作台">
  <br>
  <sub><b>审片工作台</b> · 队列快捷键审片（J/K/Enter）、规则判定建议、批量审片/重解析与最近入库胶片轨</sub>
</p>

<table>
  <tr>
    <td align="center" width="50%">
      <img src="docs/screenshots/desktop-search-paste.png" alt="统一搜片与粘贴链接工作台" width="100%"><br>
      <sub><b>搜片与入库工作台</b> · 跨站聚合搜片 / 磁力测活 / 每集去重择优（仅选缺集）/ 裸链直连预览</sub>
    </td>
    <td align="center" width="50%">
      <img src="docs/screenshots/desktop-settings.png" alt="设置页与 Telegram 网页登录" width="100%"><br>
      <sub><b>设置中心</b> · 四档运行模式即点即生效 / 网页扫码或手机号登录 Telegram / 全部模块按需开关</sub>
    </td>
  </tr>
</table>

### 移动端核心页面

<table>
  <tr>
    <td align="center" width="33%">
      <img src="docs/screenshots/mobile-review.png" alt="手机端单屏审片" width="100%"><br>
      <sub><b>单屏审片</b> · 剧情 / 原片名复制 / 左右滑卡 / 冲突一键直达选择</sub>
    </td>
    <td align="center" width="33%">
      <img src="docs/screenshots/mobile-library.png" alt="影库分季缺集与网盘校准" width="100%"><br>
      <sub><b>影库详情</b> · 按季缺集网格 / 整理路径 / 补集 / 网盘实时校准</sub>
    </td>
    <td align="center" width="33%">
      <img src="docs/screenshots/mobile-subscriptions.png" alt="追剧三分段管理" width="100%"><br>
      <sub><b>追剧管理</b> · 追更中 / 已完结 / 不再接收三分段与一键补齐</sub>
    </td>
  </tr>
</table>

---

## 核心特性与定制增强

- **桌面与移动端双端体验**：极简「审片 / 影库 / 设置」三入口；手机端单屏审片支持左右滑卡、原片名复制与冲突直达弹窗；详情抽屉与卡片底部统一收口为单行主按钮 + `···` 更多菜单，界面清爽不拥挤。
- **统一搜片与粘贴链接工作台（AI / 规则双模式）**：全高宽抽屉聚合跨站搜片（并发先到先出、磁力分批活种测活、按集去重「仅选缺集 / 每集选最优」、一键换源重搜）；粘贴 115 分享 / `ed2k://` / `magnet:?` 自动解析预览，已配 AI 按需深度提取、未配 AI 自动走规则 + TMDB，支持当场微调后直存或送审。
- **稳健的文件名解析与目录整理**：支持常见剧集与番剧修订版命名（含 `08 V2.4K.mp4`、`106 V3 - 4K HDR.mp4` 等）；自动复用 115 中唯一既有同名/同 TMDB ID 剧集目录防止跨年重复建夹；电影合集大包支持网页逐部预览与零重下原地拆分入库；外挂字幕（`.srt` / `.ass`）随视频同步搬运并规范改名（保留语言标签）。
- **影库缺集、网盘校准与追剧闭环**：按季展示已收与缺集网格，支持单部作品「校准网盘」即时与 115 实盘对齐并实时刷新；追剧页三分段切换，点「追剧」本身不盲扫老集，按需点「补齐」实时核对 TMDB 已播缺集并多源择优；支持批量重解析收件箱待处理任务。
- **可选下游联动与卡点自愈**：
  - 入库后防抖合并通知下游生成 STRM（默认按本次入库目录走 `X-API-KEY` 精准同步，避免频繁全盘扫描；未映射时受冷却保护自动回退全量）并顺手触发 Jellyfin（`Authorization: MediaBrowser Token` 兼容 12.x）/ Emby 扫库；
  - 落地核验以 **115 当前实盘文件** 为基准按 TMDB ID + 季集比对媒体服务器，仅在「网盘存在但媒体库缺失」或存在超时 `need_manual` 僵死任务时于顶栏紧凑提示；
  - 磁力僵死时若收到同作品同集且画质不低于原任务的 115 分享链接，自动安全放行顶替，核验入库后再清理旧僵死任务。
- **Telegram 网页端直接登录与安全脱敏**：同步上游 `v1.7.4` 网页端扫码 / 手机号 + 2FA 登录及会话重复自愈；所有密钥、Cookie 与局域网地址统一独立存储并打码保护。

---

## 快速部署（Docker Compose）

镜像自动构建并发布至 `ghcr.io/jheyzo/reelay:latest`（支持 `linux/amd64` / `linux/arm64`）：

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

```bash
# 1. 启动服务，浏览器打开 http://<宿主机IP>:28080 完成基础配置
docker compose up -d

# 2. 在管理台「设置」中按需扫码登录 115 网盘，以及可选配置 Telegram（支持网页端直接扫码/手机号登录）、YAML 资源站、TMDB、AI 或下游联动

# 3. 后续更新镜像（不覆盖 ./data 持久化数据）
docker compose pull && docker compose up -d
```

> 若仍偏好命令行交互登录 Telegram，也可继续使用 `docker compose run --rm --no-deps -it worker python -m reelay.login`。

---

## 通用资源站 YAML 模板（支持直接交给 AI 生成）

除 Telegram 频道外，可通过 YAML 模板零代码接入任意 **RSS / Atom / Torznab** 或 **静态 HTML** 资源站（含可选 `search:` 接入聚合搜片）：

- **HTML 站点示例**：[`sites/custom_site.yaml.example`](sites/custom_site.yaml.example)
- **RSS / Atom / Torznab 示例**：[`sites/rss_site.yaml.example`](sites/rss_site.yaml.example)

### 使用方式
1. 在管理台 **设置 → 全部资源渠道 → 网页资源站** 中直接点击「新建 / 粘贴 YAML」（或保存至持久化目录 `./data/sites/<站点id>.yaml`）；
2. 需要 Cookie 的站点建议通过容器环境变量传入，并在 YAML 中用 `cookie_env` 引用，避免敏感信息明文落盘；
3. 保存后即刻生效，镜像更新不会影响 `data/sites/` 下的个人模板。

### 不想手写？直接交给 AI 生成
示例模板里已写清全部字段与捕获组规范（管理台支持一键复制提示词）。把示例 YAML + 目标站点的列表页/详情页 HTML（或 RSS 片段）发给任意 AI，附上下面这段话即可：

> 请参考这份 Reelay 通用资源站 YAML 模板，结合我提供的网站 HTML（或 RSS 片段）生成可直接使用的纯 YAML 配置：
> 1. 若有 RSS / Atom 订阅，优先输出 `mode: rss` 版本；
> 2. HTML 模式中 `listing.link_pattern` 须含命名捕获组 `(?P<url>...)`、`(?P<title>...)`，尽量包含 `(?P<id>...)`；
> 3. 详情页默认自动匹配标准 `magnet:` 与 `ed2k://`，仅当页面只给 40 位 infohash 或格式特殊时填写 `detail.infohash_pattern` / `detail.magnet_pattern`。

---

## 致谢与声明

- 核心架构源自上游开源项目 [Derrors/reelay](https://github.com/Derrors/reelay)，遵循 [MIT License](LICENSE)。
- 请仅用于管理个人有权访问的合法媒体资源，使用前请阅读 [免责声明](DISCLAIMER.md)。
- `./data` 包含登录会话与加密密钥，请妥善保管并切勿上传至公开仓库。
