import {
  AlertTriangle, CheckCircle2, ChevronDown, Clock3, Copy, ExternalLink, FileCode2,
  FlaskConical, Globe, Link2, Loader2, Pencil, Plug, Plus, RefreshCw, RotateCcw,
  Save, Search, Trash2, Upload,
} from 'lucide-react';
import { useRef, useState, type ChangeEvent, type DragEvent } from 'react';
import { toast } from 'sonner';
import { configApi } from '@/api/config';
import { sourcesImportApi, type IExternalPluginItem } from '@/api/search';
import { Select } from '@/components/app/Select';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { Switch } from '@/components/ui/switch';
import { Textarea } from '@/components/ui/textarea';
import { useAsync } from '@/hooks/useAsync';
import { confirmDialog } from '@/lib/confirm';
import { fullTime, relativeTime } from '@/lib/format';
import { cn, errorMessage } from '@/lib/utils';
import { numberOrBlank, obj, strings, text } from '@/lib/values';
import { EditorHeading } from '../EditorHeading';
import type { PluginEditorProps } from '../types';
import {
  boolVal,
  DEDUP_MODE_OPTIONS,
  MIN_RESOLUTION_OPTIONS,
  parseKeywordsText,
  parseSiteConfig,
  PROXY_MODE_OPTIONS,
  type DedupMode,
  type MediaType,
  type MinResolution,
  type ProxyMode,
} from './config';

