# 动漫数据源可行性评估：Bangumi 识别补充 + TMDB 入库元数据

> 状态：**评估方案（暂不直接接入代码）** · 日期：2027-01-02

## 1. 背景与痛点

NestFlix 当前以 **TMDB** 作为唯一权威元数据与命名/刮削 ID 来源（目录写 `[tmdbid=xxx]`，兼容 Jellyfin / Emby）。经过多轮识别加固后，近 14 天整体识别率已达 **97.9%**，剩余约 2% 的长尾误判与未命中高度集中在 **日本动画（Anime）** 场景，核心冲突来自 TMDB 与中文动漫字幕组命名体系的结构性差异：

1. **分割放送与跨季编号冲突**：字幕组按日本放送季独立命名（如 `Part 2`、`第2期`、`第3季`、`XX篇`），而 TMDB 经常把分割放送合并到同一季（如 `S01E13-E24`），甚至把新番归入旧作的 `Season 2/3`。
2. **剧场版 / OVA / OAD / 番外篇边界模糊**：字幕组经常只写副标题或日文原名，TMDB 中文译名缺失或与国内字幕组常用译名不同（如港台译名 vs 字幕组译名）。
3. **纯译名别名覆盖不足**：TMDB 的 `alternative_titles` 对新番/冷门番的民间简称、罗马音缩写收录滞后，导致纯靠 TMDB 搜索命中率低。

## 2. 目标定位与职责边界

**核心原则：Bangumi 只做「动漫识别补充与别名桥接」，TMDB 仍作为「唯一入库元数据与媒体库刮削主 ID」。**

| 职责 | Bangumi (`api.bgm.tv/v0`) | TMDB (`api.themoviedb.org/3`) |
|---|---|---|
| 触发时机 | 仅当 `media_type == "anime"`（或含日文/字幕组特征）且 TMDB 多路规则候选未命中时 | 全量影视主路径 |
| 核心作用 | 命中中文/日文/民间别名 → 反查官方日文原名 (`name`)、首播年份 (`date`)、条目类型（TV / 剧场版 / OVA） | 按 Bangumi 桥接出的日文原名/英文名精准回查 TMDB ID、海报、简介与 Jellyfin 刮削元数据 |
| 入库目录 ID | 不替换 `[tmdbid=xxx]`（避免破坏现有 Jellyfin/Emby 刮削与去重体系） | 保持唯一 `tmdbid` 权威标识 |

## 3. 技术可行性分析

### 3.1 Bangumi API 能力与限制
- **接口**：`POST https://api.bgm.tv/v0/search/subjects`（支持 `filter.type = [2]` 限定动画，`keyword` 搜索中文/日文/别名）及 `GET /v0/subjects/{subject_id}`（返回 `name` 日文原名、`name_cn` 中文名、`date` 首播日、`eps` 集数、`platform` 区分 TV / 剧场版 / OVA、`infobox` 里的全部别名）。
- **鉴权**：公开读接口无需用户 Token，但规范要求提供明确的 `User-Agent`（如 `NestFlix/1.x (https://github.com/JHeyzo/NestFlix)`）；可选支持用户填入个人 Access Token 提升限额。
- **限流与缓存**：
  - 仅在 TMDB 规则未命中且 AI 兜底前（或与 AI 候选并行）触发，调用量极低（< 3% 动漫任务）；
  - 复用进程内 TTL 缓存 + 本地 `tmdb_alias` 持久别名学习，同一部番只查一次。

### 3.2 桥接命中链路（拟议）
1. 动漫任务在 TMDB 多路并行规则候选未命中时，调用 Bangumi `search/subjects`（`type=2`）。
2. 取 Top-3 候选做标题相似度 + 首播年校验；命中后提取：
   - 官方日文原名 `subject.name`
   - 中文规范名 `subject.name_cn`
   - `infobox` 中的英文名 / 别名
   - 平台类型 `platform`（`剧场版` → 允许搜 TMDB `movie`；`TV` → 锁定 `tv`）
   - 首播年份 `date[:4]`
3. 将上述标准化名称送入现有 TMDB 校验打分池；**只有 TMDB 校验通过才算最终命中**，并把原字幕组标题写入 `tmdb_alias` 本地别名库，后续同番新集直接 0 网络开销命中。
4. 若 Bangumi 命中但 TMDB 确实无条目（极冷门 OVA / 同人动画），可在 `meta.tmdb.reason` 记为 `tmdb_no_hit` 并在 `meta.bangumi` 留存辅助展示信息，方便人工快速确认。

## 4. 风险与应对

| 风险 | 影响 | 应对措施 |
|---|---|---|
| Bangumi API 偶发超时/限流 | 拖慢单任务识别 | 独立短超时（5~8s）+ 熔断退避，失败静默降级到现有 AI 兜底，绝不阻塞主流程 |
| Bangumi 与 TMDB 分季口径不同（如 Bangumi 为第 3 季独立条目，TMDB 合并在同 ID 的 Season 3） | 按 Bangumi 首播年查 TMDB 易触发年份冲突 | 桥接回查 TMDB 时，若标题含第 N 季或 Bangumi `date` 晚于系列首播，采用「去掉季后缀 + 放宽年份」与「带年份」双查 |
| 剧场版/番外误标为 TV | 类型护栏拦截 | 利用 Bangumi `platform == "剧场版"` 精准放开 TMDB `movie` 校验，解决字幕组未写「剧场版」字样的动画电影漏匹配 |
| 国内/海外网络可达性 | 部分环境直连受限 | 复用现有 `core/proxy.py` 代理配置，可选开关控制启用（默认关闭或按需开启） |

## 5. 分阶段落地建议

- **Phase 1（低风险试点，推荐先做）**：新增独立可选插件 `plugins/bangumi_bridge`（默认关闭，管理台开关控制），仅作为 TMDB 未命中后、AI 兜底前的「别名桥接器」；记录桥接命中率与延迟日志，对比接入前后剩余 2% 动漫未命中救回率。
- **Phase 2（季号映射增强，视 Phase 1 数据决定）**：对 Bangumi `前传/续集` 关联图谱（`GET /v0/subjects/{id}/relations`）做首季追溯，自动将「第 2 期 / Part 2」映射到 TMDB 主条目 + 对应季号/集号偏移提示。
- **不建议做的事**：不建议把 Bangumi ID 当作媒体库主去重键或目录 ID（Jellyfin/Emby 原生刮削器仍以 TMDB/TVDB 为主，双主键会大幅增加去重、洗版和订阅追踪复杂度）。
