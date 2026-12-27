<div align="center">

<img src="docs/assets/readme-hero.webp" width="100%" alt="Reelay — 把消息流与资源站影视，接力成 115 媒体库">

<br>

[![CI](https://img.shields.io/github/actions/workflow/status/JHeyzo/reelay/ci.yml?branch=main&label=CI&logo=githubactions&logoColor=white&color=1F9E8F)](https://github.com/JHeyzo/reelay/actions/workflows/ci.yml)
[![Docker](https://img.shields.io/badge/ghcr.io-jheyzo%2Freelay-2496ED?logo=docker&logoColor=white)](https://github.com/JHeyzo/reelay/pkgs/container/reelay)
![Python](https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white)
[![License](https://img.shields.io/badge/license-MIT-64748B)](LICENSE)

**简体中文** · 基于 [Derrors/reelay](https://github.com/Derrors/reelay) 定制维护

</div>

---

## 简介

**Reelay** 是面向 NAS / 家用服务器的自托管 **影视资源接力 → 115 媒体库** 整理工具：默认以 **Telegram 频道监听**为主渠道，同时支持通过 **YAML 通用模板**按需扩展任意 RSS / 静态网页资源站；自动识别片名、季集与版本，经确认或按规则放行后完成 115 转存 / 离线云下载、核验与规范重命名，输出适配 Jellyfin / Emby / Infuse 的媒体库结构。

---

## 界面预览

### 桌面端审片工作台

<p align="center">
  <img src="docs/screenshots/desktop-overview.png" width="100%" alt="Reelay 桌面端审片工作台">
</p>

### 移动端核心页面

<table>
  <tr>
    <td align="center" width="33%">
      <img src="docs/screenshots/mobile-review.png" alt="手机端单屏审片" width="100%"><br>
      <sub><b>单屏审片</b> · 剧情 / 原片名复制 / 一键收进 115</sub>
    </td>
    <td align="center" width="33%">
      <img src="docs/screenshots/mobile-library.png" alt="影库分季缺集与追剧" width="100%"><br>
      <sub><b>影库详情</b> · 按季缺集网格 / 补集 / 已追更回显</sub>
    </td>
    <td align="center" width="33%">
      <img src="docs/screenshots/mobile-subscriptions.png" alt="追剧三分段管理" width="100%"><br>
      <sub><b>追剧管理</b> · 追更中 / 已完结 / 不再接收一键切换</sub>
    </td>
  </tr>
</table>

---

## 本分支主要更新

- **手机端单屏审片与极简导航**：精简为「审片 / 影库 / 设置」三入口；审片卡片单屏展示完整剧情、海报、画质标签、原片名复制与操作栏，支持左右滑卡与手势返回，TMDB 缺数据时自动回退来源元数据。
- **统一搜片与粘贴链接工作台（AI / 规则双模式）**：采用全高宽抽屉工作台，输入片名即跨站并发聚合搜片（先到先出、连接池复用 + gzip 加速、支持磁力分批测活、一键换源重搜与剧集精准补集）；粘贴 **115 分享 / 电驴 `ed2k://` / 磁力 `magnet:?`** 裸链时自动识别并即时预览（115 只读拉目录与视频清单、电驴/磁力解出文件名与大小），**已配置 AI 时默认启用 AI 深度提取，未配置 AI 时无缝走确定性规则 + TMDB**，当场可微调片名/季集并一键直存 115 或送去审片。
- **电影合集大包预览识别与零重下拆分入库**：遇到多部电影合集（如系列全集）下载到暂存目录后，支持在网页端一键扫描全部视频文件、逐部预览匹配到的 TMDB 中文规范名/年份/海报与目标分类目录（花絮自动排除、支持单条微调重查），确认后零重下原地拆分整理入库，全部移完自动清理暂存目录；同时保留同名双封装（`.mp4` + `.mkv`）自动优先 `.mkv` 与单文件网页点选。
- **影库分季缺集、追剧三分段与一键补齐**：影库展示中文影片类型、按季集数进度、具体缺集与已追更状态回显；追剧页支持 `追更中 / 已完结 / 不再接收` 三分段切换与搜索，点「追剧」本身克制不扫老集，追剧卡片提供 **「一键补齐」**（实时核对 TMDB 已播缺集，支持勾选集号后多源择优、缺多集优先整季包、Tracker 活种探活错峰提交）及单剧可选「每日漏集自动补」开关；删 115 文件同步清理空壳剧目录；对接 Jellyfin 12.x（纯 `Authorization: MediaBrowser Token` 请求头）/ Emby 观看记录，完结全集播完自动归档。
- **入库后下游联动、Jellyfin 精准落地核验与卡点自愈**：
  - 115 整理入库完成后自动防抖合并触发 **MoviePilot**（默认走 `P115StrmHelper/api_strm_sync_create_by_path` **按本次入库目录精准生成 STRM 并拉取配套字幕**，避免全盘扫描与高频调用 115；未映射或失败时按 **15 分钟冷却保护**自动回退 `full_sync`，Token 存入独立密钥文件并日志脱敏），随后自动触发 **Jellyfin `/Library/Refresh`** 扫库，失败不阻塞主流程；
  - 后台按 **TMDB ID + 季集号**精准核验近期入库是否已在 Jellyfin 出现（不靠片名模糊匹配），超时未见或存在 `need_manual` 磁力僵死任务时在 Web 顶栏醒目告警，支持一键触发刷新与重新核验；
  - **磁力僵死自动放行分享链接顶替护栏**：当 115 分享链接命中同作品同集（或同电影）且画质不低于僵死磁力任务时自动放行，等分享完整核验入库后再清理僵死离线任务与旧暂存目录；
  - **外挂字幕随视频搬运改名**：分享转存与磁力云下载一并收集配套 `.srt` / `.ass` 等外挂字幕，整理时随正片移入目标目录并重命名为同名字幕（保留语言标签）。
- **设置页重构与敏感信息脱敏**：4 档运行模式即点即生效，清晰 4 分组并折叠低频参数；密钥、Cookie 与地址统一打码保护。
- **通用资源站 YAML 模板引擎**：支持在管理台在线导入或放入 `data/sites/*.yaml` 接入自定义 RSS / HTML 站点（含可选 `search:` 接入聚合搜片），与镜像代码完全解耦，升级镜像不覆盖。

---

## 快速部署（Docker Compose）

镜像自动构建并发布至 `ghcr.io/jheyzo/reelay:latest`（支持 `amd64` / `arm64`）：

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
# 1. 启动管理台，浏览器打开 http://<宿主机IP>:28080 完成基础配置
docker compose up -d web

# 2. 如启用 Telegram 频道监听，执行一次交互登录
docker compose run --rm --no-deps -it worker python -m reelay.login

# 3. 启动完整服务（后续更新直接 pull && up -d，不覆盖 ./data）
docker compose up -d
```

---

## 通用资源站 YAML 模板（支持直接交给 AI 配置）

除默认的 Telegram 频道外，可通过 YAML 模板零代码接入任意 **RSS / Atom / Torznab** 或 **静态 HTML** 资源站：

- **HTML 站点示例**：[`sites/custom_site.yaml.example`](sites/custom_site.yaml.example)
- **RSS / Atom / Torznab 示例**：[`sites/rss_site.yaml.example`](sites/rss_site.yaml.example)

### 使用方式
1. 在管理台 **设置 → 全部资源渠道 → 网页资源站** 中直接点击「新建 / 粘贴 YAML」（或手动保存至持久化目录 `./data/sites/<站点id>.yaml`）；
2. 需要 Cookie 的站点建议通过容器环境变量传入，并在 YAML 中用 `cookie_env` 引用，避免敏感信息明文落盘；
3. 保存后即刻生效，镜像更新不会影响 `data/sites/` 下的个人模板。

### 不想手写？直接交给 AI 生成
示例模板里已写清全部字段与捕获组规范（管理台也支持一键复制提示词）。把示例 YAML + 目标站点的列表页/详情页 HTML（或 RSS 片段）发给任意 AI，附上下面这段话即可：

> 请参考这份 Reelay 通用资源站 YAML 模板，结合我提供的网站 HTML（或 RSS 片段）生成可直接使用的纯 YAML 配置：
> 1. 若有 RSS / Atom 订阅，优先输出 `mode: rss` 版本；
> 2. HTML 模式中 `listing.link_pattern` 须含命名捕获组 `(?P<url>...)`、`(?P<title>...)`，尽量包含 `(?P<id>...)`；
> 3. 详情页默认自动匹配标准 `magnet:` 与 `ed2k://`，仅当页面只给 40 位 infohash 或格式特殊时填写 `detail.infohash_pattern` / `detail.magnet_pattern`。

---

## 致谢与声明

- 核心架构源自上游开源项目 [Derrors/reelay](https://github.com/Derrors/reelay)，遵循 [MIT License](LICENSE)。
- 请仅用于管理个人有权访问的合法媒体资源，使用前请阅读 [免责声明](DISCLAIMER.md)。
- `./data` 包含登录会话与加密密钥，请妥善保管并切勿上传至公开仓库。