interface SiteStatus {
  site_id: string;
  label: string;
  description: string;
  mode?: 'rss' | 'html' | string;
  supports_search?: boolean;
  enabled: boolean;
  poll_enabled?: boolean;
  search_enabled?: boolean;
  proxy_mode?: ProxyMode;
  effective_proxy?: boolean;
  media_types?: MediaType[];
  custom?: boolean;
  base_url: string;
  default_base_url?: string;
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

interface TestSiteResp {
  ok: boolean;
  site_id: string;
  label: string;
  base_url: string;
  used_proxy: boolean;
  ms: number;
  listing_ok: boolean;
  listing_count: number;
  listing_error: string;
  detail_checked: boolean;
  detail_magnet_ok: boolean;
  detail_error: string;
  samples: Array<{
    id: string;
    title: string;
    size: string;
    published_at: string;
    has_link: boolean;
  }>;
  search: {
    ok: boolean;
    count: number;
    ms: number;
    samples: Array<{ title: string; subtitle: string }>;
    error: string;
  } | null;
}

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

const FALLBACK_RSS_YAML = `id: my_rss_site
label: 我的 RSS 订阅源
description: 定时拉取 RSS 订阅并提取磁力链
base_url: https://example.com
mode: rss
default_enabled: true
default_poll_enabled: false
default_search_enabled: true
proxy_mode: inherit
default_media_types: [movie, tv]
listing:
  path: /rss.xml
  magnet_in_feed: true
  watermark_pattern: 'TC|TS|CAM|枪版|预告'
search:
  path: /rss.xml?q={query}
  mode: rss
`;

const FALLBACK_HTML_YAML = `id: my_html_site
label: 我的网页资源站
description: 定时抓取静态网页并提取磁力链
base_url: https://example.com
mode: html
default_enabled: true
default_poll_enabled: false
default_search_enabled: true
proxy_mode: inherit
default_media_types: [movie, tv]
listing:
  path: /latest.html
  item_split: '<tr class="row">'
  link_pattern: '<a[^>]+href=["''](?P<url>/detail/(?P<id>\\d+)\\.html)["''][^>]*>(?P<title>.*?)</a>'
detail:
  infohash_pattern: '特征码[：:]\\s*([0-9a-fA-F]{40})'
  title_pattern: '<h1[^>]*>(.*?)</h1>'
search:
  path: /search?q={query}
  mode: html
`;

const AI_CONFIG_PROMPT = `请参考下面这份 Reelay 通用资源站 YAML 模板，结合我随后发给你的网站列表页与详情页 HTML（或 RSS 片段），生成一份可以直接上传或粘贴到 Reelay 的纯 YAML 配置：
1. 保留所有必填字段（id / label / base_url / mode / listing.path），输出合法 YAML；
2. 重要语法：所有包含 \\d / \\s / \\. 等反斜杠的正则表达式必须用单引号 '...' 包裹（内部单引号写 ''），严禁用双引号 "..."，否则 YAML 解析会报转义错误；
3. 如果目标站点提供 RSS / Atom / Torznab（含 Nyaa 的 <nyaa:infoHash>），优先生成 mode: rss 版本；
4. HTML 模式中 listing.item_split 是纯字符串字面量分隔符（不是正则），不把握时可省略；listing.link_pattern 必须包含命名捕获组 (?P<url>...) 和 (?P<title>...)，尽量包含 (?P<id>...)；
5. 如果站点支持站内搜索，请顺带填写 search.path（GET 用 {query} 占位；若搜索表单是 POST，写 method: post 和 post_body 字段映射；若搜索进入作品页再列子下载页，可用 sub_item_split / sub_link_pattern）；
6. 可选字段：proxy_mode（inherit / proxy / direct）、default_poll_enabled（是否默认参与定时轮询）、default_search_enabled（是否参与聚合搜片）。`;

const MAX_UPLOAD_BYTES = 10 * 1024 * 1024;
const MAX_YAML_BYTES = 64_000;

interface SiteEditorForm {
  editingId: string | null;
  label: string;
  baseUrl: string;
  defaultUrl: string;
  mediaTypes: MediaType[];
  pollEnabled: boolean;
  searchEnabled: boolean;
  proxyMode: ProxyMode;
  yamlDraft: string;
  uploadedName: string | null;
}

/** 网页资源源（web_sources）重构版配置编辑器：紧凑卡片 + 独立弹窗 + 单站 Dry-Run 测试 + 仓库链接一键导入。 */
export function WebSourcesEditor({
  section,
  setSection,
  initialAddOpen = false,
  initialImportOpen = false,
  hasRepoToken = false,
  onConfigMutated,
  onOpenExternalPlugin,
}: PluginEditorProps & {
  initialAddOpen?: boolean;
  initialImportOpen?: boolean;
  hasRepoToken?: boolean;
  onConfigMutated?: () => void;
  onOpenExternalPlugin?: (pluginName: string) => void;
}) {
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
  const savedRepoUrl = text(section.source_repo_url).trim();
  const savedRepoProxy = boolVal(section.source_repo_use_proxy, true);
  const excludeKeywords = strings(section.exclude_keywords);
  const includeKeywords = strings(section.include_keywords);

  const [excludeDraft, setExcludeDraft] = useState<string | null>(null);
  const [includeDraft, setIncludeDraft] = useState<string | null>(null);
  const [fetching, setFetching] = useState(false);
  const [resetting, setResetting] = useState(false);
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [showStatusPanel, setShowStatusPanel] = useState(false);

  // 1) 独立编辑弹窗状态
  const [editor, setEditor] = useState<SiteEditorForm | null>(() =>
    initialAddOpen
      ? {
          editingId: null,
          label: '新增自定义资源站',
          baseUrl: '',
          defaultUrl: '',
          mediaTypes: ['movie', 'tv'],
          pollEnabled: false,
          searchEnabled: true,
          proxyMode: 'inherit',
          yamlDraft: FALLBACK_RSS_YAML,
          uploadedName: null,
        }
      : null,
  );
  const [editorSaving, setEditorSaving] = useState(false);
  const [editorDragging, setEditorDragging] = useState(false);
  const [editorTesting, setEditorTesting] = useState(false);
  const [editorTestQuery, setEditorTestQuery] = useState('');
  const [editorTestResult, setEditorTestResult] = useState<TestSiteResp | null>(null);

  // 2) 单站 Dry-Run 测试弹窗状态
  const [testTarget, setTestTarget] = useState<SiteStatus | null>(null);
  const [testQuery, setTestQuery] = useState('');
  const [testingSite, setTestingSite] = useState(false);
  const [testResult, setTestResult] = useState<TestSiteResp | null>(null);

  // 3) 仓库/链接一键导入弹窗状态
  const [importOpen, setImportOpen] = useState(initialImportOpen);
  const [importUrl, setImportUrl] = useState(savedRepoUrl);
  const [importToken, setImportToken] = useState('');
  const [importUseProxy, setImportUseProxy] = useState(savedRepoProxy);
  const [importRemember, setImportRemember] = useState(true);
  const [importingUrl, setImportingUrl] = useState(false);
  const [uploadingFile, setUploadingFile] = useState(false);
  const [deletingPlugin, setDeletingPlugin] = useState<string | null>(null);

  const fileInputRef = useRef<HTMLInputElement>(null);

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
  const pluginsQuery = useAsync(
    () => sourcesImportApi.listPlugins(),
    [],
    '读取外部插件列表失败',
  );

  const status = statusQuery.data;
  const yamlData = yamlQuery.data;
  const externalPlugins: IExternalPluginItem[] = pluginsQuery.data?.plugins ?? [];

  const reloadAll = async () => {
    await Promise.all([statusQuery.reload(), yamlQuery.reload(), pluginsQuery.reload()]);
    onConfigMutated?.();
  };

  const updateSite = (siteId: string, patch: Record<string, unknown>) => {
    setSection((cur) => {
      const sites = obj(cur.sites);
      const prev = obj(sites[siteId]);
      return { ...cur, sites: { ...sites, [siteId]: { ...prev, ...patch } } };
    });
  };

  const openNewSiteModal = (kind: 'rss' | 'html' = 'rss') => {
    const sample = kind === 'html'
      ? (yamlData?.examples?.html || FALLBACK_HTML_YAML)
      : (yamlData?.examples?.rss || FALLBACK_RSS_YAML);
    setEditorTestResult(null);
    setEditorTestQuery('');
    setEditor({
      editingId: null,
      label: '新增资源站',
      baseUrl: '',
      defaultUrl: '',
      mediaTypes: ['movie', 'tv'],
      pollEnabled: false,
      searchEnabled: true,
      proxyMode: 'inherit',
      yamlDraft: sample,
      uploadedName: null,
    });
  };

  const openEditSiteModal = async (site: SiteStatus) => {
    const scfg = parseSiteConfig(section, site.site_id, site.default_base_url || site.base_url, {
      enabled: site.enabled,
      poll_enabled: site.poll_enabled,
      search_enabled: site.search_enabled,
      proxy_mode: site.proxy_mode,
      media_types: site.media_types,
    });
    let templates = yamlData?.templates ?? [];
    if (!templates.some((t) => t.site_id === site.site_id)) {
      try {
        const fresh = await configApi.extensionAction<YamlTemplatesResp>('web_sources', 'list_yaml_templates', {});
        templates = fresh.templates ?? [];
      } catch {
        // 忽略，下面回退提示
      }
    }
    const found = templates.find((t) => t.site_id === site.site_id);
    setEditorTestResult(null);
    setEditorTestQuery('');
    setEditor({
      editingId: site.site_id,
      label: site.label || site.site_id,
      baseUrl: scfg.base_url,
      defaultUrl: site.default_base_url || site.base_url,
      mediaTypes: scfg.media_types,
      pollEnabled: scfg.poll_enabled,
      searchEnabled: scfg.search_enabled,
      proxyMode: scfg.proxy_mode,
      yamlDraft: found?.content || '',
      uploadedName: found?.file ?? null,
    });
  };

  const handleSaveEditor = async () => {
    if (!editor || editorSaving) return;
    if (!editor.yamlDraft.trim()) {
      toast.error('YAML 配置不能为空');
      return;
    }
    setEditorSaving(true);
    try {
      const res = await configApi.extensionAction<{ ok: boolean; site_id: string; label: string; file: string }>(
        'web_sources',
        'save_yaml_template',
        { content: editor.yamlDraft, previous_id: editor.editingId ?? undefined },
      );
      // 同步更新该站点的运行设置（地址/抓取类型/用途/代理模式）
      updateSite(res.site_id, {
        enabled: true,
        poll_enabled: editor.pollEnabled,
        search_enabled: editor.searchEnabled,
        proxy_mode: editor.proxyMode,
        media_types: editor.mediaTypes,
        ...(editor.baseUrl.trim() ? { base_url: editor.baseUrl.trim() } : {}),
      });
      toast.success(`已保存资源站「${res.label}」（记得点右上角「保存」以固化开关与代理设置）`);
      setEditor(null);
      await reloadAll();
    } catch (err) {
      toast.error(errorMessage(err, '保存资源站配置失败'));
    } finally {
      setEditorSaving(false);
    }
  };

  const handleTestEditorDraft = async () => {
    if (!editor || !editor.yamlDraft.trim() || editorTesting) return;
    setEditorTesting(true);
    setEditorTestResult(null);
    try {
      const res = await configApi.extensionAction<TestSiteResp>('web_sources', 'test_site', {
        yaml_content: editor.yamlDraft,
        base_url: editor.baseUrl.trim() || undefined,
        proxy_mode: editor.proxyMode,
        query: editorTestQuery.trim() || undefined,
      });
      setEditorTestResult(res);
      if (res.ok) {
        toast.success(`测试通过：列表 ${res.listing_count} 条（${res.ms} ms）`);
      } else {
        toast.warning(res.listing_error || res.search?.error || '测试未通过，请查看下方诊断');
      }
    } catch (err) {
      toast.error(errorMessage(err, '测试站点失败'));
    } finally {
      setEditorTesting(false);
    }
  };

  const handleDeleteSite = async (siteId: string, label: string) => {
    const confirmed = await confirmDialog({
      title: `删除资源站「${label}」？`,
      description: '将删除 data/sites/ 中对应的 YAML 文件，不会影响已入库的任务记录。',
      confirmText: '确认删除',
      destructive: true,
    });
    if (!confirmed) return;
    try {
      await configApi.extensionAction('web_sources', 'delete_yaml_template', { site_id: siteId });
      setSection((cur) => {
        const sites = { ...obj(cur.sites) };
        delete sites[siteId];
        return { ...cur, sites };
      });
      if (editor?.editingId === siteId) setEditor(null);
      toast.success(`已删除资源站「${label}」`);
      await reloadAll();
    } catch (err) {
      toast.error(errorMessage(err, '删除资源站失败'));
    }
  };

  const runDryTest = async (site: SiteStatus, queryText = '') => {
    setTestTarget(site);
    setTestingSite(true);
    setTestResult(null);
    const scfg = parseSiteConfig(section, site.site_id, site.default_base_url || site.base_url, {
      proxy_mode: site.proxy_mode,
    });
    try {
      const res = await configApi.extensionAction<TestSiteResp>('web_sources', 'test_site', {
        site_id: site.site_id,
        base_url: scfg.base_url || undefined,
        proxy_mode: scfg.proxy_mode,
        query: queryText.trim() || undefined,
      });
      setTestResult(res);
    } catch (err) {
      toast.error(errorMessage(err, `测试「${site.label}」失败`));
    } finally {
      setTestingSite(false);
    }
  };

  const handleImportUrl = async (targetUrl?: string, opts?: { useProxy?: boolean; token?: string; remember?: boolean }) => {
    const cleanUrl = (targetUrl ?? importUrl).trim();
    if (!cleanUrl || importingUrl) {
      if (!cleanUrl) toast.error('请输入 GitHub 仓库链接、ZIP 链接或单文件 Raw 链接');
      return;
    }
    setImportingUrl(true);
    try {
      const res = await sourcesImportApi.importUrl({
        url: cleanUrl,
        token: (opts?.token ?? importToken).trim() || undefined,
        use_proxy: opts?.useProxy ?? importUseProxy,
        remember: opts?.remember ?? importRemember,
      });
      const parts: string[] = [];
      if (res.sites_imported.length) parts.push(`${res.sites_imported.length} 个资源站`);
      if (res.plugins_imported.length) parts.push(`${res.plugins_imported.length} 个外部插件`);
      const summary = parts.length ? `已导入 ${parts.join(' + ')}` : '导入完成';
      if (res.errors.length) {
        toast.warning(`${summary}，另有 ${res.errors.length} 项提示：${res.errors[0]}`);
      } else {
        toast.success(`${summary}，已自动加载生效`);
      }
      setImportOpen(false);
      setImportToken('');
      await reloadAll();
    } catch (err) {
      toast.error(errorMessage(err, '链接导入失败'));
    } finally {
      setImportingUrl(false);
    }
  };

  const handleFilesSelected = async (fileList: FileList | File[]) => {
    const files = Array.from(fileList);
    if (!files.length) return;

    // 单个 YAML：打开编辑弹窗核对后保存
    if (files.length === 1 && /\.(ya?ml|txt)$/i.test(files[0].name)) {
      const file = files[0];
      if (file.size > MAX_YAML_BYTES) {
        toast.error(`文件「${file.name}」超过 64 KB 限制`);
        return;
      }
      try {
        const content = (await file.text()).replace(/^\uFEFF/, '');
        if (!content.trim()) {
          toast.error(`文件「${file.name}」内容为空`);
          return;
        }
        setEditorTestResult(null);
        setEditorTestQuery('');
        setEditor({
          editingId: null,
          label: file.name,
          baseUrl: '',
          defaultUrl: '',
          mediaTypes: ['movie', 'tv'],
          pollEnabled: false,
          searchEnabled: true,
          proxyMode: 'inherit',
          yamlDraft: content,
          uploadedName: file.name,
        });
        toast.success(`已读入「${file.name}」，核对后点「保存并生效」即可`);
      } catch (err) {
        toast.error(errorMessage(err, `读取「${file.name}」失败`));
      }
      return;
    }

    // 多文件、.zip 归档或 .py 插件：直接走后端导入接口
    setUploadingFile(true);
    let sitesCount = 0;
    let pluginsCount = 0;
    const failed: string[] = [];
    try {
      for (const file of files) {
        if (file.size > MAX_UPLOAD_BYTES) {
          failed.push(`${file.name}（超过 10 MB）`);
          continue;
        }
        try {
          const res = await sourcesImportApi.uploadBundle(file);
          sitesCount += res.sites_imported.length;
          pluginsCount += res.plugins_imported.length;
          if (res.errors.length) failed.push(...res.errors);
        } catch (err) {
          failed.push(`${file.name}：${errorMessage(err, '导入失败')}`);
        }
      }
      if (sitesCount > 0 || pluginsCount > 0) {
        await reloadAll();
      }
      const okParts = [
        sitesCount ? `${sitesCount} 个资源站` : '',
        pluginsCount ? `${pluginsCount} 个外部插件` : '',
      ].filter(Boolean);
      if (okParts.length && !failed.length) {
        toast.success(`已导入 ${okParts.join(' + ')}，即刻生效`);
      } else if (okParts.length) {
        toast.warning(`已导入 ${okParts.join(' + ')}，另有 ${failed.length} 项失败：${failed[0]}`);
      } else {
        toast.error(`导入失败：${failed[0] || '未知错误'}`);
      }
    } finally {
      setUploadingFile(false);
    }
  };

  const handleFileInputChange = (e: ChangeEvent<HTMLInputElement>) => {
    if (e.target.files?.length) {
      void handleFilesSelected(e.target.files);
    }
    e.target.value = '';
  };

  const handleEditorDrop = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setEditorDragging(false);
    const file = e.dataTransfer.files?.[0];
    if (!file || !editor) return;
    if (file.size > MAX_YAML_BYTES) {
      toast.error(`文件「${file.name}」超过 64 KB 限制`);
      return;
    }
    void file.text().then((raw) => {
      setEditor((cur) => (cur ? { ...cur, yamlDraft: raw.replace(/^\uFEFF/, ''), uploadedName: file.name } : cur));
      toast.success(`已载入「${file.name}」`);
    });
  };

