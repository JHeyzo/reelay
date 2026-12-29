import {
  AlertTriangle, CheckCircle2, ChevronDown, Clock3, Copy, ExternalLink, FileCode2,
  Globe, Pencil, Plus, RefreshCw, RotateCcw, Save, Trash2, Upload,
} from 'lucide-react';
import { useRef, useState, type ChangeEvent, type DragEvent } from 'react';
import { toast } from 'sonner';
import { configApi } from '@/api/config';
import { Select } from '@/components/app/Select';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Switch } from '@/components/ui/switch';
import { Textarea } from '@/components/ui/textarea';
import { useAsync } from '@/hooks/useAsync';
import { fullTime, relativeTime } from '@/lib/format';
import { cn, errorMessage } from '@/lib/utils';
import { numberOrBlank, obj, strings, text } from '@/lib/values';
import { EditorHeading } from '../EditorHeading';
import type { PluginEditorProps } from '../types';
import {
  boolVal,
  DEDUP_MODE_OPTIONS,
  KNOWN_SITES,
  MIN_RESOLUTION_OPTIONS,
  parseKeywordsText,
  parseSiteConfig,
  type DedupMode,
  type MediaType,
  type MinResolution,
} from './config';

interface SiteStatus {
  site_id: string;
  label: string;
  description: string;
  enabled: boolean;
  custom?: boolean;
  base_url: string;
  watermark_id: string | null;
  last_run_at: number | null;
  last_ok_at: number | null;
  last_error: string;
  consecutive_errors: number;
  totals: { submitted: number; filtered: number; dedup_skipped: number };
}

interface RecentItem {
  task_id: string;
  site: string;
  entry_id: string;
  title: string;
  release_title: string;
  resolution: string | null;
  size: string;
  media_type: string | null;
  detail_url: string;
  submitted_at: number;
}

interface StatusResp {
  last_poll_at: number | null;
  pending_count: number;
  tracked_groups: number;
  sites: SiteStatus[];
  yaml_errors?: Array<{ file: string; error: string }>;
  recent_items: RecentItem[];
}

interface YamlTemplateItem {
  site_id: string;
  label: string;
  file: string;
  content: string;
}

interface YamlTemplatesResp {
  sites_dir: string;
  templates: YamlTemplateItem[];
  examples: { html: string; rss: string };
  yaml_errors: Array<{ file: string; error: string }>;
}

const FALLBACK_RSS_YAML = `id: my_rss_site
label: 我的 RSS 订阅源
description: 定时拉取 RSS 订阅并提取磁力链
base_url: https://example.com
mode: rss
default_enabled: true
default_media_types: [movie, tv]
listing:
  path: /rss.xml
  magnet_in_feed: true
  watermark_pattern: 'TC|TS|CAM|枪版|预告'
`;

const FALLBACK_HTML_YAML = `id: my_html_site
label: 我的网页资源站
description: 定时抓取静态网页并提取磁力链
base_url: https://example.com
mode: html
default_enabled: true
default_media_types: [movie, tv]
listing:
  path: /latest.html
  item_split: '<tr class="row">'
  link_pattern: '<a[^>]+href=["''](?P<url>/detail/(?P<id>\\d+)\\.html)["''][^>]*>(?P<title>.*?)</a>'
detail:
  infohash_pattern: '特征码[：:]\\s*([0-9a-fA-F]{40})'
  title_pattern: '<h1[^>]*>(.*?)</h1>'
`;

const AI_CONFIG_PROMPT = `请参考下面这份 Reelay 通用资源站 YAML 模板，结合我随后发给你的网站列表页与详情页 HTML（或 RSS 片段），生成一份可以直接上传或粘贴到 Reelay 的纯 YAML 配置：
1. 保留所有必填字段（id / label / base_url / mode / listing.path），输出合法 YAML；
2. 重要语法：所有包含 \\d / \\s / \\. 等反斜杠的正则表达式必须用单引号 '...' 包裹（内部单引号写 ''），严禁用双引号 "..."，否则 YAML 解析会报转义错误；
3. 如果目标站点提供 RSS / Atom / Torznab（含 Nyaa 的 <nyaa:infoHash>），优先生成 mode: rss 版本；
4. HTML 模式中 listing.item_split 是纯字符串字面量分隔符（不是正则），不把握时可省略；listing.link_pattern 必须包含命名捕获组 (?P<url>...) 和 (?P<title>...)，尽量包含 (?P<id>...)；
5. 如果站点支持站内搜索，请顺带填写 search.path（GET 用 {query} 占位；若搜索表单是 POST，写 method: post 和 post_body 字段映射），这样该站点会自动接入「聚合搜片 / 换源重搜」；
6. 能力边界：支持静态 HTML 与 RSS/Atom/Torznab，自动提取 magnet / ed2k / 40 位 infohash；暂不支持 JS 动态渲染（SPA）、Cloudflare 盾人机验证、纯 .torrent 附件或 115 分享链接。`;

