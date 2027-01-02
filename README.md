<div align="center">

<img src="docs/assets/readme-hero.webp" width="100%" alt="NestFlix — 把消息流与资源站影视，接力成 115 媒体库">

<br>

[![CI](https://img.shields.io/github/actions/workflow/status/JHeyzo/NestFlix/ci.yml?branch=main&label=CI&logo=githubactions&logoColor=white&color=1F9E8F)](https://github.com/JHeyzo/NestFlix/actions/workflows/ci.yml)
[![Docker](https://img.shields.io/badge/ghcr.io-jheyzo%2Freelay-2496ED?logo=docker&logoColor=white)](https://github.com/JHeyzo/NestFlix/pkgs/container/reelay)
![Python](https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white)
[![License](https://img.shields.io/badge/license-MIT-64748B)](LICENSE)

**简体中文** · [English](README.en.md)

NestFlix（原 Reelay fork）· 基于 [Derrors/reelay](https://github.com/Derrors/reelay) 持续定制维护

</div>

---

## 简介

**NestFlix** 是面向 NAS / 家用服务器的自托管影视入库工具：把 Telegram 频道、网页资源站和手动粘贴的链接汇到一条流水线，识别、审片、转存、整理后落进 115 媒体库，直接适配 Jellyfin / Emby / Infuse。

除 115 外其余模块全部可选：不配 AI、不接 MoviePilot、不接媒体服务器也能完整运行。主仓不硬编码任何具体资源站，个人站点规则与插件存放在持久化目录，升级镜像不覆盖。

## 大更新

### 资源入口
- **磁力 / 电驴 / 115 分享**：粘贴即预览入库，磁力走 115 离线下载，支持聚合搜片与测活。
- **网页资源站**：自定义 YAML 规则接入 HTML / RSS / Atom / Torznab 站点，也可加载外部 Python 插件；仓库拉取或文件上传两种方式管理。
- **Telegram 监听**：网页端扫码或手机号登录频道监听与控制 Bot，会话自动恢复。

### AI 识别
- 规则快路 + AI 主解析脏标题，TMDB 校验兜底；文件名英文原名、别名串、字幕组命名、动漫季集都能认。
- 本地别名学习：识别成功与人工纠错都会记住，同源同作新集直接命中。
- AI 可选且可配备用源，主源限额时自动切换；不配 AI 时走确定性规则 + TMDB。

### 审片与入库
- **审片台**：桌面与移动双端，推荐度、字幕状态、海报与元数据一屏看清，批量审片、纠错、重识别。
- **合集拆分**：大包先预览逐部识别，勾选后在 115 内拆分入库；子任务失败只重试自身，不重拆整包。
- **补集**：按季缺集网格一键补齐，多集包里只挑缺的那几集；季号标错自动校正。
- **冲突处理**：同片多版本可覆盖、删除或**保留两份**（上下部、不同版本自动区分命名）；不再接收的作品可屏蔽。

### 字幕系统
- 入库前审片卡就标字幕状态：有中字 / 只有外语 / 无字幕 / 中文音轨 / 未知，不猜。
- 缺中字时审片阶段预查外挂字幕可补性，原始发布名与发行文件名后台留档，入库改名不丢匹配线索。
- 入库后自动补字幕：置信分层校验季集、版本与时长，对得上自动挂载，对不准进人工确认，错轴直接拒绝，不乱挂。
- 字幕源全可选，未配 key 只跳过该源，不报错、不阻塞入库；仓库留通用字幕源接口，可自行接入。

### 稳健与联动
- 115 风控识别与冷却同步，大包拆分限速防触发；转存幂等，超时回读实盘确认，不重复提交。
- 入库后可选联动 MoviePilot 生成 STRM、触发 Jellyfin / Emby 扫库，并以 115 实盘做落地核验。
- 影库合并本地 STRM / NFO 索引与 Jellyfin 实测字幕状态，缺集与字幕缺口一目了然。

## 界面预览

<p align="center">
  <img src="docs/screenshots/desktop-overview.png" width="100%" alt="NestFlix 桌面端审片工作台">
  <br>
  <sub><b>审片工作台</b></sub>
</p>

<table>
  <tr>
    <td align="center" width="33%">
      <img src="docs/screenshots/mobile-review.png" alt="手机端单屏审片" width="100%"><br>
      <sub><b>单屏审片</b></sub>
    </td>
    <td align="center" width="33%">
      <img src="docs/screenshots/mobile-library.png" alt="影库分季缺集" width="100%"><br>
      <sub><b>影库详情</b></sub>
    </td>
    <td align="center" width="33%">
      <img src="docs/screenshots/mobile-subscriptions.png" alt="追剧管理" width="100%"><br>
      <sub><b>追剧管理</b></sub>
    </td>
  </tr>
</table>

## 快速部署（Docker Compose）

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
    command: ["python", "-m", "reelay.main"]
```

```bash
docker compose up -d
# 浏览器打开 http://<宿主机IP>:28080，按设置页引导登录 115，
# 再按需启用 Telegram、资源站、TMDB、AI、字幕源与下游联动。
docker compose pull && docker compose up -d   # 升级
```

自定义资源站参考示例：[`sites/site.yaml.example`](sites/site.yaml.example)。需要登录 Cookie 的站点建议用环境变量传入并在 YAML 中以 `cookie_env` 引用，凭证不要写进仓库。

## 致谢与声明

- 核心架构源自上游开源项目 [Derrors/reelay](https://github.com/Derrors/reelay)，遵循 [MIT License](LICENSE)。
- 请仅用于管理个人有权访问的合法媒体资源，使用前请阅读[免责声明](DISCLAIMER.md)。
- `./data` 包含登录会话、站点规则与密钥，请妥善保管，切勿上传至公开仓库。