  const handleDeletePlugin = async (name: string) => {
    const confirmed = await confirmDialog({
      title: `卸载外部插件「${name}」？`,
      description: '将从 data/plugins/ 删除该插件，不会影响已入库数据，后续可重新从仓库链接导入。',
      confirmText: '确认卸载',
      destructive: true,
    });
    if (!confirmed) return;
    setDeletingPlugin(name);
    try {
      await sourcesImportApi.deletePlugin(name);
      toast.success(`已卸载外部插件「${name}」`);
      await reloadAll();
    } catch (err) {
      toast.error(errorMessage(err, '卸载插件失败'));
    } finally {
      setDeletingPlugin(null);
    }
  };

  const handleCopyAiPrompt = async () => {
    const sample = yamlData?.examples?.html || FALLBACK_HTML_YAML;
    const bundle = `${AI_CONFIG_PROMPT}\n\n\`\`\`yaml\n${sample.trim()}\n\`\`\``;
    try {
      await navigator.clipboard.writeText(bundle);
      toast.success('已复制 AI 提示词与配置示例');
    } catch {
      toast.error('剪贴板写入失败，请点「新建站点」后手动复制示例');
    }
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
    const confirmed = await confirmDialog({
      title: '重置抓取记录与水位线？',
      description: '将清空各站点已抓取水位线与 7 天优选账本，下次定时抓取会重新拉取最新列表。',
      confirmText: '确认重置',
    });
    if (!confirmed) return;
    setResetting(true);
    try {
      await configApi.extensionAction('web_sources', 'reset_state', {});
      toast.success('已清空抓取水位线与优选记录');
      await statusQuery.reload();
    } catch (err) {
      toast.error(errorMessage(err, '重置状态失败'));
    } finally {
      setResetting(false);
    }
  };