interface FetchResp {
  ok: boolean;
  scanned: number;
  fetched: number;
  filtered: number;
  dedup_skipped: number;
  held: number;
  submitted: number;
  duplicate_tasks: number;
  pending_count: number;
  errors: Record<string, string>;
}

const MAX_YAML_BYTES = 64_000;

/** 网页资源源（web_sources）专用配置编辑器。 */
export function WebSourcesEditor({
  section,
  setSection,
  initialAddOpen = false,
}: PluginEditorProps & { initialAddOpen?: boolean }) {
  const interval = section.poll_interval_minutes ?? 15;
  const maxItems = section.max_items_per_poll ?? 20;
  const holdMinutes = section.hold_minutes ?? 0;
  const rawRes = text(section.min_resolution);
  const minResolution: MinResolution =
    rawRes === 'any' || rawRes === '720p' || rawRes === '1080p' || rawRes === '2160p' ? rawRes : '1080p';
  const rawDedup = text(section.dedup_mode);
  const dedupMode: DedupMode =
    rawDedup === 'upgrade' || rawDedup === 'first' || rawDedup === 'off' ? rawDedup : 'upgrade';
  const excludeWatermark = boolVal(section.exclude_watermark, true);
  const subscriptionsOnly = boolVal(section.subscriptions_only, false);
  const useProxy = boolVal(section.use_proxy, false);
  const excludeKeywords = strings(section.exclude_keywords);
  const includeKeywords = strings(section.include_keywords);

  const [excludeDraft, setExcludeDraft] = useState<string | null>(null);
  const [includeDraft, setIncludeDraft] = useState<string | null>(null);
  const [fetching, setFetching] = useState(false);
  const [resetting, setResetting] = useState(false);
  const [showAdvanced, setShowAdvanced] = useState(false);

  // 在线自定义资源站配置编辑器状态
  const [yamlOpen, setYamlOpen] = useState(initialAddOpen);
  const [yamlDraft, setYamlDraft] = useState(() => (initialAddOpen ? FALLBACK_RSS_YAML : ''));
  const [yamlEditingId, setYamlEditingId] = useState<string | null>(null);
  const [yamlUploadedName, setYamlUploadedName] = useState<string | null>(null);
  const [yamlSaving, setYamlSaving] = useState(false);
  const [yamlUploading, setYamlUploading] = useState(false);
  const [yamlDragging, setYamlDragging] = useState(false);
  const [yamlDeletingId, setYamlDeletingId] = useState<string | null>(null);
  const yamlFileInputRef = useRef<HTMLInputElement>(null);

  const statusQuery = useAsync(
    () => configApi.extensionAction<StatusResp>('web_sources', 'status', {}),
    [],
    '读取网页资源站状态失败',
  );
  const yamlQuery = useAsync(
    () => configApi.extensionAction<YamlTemplatesResp>('web_sources', 'list_yaml_templates', {}),
    [],
    '读取自定义资源站配置失败',
  );
  const status = statusQuery.data;
  const yamlData = yamlQuery.data;

  const openNewYaml = (kind: 'rss' | 'html' = 'rss') => {
    const sample = kind === 'html'
      ? (yamlData?.examples?.html || FALLBACK_HTML_YAML)
      : (yamlData?.examples?.rss || FALLBACK_RSS_YAML);
    setYamlEditingId(null);
    setYamlUploadedName(null);
    setYamlDraft(sample);
    setYamlOpen(true);
  };

  const openEditYaml = (siteId: string) => {
    const found = yamlData?.templates?.find((t) => t.site_id === siteId);
    setYamlEditingId(siteId);
    setYamlUploadedName(null);
    setYamlDraft(found?.content || FALLBACK_HTML_YAML);
    setYamlOpen(true);
  };

  const triggerYamlUpload = () => {
    yamlFileInputRef.current?.click();
  };

  const importYamlFiles = async (fileList: FileList | File[]) => {
    const files = Array.from(fileList);
    if (!files.length) return;
    if (files.length === 1) {
      const file = files[0];
      if (file.size > MAX_YAML_BYTES) {
        toast.error(`文件「${file.name}」超过 64 KB 限制，请确认是否为正确的站点 YAML`);
        return;
      }
      try {
        const content = (await file.text()).replace(/^\uFEFF/, '');
        if (!content.trim()) {
          toast.error(`文件「${file.name}」内容为空`);
          return;
        }
        setYamlEditingId(null);
        setYamlUploadedName(file.name);
        setYamlDraft(content);
        setYamlOpen(true);
        toast.success(`已读取「${file.name}」，核对后点「校验并保存」即可生效`);
      } catch (err) {
        toast.error(errorMessage(err, `读取文件「${file.name}」失败`));
      }
      return;
    }

    // 多文件上传：逐个校验并直接保存至 data/sites/
    setYamlUploading(true);
    let okCount = 0;
    const failed: string[] = [];
    try {
      for (const file of files) {
        if (file.size > MAX_YAML_BYTES) {
          failed.push(`${file.name}（超过 64 KB）`);
          continue;
        }
        try {
          const content = (await file.text()).replace(/^\uFEFF/, '');
          await configApi.extensionAction<{ ok: boolean; site_id: string; label: string; file: string }>(
            'web_sources',
            'save_yaml_template',
            { content },
          );
          okCount += 1;
        } catch (err) {
          failed.push(`${file.name}：${errorMessage(err, '校验失败')}`);
        }
      }
      if (okCount > 0) {
        await Promise.all([statusQuery.reload(), yamlQuery.reload()]);
      }
      if (failed.length === 0) {
        toast.success(`已批量导入 ${okCount} 个资源站配置，即刻生效`);
      } else if (okCount > 0) {
        toast.warning(`已导入 ${okCount} 个资源站，${failed.length} 个失败：${failed[0]}`);
      } else {
        toast.error(`导入失败：${failed[0]}`);
      }
    } finally {
      setYamlUploading(false);
    }
  };

  const handleYamlFileChange = (e: ChangeEvent<HTMLInputElement>) => {
    const selected = e.target.files;
    if (selected && selected.length > 0) {
      void importYamlFiles(selected);
    }
    e.target.value = '';
  };

  const handleYamlDrop = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setYamlDragging(false);
    if (e.dataTransfer.files && e.dataTransfer.files.length > 0) {
      void importYamlFiles(e.dataTransfer.files);
    }
  };

  const handleCopyAiPrompt = async () => {
    const sample = yamlData?.examples?.html || FALLBACK_HTML_YAML;
    const bundle = `${AI_CONFIG_PROMPT}\n\n\`\`\`yaml\n${sample.trim()}\n\`\`\``;
    try {
      await navigator.clipboard.writeText(bundle);
      toast.success('已复制 AI 提示词与配置示例，直接发给 AI 即可生成');
    } catch {
      toast.error('剪贴板写入失败，请点「添加资源站」后手动复制示例');
    }
  };

  const handleSaveYaml = async () => {
    if (!yamlDraft.trim() || yamlSaving) return;
    setYamlSaving(true);
    try {
      const res = await configApi.extensionAction<{ ok: boolean; site_id: string; label: string; file: string }>(
        'web_sources',
        'save_yaml_template',
        { content: yamlDraft, previous_id: yamlEditingId ?? undefined },
      );
      toast.success(`已保存资源站「${res.label}」（${res.file}），即刻生效`);
      setYamlOpen(false);
      setYamlEditingId(null);
      setYamlUploadedName(null);
      await Promise.all([statusQuery.reload(), yamlQuery.reload()]);
    } catch (err) {
      toast.error(errorMessage(err, '保存自定义资源站失败'));
    } finally {
      setYamlSaving(false);
    }
  };

  const handleDeleteYaml = async (siteId: string, label: string) => {
    if (yamlDeletingId) return;
    setYamlDeletingId(siteId);
    try {
      await configApi.extensionAction('web_sources', 'delete_yaml_template', { site_id: siteId });
      toast.success(`已移除自定义资源站「${label}」`);
      await Promise.all([statusQuery.reload(), yamlQuery.reload()]);
    } catch (err) {
      toast.error(errorMessage(err, '删除自定义资源站失败'));
    } finally {
      setYamlDeletingId(null);
    }
  };

  const updateSite = (siteId: string, patch: Record<string, unknown>) => {
    setSection((cur) => {
      const sites = obj(cur.sites);
      const prev = obj(sites[siteId]);
      return { ...cur, sites: { ...sites, [siteId]: { ...prev, ...patch } } };
    });
  };

  const toggleMediaType = (siteId: string, current: MediaType[], target: MediaType) => {
    const exists = current.includes(target);
    if (exists && current.length <= 1) {
      toast.info('至少需要保留电影或剧集其中一项');
      return;
    }
    const next = exists ? current.filter((t) => t !== target) : [...current, target];
    updateSite(siteId, { media_types: next });
  };

  const handleFetchNow = async () => {
    setFetching(true);
    try {
      const resp = await configApi.extensionAction<FetchResp>('web_sources', 'fetch_now', {});
      const errCount = Object.keys(resp.errors || {}).length;
      if (errCount > 0) {
        const msg = Object.entries(resp.errors)
          .map(([site, err]) => `${site}: ${err}`)
          .join('；');
        toast.error(`抓取完成但存在异常：${msg}`);
      } else {
        const parts = [
          `扫描 ${resp.scanned} 条`,
          `推送 ${resp.submitted} 条`,
          resp.held ? `暂存 ${resp.held} 条` : null,
          resp.dedup_skipped ? `优选去重 ${resp.dedup_skipped} 条` : null,
          resp.filtered ? `硬过滤 ${resp.filtered} 条` : null,
        ].filter(Boolean);
        toast.success(parts.join(' · '));
      }
      await statusQuery.reload();
    } catch (err) {
      toast.error(errorMessage(err, '立即抓取失败'));
    } finally {
      setFetching(false);
    }
  };

  const handleReset = async () => {
    setResetting(true);
    try {
      await configApi.extensionAction('web_sources', 'reset_state', {});
      toast.success('已清空抓取水位线与版本优选记录，下次抓取将重新拉取最新列表');
      await statusQuery.reload();
    } catch (err) {
      toast.error(errorMessage(err, '重置状态失败'));
    } finally {
      setResetting(false);
    }
  };

  const totalSubmitted = (status?.sites ?? []).reduce((sum, s) => sum + (s.totals?.submitted ?? 0), 0);
  const totalDedup = (status?.sites ?? []).reduce((sum, s) => sum + (s.totals?.dedup_skipped ?? 0), 0);
  const siteErrors = (status?.sites ?? []).filter((s) => Boolean(s.last_error));

  return (
    <div className="space-y-5">
      {/* 1. 站点列表与添加资源站（最高频，直接首屏可见） */}
      <div className="space-y-3">
        <input
          ref={yamlFileInputRef}
          type="file"
          accept=".yaml,.yml,.txt,text/yaml,application/x-yaml,text/plain"
          multiple
          className="hidden"
          onChange={handleYamlFileChange}
        />
        <EditorHeading
          title="已接入的网页资源站"
          description="可上传或粘贴任意 RSS / 静态网页影视站 YAML（保存在 data/sites/，升级镜像不覆盖）。不懂规则？点「复制 AI 提示词」发给 AI 生成后再上传即可。"
          action={(
            <div className="flex flex-wrap items-center gap-2">
              <Button type="button" size="sm" variant="outline" onClick={() => void handleCopyAiPrompt()}>
                <Copy className="size-3.5" />
                复制 AI 提示词
              </Button>
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={yamlUploading}
                onClick={triggerYamlUpload}
                title="支持单文件读入核对或多文件批量导入 .yaml / .yml"
              >
                <Upload className="size-3.5" />
                {yamlUploading ? '导入中…' : '上传 YAML'}
              </Button>
              <Button type="button" size="sm" onClick={() => openNewYaml('rss')}>
                <Plus className="size-3.5" />
                添加资源站
              </Button>
            </div>
          )}
        />

        {yamlOpen ? (
          <div
            onDragOver={(e) => { e.preventDefault(); if (!yamlDragging) setYamlDragging(true); }}
            onDragLeave={() => setYamlDragging(false)}
            onDrop={handleYamlDrop}
            className={cn(
              'rounded-xl border bg-card p-3.5 space-y-3 shadow-sm transition-colors',
              yamlDragging ? 'border-primary bg-primary/[0.04]' : 'border-primary/40',
            )}
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-1.5 text-xs font-semibold text-foreground">
                <FileCode2 className="size-4 text-primary-ink" />
                <span>{yamlEditingId ? `编辑自定义资源站：${yamlEditingId}` : '新增自定义网页资源站'}</span>
                {yamlUploadedName ? (
                  <span className="rounded bg-primary/12 px-1.5 py-0.5 font-mono text-[10.5px] font-medium text-primary-ink">
                    {yamlUploadedName}
                  </span>
                ) : null}
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                <Button type="button" size="sm" variant="ghost" className="h-7 px-2 text-[11px]" onClick={triggerYamlUpload}>
                  <Upload className="size-3" />
                  从文件导入
                </Button>
                <Button type="button" size="sm" variant="ghost" className="h-7 px-2 text-[11px]" onClick={() => { setYamlUploadedName(null); setYamlDraft(yamlData?.examples?.rss || FALLBACK_RSS_YAML); }}>
                  RSS 示例
                </Button>
                <Button type="button" size="sm" variant="ghost" className="h-7 px-2 text-[11px]" onClick={() => { setYamlUploadedName(null); setYamlDraft(yamlData?.examples?.html || FALLBACK_HTML_YAML); }}>
                  HTML 示例
                </Button>
              </div>
            </div>
            <Textarea
              value={yamlDraft}
              onChange={(e) => setYamlDraft(e.target.value)}
              placeholder="在此粘贴站点配置，或直接把 .yaml / .yml 文件拖到这里（不懂手写可点上方「复制 AI 提示词」）..."
              className="min-h-56 bg-background font-mono text-xs leading-5"
              spellCheck={false}
            />
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-[11px] text-muted-foreground">
                {yamlDragging
                  ? '松手即可读取 YAML 文件内容'
                  : `保存后自动校验并写入 ${yamlData?.sites_dir || 'data/sites'}/<id>.yaml（支持直接拖入 .yaml，升级镜像不丢失）`}
              </span>
              <div className="flex items-center gap-2">
                <Button type="button" size="sm" variant="ghost" onClick={() => { setYamlOpen(false); setYamlEditingId(null); setYamlUploadedName(null); }}>
                  取消
                </Button>
                <Button type="button" size="sm" disabled={yamlSaving || !yamlDraft.trim()} onClick={() => void handleSaveYaml()}>
                  <Save className="size-3.5" />
                  {yamlSaving ? '校验保存中…' : '校验并保存'}
                </Button>
              </div>
            </div>
          </div>
        ) : null}

        {status?.yaml_errors?.length ? (
          <div className="rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-xs text-warning-ink space-y-1">
            {status.yaml_errors.map((e) => (
              <div key={e.file} className="flex items-start gap-1.5">
                <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
                <span>自定义站点配置 {e.file} 解析失败：{e.error}</span>
              </div>
            ))}
          </div>
        ) : null}
        <div className="space-y-2.5">
          {[
            ...KNOWN_SITES.map((s) => ({ ...s, custom: false })),
            ...(status?.sites ?? [])
              .filter((s) => !KNOWN_SITES.some((k) => k.id === s.site_id))
              .map((s) => ({
                id: s.site_id,
                label: s.label || s.site_id,
                defaultUrl: s.base_url || '',
                description: s.description || '自定义网页资源站',
                custom: Boolean(s.custom ?? true),
              })),
          ].map((site) => {
            const scfg = parseSiteConfig(section, site.id, site.defaultUrl);
            const sstatus = status?.sites?.find((s) => s.site_id === site.id);
            return (
              <div key={site.id} className="rounded-lg border border-border/70 bg-card/70 p-3.5 space-y-3">
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <Globe className="size-4 text-primary shrink-0" />
                      <span className="text-[13px] font-medium">{site.label}</span>
                      {site.custom ? (
                        <span className="rounded bg-primary/12 px-1.5 py-0.5 text-[10.5px] font-medium text-primary-ink">
                          自定义站
                        </span>
                      ) : null}
                      {sstatus?.watermark_id ? (
                        <span className="inline-flex items-center gap-1 rounded bg-muted px-1.5 py-0.5 text-[11px] text-muted-foreground">
                          <CheckCircle2 className="size-3 text-success" />
                          水位线 #{sstatus.watermark_id}
                        </span>
                      ) : null}
                    </div>
                    <p className="mt-0.5 text-xs text-muted-foreground">{site.description}</p>
                  </div>
                  <div className="flex shrink-0 items-center gap-1.5">
                    {site.custom ? (
                      <>
                        <Button
                          type="button"
                          size="icon"
                          variant="ghost"
                          className="size-7 text-muted-foreground hover:text-foreground"
                          title="编辑站点配置"
                          aria-label={`编辑 ${site.label}`}
                          onClick={() => openEditYaml(site.id)}
                        >
                          <Pencil className="size-3.5" />
                        </Button>
                        <Button
                          type="button"
                          size="icon"
                          variant="ghost"
                          disabled={yamlDeletingId === site.id}
                          className="size-7 text-destructive-ink/80 hover:bg-destructive/10 hover:text-destructive-ink"
                          title="删除自定义资源站"
                          aria-label={`删除 ${site.label}`}
                          onClick={() => void handleDeleteYaml(site.id, site.label)}
                        >
                          <Trash2 className="size-3.5" />
                        </Button>
                      </>
                    ) : null}
                    <Switch
                      checked={scfg.enabled}
                      aria-label={`启用 ${site.label}`}
                      onCheckedChange={(checked) => updateSite(site.id, { enabled: checked })}
                    />
                  </div>
                </div>
                <div className="grid gap-3 sm:grid-cols-2">
                  <div className="space-y-1">
                    <label className="text-xs text-muted-foreground">站点地址（支持填镜像域名）</label>
                    <Input
                      className="bg-card"
                      value={scfg.base_url}
                      placeholder={site.defaultUrl}
                      onChange={(e) => updateSite(site.id, { base_url: e.target.value })}
                    />
                  </div>
                  <div className="space-y-1">
                    <label className="text-xs text-muted-foreground">抓取类型</label>
                    <div className="flex items-center gap-2 pt-0.5">
                      {(
                        [
                          ['movie', '电影'],
                          ['tv', '剧集 / 动漫'],
                        ] as const
                      ).map(([kind, label]) => {
                        const active = scfg.media_types.includes(kind);
                        return (
                          <Button
                            key={kind}
                            type="button"
                            size="sm"
                            variant={active ? 'default' : 'outline'}
                            className="h-8 text-xs"
                            onClick={() => toggleMediaType(site.id, scfg.media_types, kind)}
                          >
                            {label}
                          </Button>
                        );
                      })}
                    </div>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {/* 2. 画质与抓取过滤 */}
      <div className="space-y-3">
        <EditorHeading
          title="画质与抓取过滤"
          description="高频筛选直接放在这里，轮询周期、延迟汇总与关键词规则收敛在下方高级参数里。"
        />
        <div className="space-y-1">
          <label className="text-xs font-medium">最低清晰度门槛</label>
          <Select
            value={minResolution}
            onValueChange={(v) => setSection((c) => ({ ...c, min_resolution: v }))}
            options={MIN_RESOLUTION_OPTIONS}
          />
        </div>

        <div className="space-y-2">
          <div className="flex items-center justify-between gap-3 rounded-lg border border-border/70 bg-card px-3.5 py-2.5">
            <div className="min-w-0">
              <div className="text-[13px] font-medium">排除带水印 / 抢先版资源</div>
              <div className="text-xs text-muted-foreground">过滤站点标有水印或标题含抢先版标记的条目。</div>
            </div>
            <Switch
              checked={excludeWatermark}
              onCheckedChange={(v) => setSection((c) => ({ ...c, exclude_watermark: v }))}
            />
          </div>
          <div className="flex items-center justify-between gap-3 rounded-lg border border-border/70 bg-card px-3.5 py-2.5">
            <div className="min-w-0">
              <div className="text-[13px] font-medium">仅抓取追剧订阅列表中的作品</div>
              <div className="text-xs text-muted-foreground">开启后只放行命中你订阅清单的作品，彻底防止全站更新刷屏。</div>
            </div>
            <Switch
              checked={subscriptionsOnly}
              onCheckedChange={(v) => setSection((c) => ({ ...c, subscriptions_only: v }))}
            />
          </div>
          <div className="flex items-center justify-between gap-3 rounded-lg border border-border/70 bg-card px-3.5 py-2.5">
            <div className="min-w-0">
              <div className="text-[13px] font-medium">抓取时使用系统网络代理</div>
              <div className="text-xs text-muted-foreground">服务器直连打不开资源站时开启，复用「设置 → AI / TMDB 与代理」里的代理地址。</div>
            </div>
            <Switch
              checked={useProxy}
              onCheckedChange={(v) => setSection((c) => ({ ...c, use_proxy: v }))}
            />
          </div>
        </div>

        <div className="rounded-xl border border-border/70 bg-muted/25">
          <button
            type="button"
            onClick={() => setShowAdvanced((v) => !v)}
            className="flex w-full items-center justify-between px-3.5 py-2.5 text-xs font-medium text-muted-foreground hover:text-foreground"
          >
            <span>高级抓取参数（间隔、延迟窗口与关键词过滤）</span>
            <ChevronDown className={cn('size-4 transition-transform', showAdvanced && 'rotate-180')} />
          </button>
          {showAdvanced ? (
            <div className="space-y-4 border-t border-border/60 p-3.5">
              <div className="grid gap-3 sm:grid-cols-2">
                <div className="space-y-1">
                  <label className="text-xs font-medium">轮询间隔（分钟）</label>
                  <Input
                    className="bg-card"
                    type="number"
                    min={0}
                    max={1440}
                    value={text(interval)}
                    onChange={(e) => setSection((c) => ({ ...c, poll_interval_minutes: numberOrBlank(e.target.value) }))}
                  />
                  <p className="text-[11px] text-muted-foreground">填 5～1440，填 0 表示仅手动点击抓取。</p>
                </div>
                <div className="space-y-1">
                  <label className="text-xs font-medium">单轮最多解析条数</label>
                  <Input
                    className="bg-card"
                    type="number"
                    min={1}
                    max={100}
                    value={text(maxItems)}
                    onChange={(e) => setSection((c) => ({ ...c, max_items_per_poll: numberOrBlank(e.target.value) }))}
                  />
                  <p className="text-[11px] text-muted-foreground">每次最多向下扫描的新条目数（默认 20）。</p>
                </div>
                <div className="space-y-1">
                  <label className="text-xs font-medium">跨轮版本优选策略</label>
                  <Select
                    value={dedupMode}
                    onValueChange={(v) => setSection((c) => ({ ...c, dedup_mode: v }))}
                    options={DEDUP_MODE_OPTIONS}
                  />
                </div>
                <div className="space-y-1">
                  <label className="flex items-center gap-1.5 text-xs font-medium">
                    <Clock3 className="size-3.5 text-muted-foreground" />
                    延迟汇总窗口（分钟，0～60）
                  </label>
                  <Input
                    className="bg-card"
                    type="number"
                    min={0}
                    max={60}
                    value={text(holdMinutes)}
                    onChange={(e) => setSection((c) => ({ ...c, hold_minutes: numberOrBlank(e.target.value) }))}
                  />
                  <p className="text-[11px] text-muted-foreground">
                    默认 0 表示抓到即推；设为如 15 则暂存凑齐后再挑最优。
                  </p>
                </div>
              </div>

              <div className="grid gap-3 sm:grid-cols-2">
                <div className="space-y-1">
                  <label className="text-xs font-medium">排除关键词（逗号分隔）</label>
                  <Input
                    className="bg-card"
                    value={excludeDraft ?? excludeKeywords.join(', ')}
                    placeholder="TC, TS, CAM, 枪版, 预告"
                    onChange={(e) => {
                      setExcludeDraft(e.target.value);
                      setSection((c) => ({ ...c, exclude_keywords: parseKeywordsText(e.target.value) }));
                    }}
                    onBlur={() => setExcludeDraft(null)}
                  />
                </div>
                <div className="space-y-1">
                  <label className="text-xs font-medium">必含关键词（留空表示不限）</label>
                  <Input
                    className="bg-card"
                    value={includeDraft ?? includeKeywords.join(', ')}
                    placeholder="留空不限制，如：中字, 国语"
                    onChange={(e) => {
                      setIncludeDraft(e.target.value);
                      setSection((c) => ({ ...c, include_keywords: parseKeywordsText(e.target.value) }));
                    }}
                    onBlur={() => setIncludeDraft(null)}
                  />
                </div>
              </div>
            </div>
          ) : null}
        </div>
      </div>

      {/* 3. 运行状态与手动触发（放在配置区下方，不遮挡首屏站点管理） */}
      <div className="rounded-lg border border-border/70 bg-card/70 p-3.5 space-y-3">
        <EditorHeading
          title="抓取状态与最近推送"
          description={
            status?.last_poll_at
              ? `上次抓取：${relativeTime(status.last_poll_at)}（${fullTime(status.last_poll_at)}）`
              : '尚未执行过抓取；开启插件并保存配置后将按间隔自动轮询，也可手动触发一次。'
          }
          action={
            <div className="flex flex-wrap items-center gap-2">
              <Button type="button" size="sm" variant="outline" disabled={fetching} onClick={handleFetchNow}>
                <RefreshCw className={cn('size-3.5', fetching && 'animate-spin')} />
                {fetching ? '抓取中…' : '立即抓取一次'}
              </Button>
              <Button
                type="button"
                size="sm"
                variant="ghost"
                disabled={resetting || fetching}
                onClick={handleReset}
                title="清空水位线和优选账本，便于重新测试抓取"
              >
                <RotateCcw className="size-3.5" />
                重置记录
              </Button>
            </div>
          }
        />

        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 text-xs">
          <div className="rounded-md bg-muted/50 px-2.5 py-2">
            <div className="text-muted-foreground">累计推送</div>
            <div className="mt-0.5 text-sm font-semibold">{totalSubmitted} 条</div>
          </div>
          <div className="rounded-md bg-muted/50 px-2.5 py-2">
            <div className="text-muted-foreground">优选拦截</div>
            <div className="mt-0.5 text-sm font-semibold">{totalDedup} 条</div>
          </div>
          <div className="rounded-md bg-muted/50 px-2.5 py-2">
            <div className="text-muted-foreground">延迟暂存</div>
            <div className="mt-0.5 text-sm font-semibold">{status?.pending_count ?? 0} 组</div>
          </div>
          <div className="rounded-md bg-muted/50 px-2.5 py-2">
            <div className="text-muted-foreground">7 天版本账本</div>
            <div className="mt-0.5 text-sm font-semibold">{status?.tracked_groups ?? 0} 组</div>
          </div>
        </div>

        {siteErrors.length > 0 ? (
          <div className="rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive space-y-1">
            {siteErrors.map((s) => (
              <div key={s.site_id} className="flex items-start gap-1.5">
                <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
                <span>{s.label} 最近抓取失败：{s.last_error}</span>
              </div>
            ))}
          </div>
        ) : null}

        {status?.recent_items?.length ? (
          <div className="space-y-1.5 pt-1">
            <div className="text-xs font-medium text-muted-foreground">最近推送进入管线的资源</div>
            <div className="space-y-1">
              {status.recent_items.slice(0, 5).map((item) => (
                <div
                  key={`${item.site}:${item.entry_id}`}
                  className="flex items-center justify-between gap-2 rounded-md bg-muted/40 px-2.5 py-1.5 text-xs"
                >
                  <div className="min-w-0 flex-1 truncate">
                    <span className="font-medium">{item.title}</span>
                    {item.resolution ? (
                      <span className="ml-1.5 rounded bg-primary/10 px-1 py-0.5 text-[10px] text-primary">
                        {item.resolution}
                      </span>
                    ) : null}
                    {item.size ? <span className="ml-1.5 text-muted-foreground">{item.size}</span> : null}
                  </div>
                  <div className="flex shrink-0 items-center gap-2 text-muted-foreground">
                    <span>{relativeTime(item.submitted_at)}</span>
                    {item.detail_url ? (
                      <a
                        href={item.detail_url}
                        target="_blank"
                        rel="noreferrer"
                        className="text-primary hover:underline"
                        title="打开原页面"
                      >
                        <ExternalLink className="size-3.5" />
                      </a>
                    ) : null}
                  </div>
                </div>
              ))}
            </div>
          </div>
        ) : null}
      </div>
    </div>
  );
}