  const sites = status?.sites ?? [];
  const totalSubmitted = sites.reduce((sum, s) => sum + (s.totals?.submitted ?? 0), 0);
  const totalDedup = sites.reduce((sum, s) => sum + (s.totals?.dedup_skipped ?? 0), 0);
  const siteErrors = sites.filter((s) => Boolean(s.last_error));

  return (
    <div className="space-y-5">
      <input
        ref={fileInputRef}
        type="file"
        accept=".yaml,.yml,.zip,.py,.txt,text/yaml,application/zip"
        multiple
        className="hidden"
        onChange={handleFileInputChange}
      />

      {/* 1. 顶部操作区：链接导入 / 同步 / 上传 / 新建 */}
      <div className="space-y-3">
        <EditorHeading
          title={`已接入的网页资源站${sites.length ? `（${sites.length}）` : ''}`}
          description="支持直接填入私仓 / ZIP / YAML 链接一键导入，或上传本地 .yaml / .zip / .py 文件（存于 data/，升级镜像不覆盖）。"
          action={(
            <div className="flex flex-wrap items-center gap-1.5">
              <Button
                type="button"
                size="sm"
                onClick={() => {
                  setImportUrl(savedRepoUrl || importUrl);
                  setImportUseProxy(savedRepoProxy);
                  setImportOpen(true);
                }}
              >
                <Link2 className="size-3.5" />
                链接导入
              </Button>
              {savedRepoUrl ? (
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={importingUrl}
                  onClick={() => void handleImportUrl(savedRepoUrl, { useProxy: savedRepoProxy, remember: false })}
                  title={`从已记住的源仓同步：${savedRepoUrl}`}
                >
                  <RefreshCw className={cn('size-3.5', importingUrl && 'animate-spin')} />
                  同步源仓
                </Button>
              ) : null}
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={uploadingFile}
                onClick={() => fileInputRef.current?.click()}
                title="支持上传 .yaml / .yml / .zip / .py"
              >
                <Upload className="size-3.5" />
                {uploadingFile ? '导入中…' : '上传文件'}
              </Button>
              <Button type="button" size="sm" variant="outline" onClick={() => openNewSiteModal('rss')}>
                <Plus className="size-3.5" />
                新建 YAML
              </Button>
              <Button
                type="button"
                size="sm"
                variant="ghost"
                onClick={() => void handleCopyAiPrompt()}
                title="复制 AI 提示词，让 AI 帮你生成站点 YAML"
              >
                <Copy className="size-3.5" />
                AI 提示词
              </Button>
            </div>
          )}
        />

        {status?.yaml_errors?.length ? (
          <div className="rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-xs text-warning-ink space-y-1">
            {status.yaml_errors.map((e) => (
              <div key={e.file} className="flex items-start gap-1.5">
                <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
                <span>配置 {e.file} 解析失败：{e.error}</span>
              </div>
            ))}
          </div>
        ) : null}

        {/* 紧凑站点卡片列表 */}
        {sites.length === 0 ? (
          <div className="rounded-xl border border-dashed border-border/80 bg-muted/20 px-4 py-6 text-center space-y-3">
            <Globe className="mx-auto size-7 text-muted-foreground/70" />
            <div className="space-y-1">
              <div className="text-sm font-medium text-foreground">尚未添加任何网页资源站</div>
              <p className="text-xs text-muted-foreground">
                主程序不内置特定站点。你可以点「链接导入」一键拉取你的资源源仓库（自动同步 YAML 站点和外部插件），或直接上传单个 `.yaml` 文件。
              </p>
            </div>
            <div className="flex flex-wrap items-center justify-center gap-2">
              <Button type="button" size="sm" onClick={() => setImportOpen(true)}>
                <Link2 className="size-3.5" />
                链接导入资源仓
              </Button>
              <Button type="button" size="sm" variant="outline" onClick={() => fileInputRef.current?.click()}>
                <Upload className="size-3.5" />
                上传 .yaml / .zip
              </Button>
            </div>
          </div>
        ) : (
          <div className="divide-y divide-border/70 overflow-hidden rounded-xl border border-border/80 bg-card/80">
            {sites.map((site) => {
              const scfg = parseSiteConfig(section, site.site_id, site.default_base_url || site.base_url, {
                enabled: site.enabled,
                poll_enabled: site.poll_enabled,
                search_enabled: site.search_enabled,
                proxy_mode: site.proxy_mode,
                media_types: site.media_types,
              });
              const hasErr = Boolean(site.last_error);
              const effProxy = scfg.proxy_mode === 'proxy' ? true : (scfg.proxy_mode === 'direct' ? false : useProxy);
              return (
                <div key={site.site_id} className="px-3.5 py-3 space-y-1.5">
                  <div className="flex items-center justify-between gap-2">
                    <button
                      type="button"
                      onClick={() => void openEditSiteModal(site)}
                      className="min-w-0 flex-1 text-left"
                    >
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span
                          className={cn(
                            'size-2 shrink-0 rounded-full',
                            !scfg.enabled ? 'bg-muted-foreground/40' : hasErr ? 'bg-destructive' : 'bg-success',
                          )}
                        />
                        <span className="truncate text-[13.5px] font-medium text-foreground">{site.label}</span>
                        <span className="rounded bg-muted px-1.5 py-0.5 text-[10px] font-medium uppercase text-muted-foreground">
                          {site.mode === 'rss' ? 'RSS' : 'HTML'}
                        </span>
                        {scfg.enabled && scfg.poll_enabled ? (
                          <span className="rounded bg-primary/12 px-1.5 py-0.5 text-[10px] font-medium text-primary-ink">
                            定时抓取
                          </span>
                        ) : null}
                        {scfg.enabled && site.supports_search && scfg.search_enabled ? (
                          <span className="rounded bg-success/12 px-1.5 py-0.5 text-[10px] font-medium text-success-ink">
                            搜片
                          </span>
                        ) : null}
                        {scfg.proxy_mode !== 'inherit' ? (
                          <span className="rounded bg-accent px-1.5 py-0.5 text-[10px] text-muted-foreground">
                            {effProxy ? '走代理' : '直连'}
                          </span>
                        ) : null}
                      </div>
                      <div className="mt-0.5 truncate text-[11.5px] text-muted-foreground">
                        {scfg.base_url}
                        {site.watermark_id ? ` · 水位线 #${site.watermark_id}` : ''}
                      </div>
                    </button>

                    <div className="flex shrink-0 items-center gap-1">
                      <Button
                        type="button"
                        size="icon"
                        variant="ghost"
                        className="size-8 text-muted-foreground hover:text-foreground"
                        title="测试连接与试抓（不入审片）"
                        aria-label={`测试 ${site.label}`}
                        onClick={() => {
                          setTestQuery('');
                          void runDryTest(site, '');
                        }}
                      >
                        <FlaskConical className="size-3.5" />
                      </Button>
                      <Button
                        type="button"
                        size="icon"
                        variant="ghost"
                        className="size-8 text-muted-foreground hover:text-foreground"
                        title="编辑站点与 YAML"
                        aria-label={`编辑 ${site.label}`}
                        onClick={() => void openEditSiteModal(site)}
                      >
                        <Pencil className="size-3.5" />
                      </Button>
                      <Switch
                        checked={scfg.enabled}
                        aria-label={`启用 ${site.label}`}
                        onCheckedChange={(checked) => updateSite(site.site_id, { enabled: checked })}
                      />
                    </div>
                  </div>
                  {hasErr ? (
                    <div className="flex items-start gap-1.5 rounded-md bg-destructive/10 px-2.5 py-1.5 text-[11.5px] text-destructive-ink">
                      <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
                      <span className="min-w-0 flex-1 break-words">{site.last_error}</span>
                    </div>
                  ) : null}
                </div>
              );
            })}
          </div>
        )}

        {/* 已安装的外部资源插件（通过链接导入或上传 .zip/.py 安装到 data/plugins/） */}
        {externalPlugins.length > 0 ? (
          <div className="rounded-xl border border-border/70 bg-muted/20 p-3 space-y-2">
            <div className="flex items-center justify-between text-xs">
              <span className="inline-flex items-center gap-1.5 font-medium text-foreground">
                <Plug className="size-3.5 text-primary-ink" />
                已安装的外部插件（{externalPlugins.length}）
              </span>
              <span className="text-[11px] text-muted-foreground">位于 data/plugins/，升级镜像不丢失</span>
            </div>
            <div className="flex flex-wrap gap-2">
              {externalPlugins.map((plg) => (
                <div
                  key={plg.name}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-border/80 bg-card px-2.5 py-1 text-xs"
                >
                  <button
                    type="button"
                    className="font-medium text-foreground hover:text-primary-ink"
                    onClick={() => onOpenExternalPlugin?.(plg.name)}
                  >
                    {plg.name}
                  </button>
                  <button
                    type="button"
                    disabled={deletingPlugin === plg.name}
                    className="text-muted-foreground hover:text-destructive-ink"
                    title={`卸载 ${plg.name}`}
                    aria-label={`卸载 ${plg.name}`}
                    onClick={() => void handleDeletePlugin(plg.name)}
                  >
                    <Trash2 className="size-3" />
                  </button>
                </div>
              ))}
            </div>
          </div>
        ) : null}
      </div>

      {/* 2. 全局画质过滤与代理默认值 */}
      <div className="space-y-3">
        <EditorHeading
          title="全局抓取与代理设置"
          description="对开启了「定时抓取」的站点生效；单个站点可在编辑弹窗中单独覆盖代理模式与用途。"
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
              <div className="text-[13px] font-medium">默认抓取时使用系统网络代理</div>
              <div className="text-xs text-muted-foreground">复用「AI / TMDB 与代理」里的代理地址；单站可在编辑页改为强制直连或走代理。</div>
            </div>
            <Switch
              checked={useProxy}
              onCheckedChange={(v) => setSection((c) => ({ ...c, use_proxy: v }))}
            />
          </div>
          <div className="flex items-center justify-between gap-3 rounded-lg border border-border/70 bg-card px-3.5 py-2.5">
            <div className="min-w-0">
              <div className="text-[13px] font-medium">仅抓取追剧订阅列表中的作品</div>
              <div className="text-xs text-muted-foreground">开启后定时抓取只放行在追剧集，彻底避免全站陌生新片刷屏审片。</div>
            </div>
            <Switch
              checked={subscriptionsOnly}
              onCheckedChange={(v) => setSection((c) => ({ ...c, subscriptions_only: v }))}
            />
          </div>
          <div className="flex items-center justify-between gap-3 rounded-lg border border-border/70 bg-card px-3.5 py-2.5">
            <div className="min-w-0">
              <div className="text-[13px] font-medium">排除带水印 / 抢先版资源</div>
              <div className="text-xs text-muted-foreground">过滤站点标有水印或标题含枪版/抢先版标记的条目。</div>
            </div>
            <Switch
              checked={excludeWatermark}
              onCheckedChange={(v) => setSection((c) => ({ ...c, exclude_watermark: v }))}
            />
          </div>
        </div>

        <div className="rounded-xl border border-border/70 bg-muted/25">
          <button
            type="button"
            onClick={() => setShowAdvanced((v) => !v)}
            className="flex w-full items-center justify-between px-3.5 py-2.5 text-xs font-medium text-muted-foreground hover:text-foreground"
          >
            <span>高级抓取参数（轮询间隔、延迟窗口与关键词过滤）</span>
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
                  <p className="text-[11px] text-muted-foreground">填 5～1440，填 0 表示仅手动抓取。</p>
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
                  <p className="text-[11px] text-muted-foreground">每站每轮最多向下扫描的新条目数（默认 20）。</p>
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
                  <p className="text-[11px] text-muted-foreground">默认 0 表示抓到即推；设为 15 可暂存凑齐后再择优。</p>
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

      {/* 3. 运行状态与手动定时抓取（可折叠，不占首屏） */}
      <div className="rounded-xl border border-border/70 bg-card/70">
        <button
          type="button"
          onClick={() => setShowStatusPanel((v) => !v)}
          className="flex w-full items-center justify-between gap-2 px-3.5 py-3 text-left"
        >
          <div className="min-w-0">
            <div className="flex items-center gap-2 text-xs font-semibold text-foreground">
              <span>定时抓取状态与最近推送</span>
              {siteErrors.length > 0 ? (
                <span className="rounded bg-destructive/15 px-1.5 py-0.5 text-[10.5px] text-destructive-ink">
                  {siteErrors.length} 站异常
                </span>
              ) : null}
            </div>
            <div className="mt-0.5 text-[11.5px] text-muted-foreground">
              {status?.last_poll_at
                ? `上次抓取：${relativeTime(status.last_poll_at)} · 累计推送 ${totalSubmitted} 条`
                : '仅针对开启了「定时抓取」的站点；测试站点规则请直接点卡片上的测试按钮（不会污染审片）。'}
            </div>
          </div>
          <ChevronDown className={cn('size-4 shrink-0 text-muted-foreground transition-transform', showStatusPanel && 'rotate-180')} />
        </button>

        {showStatusPanel ? (
          <div className="space-y-3 border-t border-border/60 p-3.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-[11.5px] text-muted-foreground">
                {status?.last_poll_at ? `时间：${fullTime(status.last_poll_at)}` : '尚未执行过定时轮询'}
              </span>
              <div className="flex items-center gap-2">
                <Button type="button" size="sm" variant="outline" disabled={fetching} onClick={() => void handleFetchNow()}>
                  <RefreshCw className={cn('size-3.5', fetching && 'animate-spin')} />
                  {fetching ? '抓取中…' : '立即抓取一次'}
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  disabled={resetting || fetching}
                  onClick={() => void handleReset()}
                >
                  <RotateCcw className="size-3.5" />
                  重置记录
                </Button>
              </div>
            </div>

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

            {status?.recent_items?.length ? (
              <div className="space-y-1.5">
                <div className="text-xs font-medium text-muted-foreground">最近推送进入管线的资源</div>
                <div className="divide-y divide-border/50 rounded-md border border-border/60 bg-background/60">
                  {status.recent_items.slice(0, 6).map((item) => (
                    <div key={`${item.site}-${item.entry_id}-${item.task_id}`} className="flex items-center justify-between gap-2 px-3 py-2 text-xs">
                      <div className="min-w-0 truncate">
                        <span className="font-medium text-foreground">{item.title}</span>
                        {item.resolution ? (
                          <span className="ml-1.5 rounded bg-primary/10 px-1.5 py-0.5 text-[10.5px] text-primary-ink">
                            {item.resolution}
                          </span>
                        ) : null}
                        {item.size ? <span className="ml-1.5 text-muted-foreground">{item.size}</span> : null}
                      </div>
                      <div className="flex shrink-0 items-center gap-2 text-muted-foreground">
                        <span>{relativeTime(item.submitted_at)}</span>
                        {item.detail_url ? (
                          <a href={item.detail_url} target="_blank" rel="noreferrer" className="text-primary hover:underline">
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
        ) : null}
      </div>

      {/* ========== 弹窗 1：独立站点编辑弹窗（彻底告别滚动找不到编辑框） ========== */}
      <Dialog open={editor !== null} onOpenChange={(open) => { if (!open) setEditor(null); }}>
        <DialogContent className="flex max-h-[88vh] flex-col gap-0 overflow-hidden p-0 sm:max-w-2xl">
          <DialogHeader className="border-b border-border/70 px-5 py-4 text-left">
            <DialogTitle className="flex items-center gap-2 text-base">
              <FileCode2 className="size-4 text-primary-ink" />
              <span>{editor?.editingId ? `编辑站点：${editor.label}` : '新增自定义资源站'}</span>
            </DialogTitle>
            <DialogDescription className="text-xs">
              常用运行参数与 YAML 源码在同一弹窗内管理，支持直接试抓验证而不往审片灌数据。
            </DialogDescription>
          </DialogHeader>

          {editor ? (
            <div className="flex-1 space-y-4 overflow-y-auto px-5 py-4">
              {/* 常用运行参数 */}
              <div className="grid gap-3 sm:grid-cols-2">
                <div className="space-y-1">
                  <label className="text-xs font-medium">站点地址（可选覆盖镜像域名）</label>
                  <Input
                    value={editor.baseUrl}
                    placeholder={editor.defaultUrl || '留空则使用 YAML 中的 base_url'}
                    onChange={(e) => setEditor((cur) => (cur ? { ...cur, baseUrl: e.target.value } : cur))}
                  />
                </div>
                <div className="space-y-1">
                  <label className="text-xs font-medium">网络代理模式</label>
                  <Select
                    value={editor.proxyMode}
                    onValueChange={(v) => setEditor((cur) => (cur ? { ...cur, proxyMode: v as ProxyMode } : cur))}
                    options={PROXY_MODE_OPTIONS}
                  />
                </div>
              </div>

              <div className="grid gap-2.5 sm:grid-cols-2">
                <div className="flex items-center justify-between gap-2 rounded-lg border border-border/70 bg-card px-3 py-2">
                  <div>
                    <div className="text-xs font-medium">定时轮询抓取</div>
                    <div className="text-[11px] text-muted-foreground">新片自动推入审片/队列</div>
                  </div>
                  <Switch
                    checked={editor.pollEnabled}
                    onCheckedChange={(v) => setEditor((cur) => (cur ? { ...cur, pollEnabled: v } : cur))}
                  />
                </div>
                <div className="flex items-center justify-between gap-2 rounded-lg border border-border/70 bg-card px-3 py-2">
                  <div>
                    <div className="text-xs font-medium">参与聚合搜片 / 换源</div>
                    <div className="text-[11px] text-muted-foreground">需 YAML 配置 search.path</div>
                  </div>
                  <Switch
                    checked={editor.searchEnabled}
                    onCheckedChange={(v) => setEditor((cur) => (cur ? { ...cur, searchEnabled: v } : cur))}
                  />
                </div>
              </div>

              <div className="space-y-1">
                <label className="text-xs font-medium">定时抓取类型</label>
                <div className="flex items-center gap-2">
                  {([['movie', '电影'], ['tv', '剧集 / 动漫']] as const).map(([kind, label]) => {
                    const active = editor.mediaTypes.includes(kind);
                    return (
                      <Button
                        key={kind}
                        type="button"
                        size="sm"
                        variant={active ? 'default' : 'outline'}
                        className="h-8 text-xs"
                        onClick={() => {
                          if (active && editor.mediaTypes.length <= 1) {
                            toast.info('至少需要保留电影或剧集其中一项');
                            return;
                          }
                          const next = active
                            ? editor.mediaTypes.filter((t) => t !== kind)
                            : [...editor.mediaTypes, kind];
                          setEditor((cur) => (cur ? { ...cur, mediaTypes: next } : cur));
                        }}
                      >
                        {label}
                      </Button>
                    );
                  })}
                </div>
              </div>

              {/* YAML 源码区 */}
              <div
                onDragOver={(e) => { e.preventDefault(); if (!editorDragging) setEditorDragging(true); }}
                onDragLeave={() => setEditorDragging(false)}
                onDrop={handleEditorDrop}
                className={cn(
                  'space-y-2 rounded-xl border p-3 transition-colors',
                  editorDragging ? 'border-primary bg-primary/[0.05]' : 'border-border/70 bg-muted/20',
                )}
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 text-xs font-medium">
                    <span>YAML 规则源码</span>
                    {editor.uploadedName ? (
                      <span className="rounded bg-primary/12 px-1.5 py-0.5 font-mono text-[10.5px] text-primary-ink">
                        {editor.uploadedName}
                      </span>
                    ) : null}
                  </div>
                  <div className="flex flex-wrap items-center gap-1">
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      className="h-7 px-2 text-[11px]"
                      onClick={() => setEditor((cur) => (cur ? { ...cur, yamlDraft: yamlData?.examples?.rss || FALLBACK_RSS_YAML } : cur))}
                    >
                      RSS 示例
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      className="h-7 px-2 text-[11px]"
                      onClick={() => setEditor((cur) => (cur ? { ...cur, yamlDraft: yamlData?.examples?.html || FALLBACK_HTML_YAML } : cur))}
                    >
                      HTML 示例
                    </Button>
                  </div>
                </div>
                <Textarea
                  value={editor.yamlDraft}
                  onChange={(e) => setEditor((cur) => (cur ? { ...cur, yamlDraft: e.target.value } : cur))}
                  placeholder="在此粘贴或拖入 .yaml 站点规则..."
                  className="min-h-52 bg-background font-mono text-xs leading-5"
                  spellCheck={false}
                />
              </div>

              {/* 弹窗内即时 Dry-Run 测试 */}
              <div className="space-y-2 rounded-xl border border-border/70 bg-card/70 p-3">
                <div className="flex flex-wrap items-center gap-2">
                  <Input
                    value={editorTestQuery}
                    onChange={(e) => setEditorTestQuery(e.target.value)}
                    placeholder="可选：填片名顺带测试搜索（如 哪吒）"
                    className="h-8 flex-1 text-xs"
                  />
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={editorTesting || !editor.yamlDraft.trim()}
                    onClick={() => void handleTestEditorDraft()}
                  >
                    {editorTesting ? <Loader2 className="size-3.5 animate-spin" /> : <FlaskConical className="size-3.5" />}
                    测试当前配置
                  </Button>
                </div>
                {editorTestResult ? <DryRunResultBox result={editorTestResult} /> : null}
              </div>
            </div>
          ) : null}

          <DialogFooter className="flex-row items-center justify-between gap-2 border-t border-border/70 px-5 py-3">
            <div>
              {editor?.editingId ? (
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  className="text-destructive-ink hover:bg-destructive/10 hover:text-destructive-ink"
                  onClick={() => void handleDeleteSite(editor.editingId!, editor.label)}
                >
                  <Trash2 className="size-3.5" />
                  删除站点
                </Button>
              ) : null}
            </div>
            <div className="flex items-center gap-2">
              <Button type="button" size="sm" variant="ghost" onClick={() => setEditor(null)}>
                取消
              </Button>
              <Button type="button" size="sm" disabled={editorSaving} onClick={() => void handleSaveEditor()}>
                <Save className="size-3.5" />
                {editorSaving ? '保存中…' : '校验并保存'}
              </Button>
            </div>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* ========== 弹窗 2：单站 Dry-Run 测试（不写水位线、不进审片） ========== */}
      <Dialog open={testTarget !== null} onOpenChange={(open) => { if (!open) setTestTarget(null); }}>
        <DialogContent className="flex max-h-[85vh] flex-col gap-0 overflow-hidden p-0 sm:max-w-lg">
          <DialogHeader className="border-b border-border/70 px-5 py-4 text-left">
            <DialogTitle className="flex items-center gap-2 text-base">
              <FlaskConical className="size-4 text-primary-ink" />
              <span>站点测试：{testTarget?.label}</span>
            </DialogTitle>
            <DialogDescription className="text-xs">
              仅验证网络连通性、代理链路与规则解析，绝不会写入水位线或向审片队列塞入任务。
            </DialogDescription>
          </DialogHeader>
          <div className="flex-1 space-y-3 overflow-y-auto px-5 py-4">
            <div className="flex items-center gap-2">
              <Input
                value={testQuery}
                onChange={(e) => setTestQuery(e.target.value)}
                placeholder="可选：输入关键词测试站内搜索"
                className="h-9 flex-1 text-xs"
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && testTarget && !testingSite) {
                    void runDryTest(testTarget, testQuery);
                  }
                }}
              />
              <Button
                type="button"
                size="sm"
                disabled={testingSite || !testTarget}
                onClick={() => testTarget && void runDryTest(testTarget, testQuery)}
              >
                {testingSite ? <Loader2 className="size-3.5 animate-spin" /> : <Search className="size-3.5" />}
                {testingSite ? '测试中…' : '重新测试'}
              </Button>
            </div>
            {testingSite ? (
              <div className="flex items-center justify-center gap-2 py-8 text-xs text-muted-foreground">
                <Loader2 className="size-4 animate-spin" />
                正在试抓页面并校验磁力提取…
              </div>
            ) : testResult ? (
              <DryRunResultBox result={testResult} />
            ) : null}
          </div>
          <DialogFooter className="border-t border-border/70 px-5 py-3">
            <Button type="button" size="sm" variant="outline" onClick={() => setTestTarget(null)}>
              关闭
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* ========== 弹窗 3：外部资源仓库 / 链接一键导入 ========== */}
      <Dialog open={importOpen} onOpenChange={setImportOpen}>
        <DialogContent className="sm:max-w-lg">
          <DialogHeader className="text-left">
            <DialogTitle className="flex items-center gap-2 text-base">
              <Link2 className="size-4 text-primary-ink" />
              <span>链接导入资源站 / 插件仓</span>
            </DialogTitle>
            <DialogDescription className="text-xs leading-5">
              支持 GitHub 仓库链接（自动导入仓库内的 <code className="font-mono">sites/*.yaml</code> 与 <code className="font-mono">plugins/*</code>）、ZIP 归档链接或单个 Raw 文件链接。
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3.5">
            <div className="space-y-1">
              <label className="text-xs font-medium">仓库或文件链接</label>
              <Input
                value={importUrl}
                onChange={(e) => setImportUrl(e.target.value)}
                placeholder="https://github.com/你的用户名/reelay-sources"
                autoComplete="off"
              />
            </div>
            <div className="space-y-1">
              <label className="text-xs font-medium">
                访问令牌 Token（私有仓库必填，公开仓留空）
                {hasRepoToken ? <span className="ml-1.5 text-[11px] font-normal text-success-ink">已保存，留空沿用</span> : null}
              </label>
              <Input
                type="password"
                value={importToken}
                onChange={(e) => setImportToken(e.target.value)}
                placeholder={hasRepoToken ? '留空继续使用已保存的令牌，或填入新令牌替换' : 'GitHub PAT（Fine-grained，需 Contents 只读）'}
                autoComplete="new-password"
              />
            </div>
            <div className="space-y-2">
              <div className="flex items-center justify-between gap-2 rounded-lg border border-border/70 bg-card px-3 py-2">
                <div>
                  <div className="text-xs font-medium">经系统网络代理下载</div>
                  <div className="text-[11px] text-muted-foreground">拉取 GitHub 仓库时建议开启</div>
                </div>
                <Switch checked={importUseProxy} onCheckedChange={setImportUseProxy} />
              </div>
              <div className="flex items-center justify-between gap-2 rounded-lg border border-border/70 bg-card px-3 py-2">
                <div>
                  <div className="text-xs font-medium">记住此链接与令牌</div>
                  <div className="text-[11px] text-muted-foreground">令牌存入 secrets.json，后续可点「同步源仓」一键更新</div>
                </div>
                <Switch checked={importRemember} onCheckedChange={setImportRemember} />
              </div>
            </div>
          </div>
          <DialogFooter className="gap-2">
            <Button type="button" size="sm" variant="ghost" onClick={() => setImportOpen(false)}>
              取消
            </Button>
            <Button type="button" size="sm" disabled={importingUrl || !importUrl.trim()} onClick={() => void handleImportUrl()}>
              {importingUrl ? <Loader2 className="size-3.5 animate-spin" /> : <Link2 className="size-3.5" />}
              {importingUrl ? '拉取导入中…' : '立即导入'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

function DryRunResultBox({ result }: { result: TestSiteResp }) {
  return (
    <div className="space-y-2.5 text-xs">
      <div
        className={cn(
          'flex flex-wrap items-center justify-between gap-2 rounded-lg border px-3 py-2',
          result.ok
            ? 'border-success/40 bg-success/10 text-success-ink'
            : 'border-destructive/40 bg-destructive/10 text-destructive-ink',
        )}
      >
        <span className="inline-flex items-center gap-1.5 font-medium">
          {result.ok ? <CheckCircle2 className="size-3.5" /> : <AlertTriangle className="size-3.5" />}
          {result.listing_ok
            ? `列表解析 ${result.listing_count} 条${result.detail_checked ? (result.detail_magnet_ok ? ' · 首条磁力提取成功' : ' · 首条未提取到磁力') : ''}`
            : `列表抓取失败：${result.listing_error}`}
        </span>
        <span className="font-mono text-[11px] opacity-80">
          {result.used_proxy ? '经代理' : '直连'} · {result.ms} ms
        </span>
      </div>

      {result.detail_error ? (
        <div className="rounded-md bg-warning/10 px-2.5 py-1.5 text-[11.5px] text-warning-ink">
          首条详情页提取异常：{result.detail_error}
        </div>
      ) : null}

      {result.samples.length > 0 ? (
        <div className="space-y-1">
          <div className="text-[11px] font-medium text-muted-foreground">列表样本（仅预览，未入库）</div>
          <div className="divide-y divide-border/50 rounded-lg border border-border/60 bg-background/70">
            {result.samples.map((s) => (
              <div key={s.id} className="flex items-center justify-between gap-2 px-2.5 py-1.5">
                <span className="min-w-0 truncate text-foreground">{s.title || `#${s.id}`}</span>
                <span className="shrink-0 text-[10.5px] text-muted-foreground">
                  {s.size ? `${s.size} · ` : ''}{s.has_link ? '含磁力' : '待详情'}
                </span>
              </div>
            ))}
          </div>
        </div>
      ) : null}

      {result.search ? (
        <div className="space-y-1">
          <div className="flex items-center justify-between text-[11px] font-medium text-muted-foreground">
            <span>站内搜索测试</span>
            <span className="font-mono">{result.search.ms} ms</span>
          </div>
          {result.search.ok ? (
            result.search.samples.length > 0 ? (
              <div className="divide-y divide-border/50 rounded-lg border border-border/60 bg-background/70">
                {result.search.samples.map((s, idx) => (
                  <div key={`${s.title}-${idx}`} className="px-2.5 py-1.5">
                    <div className="truncate text-foreground">{s.title}</div>
                    {s.subtitle ? <div className="truncate text-[10.5px] text-muted-foreground">{s.subtitle}</div> : null}
                  </div>
                ))}
              </div>
            ) : (
              <div className="rounded-md bg-muted/40 px-2.5 py-1.5 text-muted-foreground">
                请求成功，但该关键词返回 0 条结果。
              </div>
            )
          ) : (
            <div className="rounded-md bg-destructive/10 px-2.5 py-1.5 text-destructive-ink">
              搜索失败：{result.search.error}
            </div>
          )}
        </div>
      ) : null}
    </div>
  );
}
