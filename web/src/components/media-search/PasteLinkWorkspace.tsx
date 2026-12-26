import {
  AlertTriangle, CheckCircle2, ChevronDown, FolderTree, Layers, Link2, LoaderCircle, Pencil, Plus, RefreshCw, Search, Send, Sparkles, Star,
} from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';
import { toast } from 'sonner';
import { taskApi } from '@/api/tasks';
import { MediaCover } from '@/components/app/MediaCover';
import { Select } from '@/components/app/Select';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Skeleton } from '@/components/ui/skeleton';
import { Textarea } from '@/components/ui/textarea';
import { refreshDashboard } from '@/hooks/useDashboard';
import { compactEpisodes, mediaTypeLabel } from '@/lib/format';
import type { SubmitDialogReplaceTask } from '@/lib/submitDialog';
import type { ILinkPreviewResult, ILinkSubmitOverrides, ITaskDetail } from '@/lib/types';
import { cn, errorMessage } from '@/lib/utils';

const YYSUB_URL_RE = /yysub\.(?:cc|net)\/resource\/(?:list\/)?(\d+)/i;
const BTBTLA_DETAIL_URL_RE = /btbtla\.com\/detail\/(\d+)\.html/i;

const LINK_KIND_LABELS: Record<ILinkPreviewResult['link_kind'], string> = {
  p115: '115 分享',
  ed2k: '电驴链接',
  magnet: '磁力链接',
  web: '资源站链接',
  unknown: '链接',
};

const MEDIA_TYPE_OPTIONS = [
  { value: 'movie', label: '电影' },
  { value: 'tv', label: '剧集' },
  { value: 'anime', label: '动漫' },
];

function parseEpisodesInput(raw: string): number[] {
  const out = new Set<number>();
  for (const part of raw.split(/[,，、\s]+/).map((s) => s.trim()).filter(Boolean)) {
    const range = /^(\d{1,4})[-~～到至](\d{1,4})$/.exec(part);
    if (range) {
      const a = Number(range[1]);
      const b = Number(range[2]);
      if (a >= 1 && b >= a && b - a <= 200) {
        for (let i = a; i <= b; i += 1) out.add(i);
      }
      continue;
    }
    if (/^\d{1,4}$/.test(part)) {
      const n = Number(part);
      if (n >= 1 && n <= 2000) out.add(n);
    }
  }
  return [...out].sort((a, b) => a - b);
}

function formatEpisodesInput(eps: number[]): string {
  if (!eps.length) return '';
  return compactEpisodes(eps, 30).replace(/^第\s*/, '').replace(/\s*集$/, '');
}

function looksLikeSupportedLink(text: string): boolean {
  const t = text.trim();
  if (!t) return false;
  return /(?:magnet:\?|ed2k:\/\/|115(?:cdn)?\.com\/s\/|anxia\.com\/s\/|telegra\.ph\/|graph\.org\/|https?:\/\/)/i.test(t);
}

export interface PasteLinkWorkspaceProps {
  active: boolean;
  text: string;
  onTextChange: (next: string) => void;
  saveDirs: string[];
  dir: string;
  onDirChange: (next: string) => void;
  replaceTask?: SubmitDialogReplaceTask;
  busy: boolean;
  onBusyChange: (busy: boolean) => void;
  onOpenWebResource: (source: 'yysub' | 'btbtla', resourceId: string) => void;
  onSubmitted?: (task: ITaskDetail) => void;
  onClose: () => void;
  onFooterChange: (node: React.ReactNode) => void;
}

export function PasteLinkWorkspace({
  active,
  text,
  onTextChange,
  saveDirs,
  dir,
  onDirChange,
  replaceTask,
  busy,
  onBusyChange,
  onOpenWebResource,
  onSubmitted,
  onClose,
  onFooterChange,
}: PasteLinkWorkspaceProps) {
  const [preview, setPreview] = useState<ILinkPreviewResult | null>(null);
  const [previewing, setPreviewing] = useState(false);
  const [previewError, setPreviewError] = useState('');
  const [preferAi, setPreferAi] = useState<boolean>(true);
  const [editing, setEditing] = useState(false);
  const [showFiles, setShowFiles] = useState(false);

  // 可微调草稿字段
  const [draftTitle, setDraftTitle] = useState('');
  const [draftYear, setDraftYear] = useState('');
  const [draftType, setDraftType] = useState<'movie' | 'tv' | 'anime'>('movie');
  const [draftSeason, setDraftSeason] = useState('');
  const [draftEpisodes, setDraftEpisodes] = useState('');
  const [boundTmdbId, setBoundTmdbId] = useState<number | null>(null);
  const [matchedTitleSnapshot, setMatchedTitleSnapshot] = useState('');

  const reqSeqRef = useRef(0);
  const lastAutoTextRef = useRef('');

  const dirOptions = useMemo(
    () => saveDirs.map((item) => ({ value: item, label: item })),
    [saveDirs],
  );

  const applyPreviewResult = (res: ILinkPreviewResult, autoExpandEdit: boolean) => {
    setPreview(res);
    setPreviewError('');
    setDraftTitle(res.title || '');
    setDraftYear(res.year ? String(res.year) : '');
    setDraftType(res.media_type || 'movie');
    setDraftSeason(res.season != null ? String(res.season) : '');
    setDraftEpisodes(formatEpisodesInput(res.episodes ?? []));
    setBoundTmdbId(res.tmdbid ?? null);
    setMatchedTitleSnapshot(res.matched ? (res.title || '') : '');
    if (autoExpandEdit) {
      setEditing(!res.matched && !res.share_unavailable);
    }
  };

  const runPreview = async (
    inputText: string,
    opts?: { useAi?: boolean; overrides?: ILinkSubmitOverrides; autoExpandEdit?: boolean },
  ) => {
    const trimmed = inputText.trim();
    if (!trimmed) {
      setPreview(null);
      setPreviewError('');
      return;
    }
    // 若粘贴的是 YYSUB / BT影视 作品详情链接，直接无缝跳转进该作品的选版本/选集页
    const yyMatch = YYSUB_URL_RE.exec(trimmed);
    if (yyMatch) {
      onOpenWebResource('yysub', yyMatch[1]);
      return;
    }
    const btMatch = BTBTLA_DETAIL_URL_RE.exec(trimmed);
    if (btMatch) {
      onOpenWebResource('btbtla', btMatch[1]);
      return;
    }

    const seq = ++reqSeqRef.current;
    setPreviewing(true);
    setPreviewError('');
    try {
      const res = await taskApi.previewLink(trimmed, {
        useAi: opts?.useAi ?? preferAi,
        overrides: opts?.overrides,
      });
      if (reqSeqRef.current !== seq) return;
      applyPreviewResult(res, opts?.autoExpandEdit ?? !opts?.overrides);
    } catch (err) {
      if (reqSeqRef.current !== seq) return;
      setPreview(null);
      setPreviewError(errorMessage(err, '识别链接失败'));
    } finally {
      if (reqSeqRef.current === seq) setPreviewing(false);
    }
  };

  // 粘贴包含链接的内容后防抖 450ms 自动识别，告别点来点去
  useEffect(() => {
    if (!active) return;
    const trimmed = text.trim();
    if (!trimmed) {
      lastAutoTextRef.current = '';
      return;
    }
    if (!looksLikeSupportedLink(trimmed) || trimmed === lastAutoTextRef.current) return;
    const timer = window.setTimeout(() => {
      lastAutoTextRef.current = trimmed;
      void runPreview(trimmed, { useAi: preferAi, autoExpandEdit: true });
    }, 450);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active, text]);

  const buildOverrides = (): ILinkSubmitOverrides | undefined => {
    const cleanTitle = draftTitle.trim();
    const yearNum = /^\d{4}$/.test(draftYear.trim()) ? Number(draftYear.trim()) : null;
    const seasonNum = draftType !== 'movie' && /^\d{1,2}$/.test(draftSeason.trim()) ? Number(draftSeason.trim()) : null;
    const eps = draftType !== 'movie' ? parseEpisodesInput(draftEpisodes) : [];
    const titleChangedFromMatch = Boolean(matchedTitleSnapshot && cleanTitle && cleanTitle !== matchedTitleSnapshot.trim());
    if (!cleanTitle && !preview) return undefined;
    return {
      title: cleanTitle || preview?.title || undefined,
      original_title: preview?.original_title || undefined,
      year: yearNum,
      media_type: draftType,
      season: draftType === 'movie' ? null : seasonNum,
      episodes: draftType === 'movie' ? [] : eps,
      resolution: preview?.resolution ?? undefined,
      tmdbid: titleChangedFromMatch ? null : boundTmdbId,
      poster_path: titleChangedFromMatch ? null : (preview?.poster_path ?? null),
      overview: titleChangedFromMatch ? undefined : (preview?.overview || undefined),
    };
  };

  const rematchTmdb = async (explicit?: { title?: string; year?: number | null; media_type?: 'movie' | 'tv' | 'anime'; tmdbid?: number | null }) => {
    const trimmed = text.trim();
    if (!trimmed || previewing) return;
    const ov: ILinkSubmitOverrides = {
      title: (explicit?.title ?? draftTitle).trim() || undefined,
      year: explicit?.year !== undefined
        ? explicit.year
        : (/^\d{4}$/.test(draftYear.trim()) ? Number(draftYear.trim()) : null),
      media_type: explicit?.media_type ?? draftType,
      season: draftType !== 'movie' && /^\d{1,2}$/.test(draftSeason.trim()) ? Number(draftSeason.trim()) : null,
      episodes: draftType !== 'movie' ? parseEpisodesInput(draftEpisodes) : [],
      ...(explicit?.tmdbid ? { tmdbid: explicit.tmdbid } : {}),
    };
    await runPreview(trimmed, { useAi: false, overrides: ov, autoExpandEdit: false });
  };

  const handleSubmit = async (autoApprove: boolean) => {
    const trimmed = text.trim();
    if (!trimmed || busy) return;
    const yyMatch = YYSUB_URL_RE.exec(trimmed);
    if (yyMatch) {
      onOpenWebResource('yysub', yyMatch[1]);
      return;
    }
    const btMatch = BTBTLA_DETAIL_URL_RE.exec(trimmed);
    if (btMatch) {
      onOpenWebResource('btbtla', btMatch[1]);
      return;
    }

    onBusyChange(true);
    try {
      const overrides = buildOverrides();
      const task = await taskApi.submit(trimmed, dir || undefined, replaceTask?.taskId, {
        autoApprove,
        overrides,
        useAi: preferAi,
      });
      const title = task.context.parsed?.title || draftTitle.trim() || '链接';
      const unignored = (task.context.meta?.task as { auto_unignored?: string } | undefined)?.auto_unignored;
      const unignoreSuffix = unignored ? '（已自动移出「不再接收」）' : '';
      toast.success(
        replaceTask
          ? `已提交新源「${title}」，旧任务已自动关闭${unignoreSuffix}`
          : autoApprove
            ? `已直接加入 115 转存队列「${title}」${unignoreSuffix}`
            : `已送入审片页「${title}」${unignoreSuffix}`,
      );
      onTextChange('');
      onDirChange('');
      setPreview(null);
      setPreviewError('');
      void refreshDashboard();
      onSubmitted?.(task);
      onClose();
    } catch (err) {
      toast.error(errorMessage(err, '提交失败'));
    } finally {
      onBusyChange(false);
    }
  };

  const submitDisabled = busy || previewing || !text.trim() || Boolean(preview?.share_unavailable);

  // 透出底部固定操作栏给外层 Sheet
  useEffect(() => {
    if (!active) return;
    onFooterChange(
      <div className="space-y-2.5">
        {dirOptions.length > 0 ? (
          <div className="flex items-center gap-2">
            <span className="shrink-0 text-xs text-muted-foreground">保存目录</span>
            <div className="min-w-0 flex-1">
              <Select
                value={dir}
                onValueChange={onDirChange}
                options={dirOptions}
                placeholder={preview?.target_preview ? `自动：${preview.target_preview}` : '按分类自动落盘'}
              />
            </div>
          </div>
        ) : null}
        <div className="flex items-center justify-between gap-2">
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={submitDisabled}
            onClick={() => void handleSubmit(false)}
          >
            <Send className="size-3.5" />
            送去审片
          </Button>
          <Button
            type="button"
            size="sm"
            disabled={submitDisabled}
            onClick={() => void handleSubmit(true)}
            className="flex-1 sm:flex-initial"
          >
            {busy ? <LoaderCircle className="size-3.5 animate-spin" /> : <Plus className="size-3.5" />}
            {busy ? '正在提交…' : '直接收进 115'}
          </Button>
        </div>
      </div>,
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active, dir, dirOptions, preview, busy, previewing, text, draftTitle, draftYear, draftType, draftSeason, draftEpisodes, boundTmdbId, preferAi]);

  if (!active) return null;

  const displayTitle = draftTitle.trim() || preview?.title || (preview?.bare_magnet ? '待识别磁力资源' : '未识别片名');
  const displayYear = draftYear.trim() || (preview?.year ? String(preview.year) : '');
  const titleEdited = Boolean(matchedTitleSnapshot && draftTitle.trim() && draftTitle.trim() !== matchedTitleSnapshot.trim());

  return (
    <div className="space-y-3.5">
      {/* 链接输入区 */}
      <div className="space-y-2">
        <div className="flex items-center justify-between gap-2">
          <label htmlFor="paste-link-input" className="text-xs font-semibold text-foreground">
            粘贴 115 分享 / 电驴 / 磁力 / 资源站链接
          </label>
          <div className="flex items-center gap-1.5">
            {preview?.ai_configured ? (
              <div className="inline-flex rounded-lg border border-border/80 bg-secondary/40 p-0.5 text-[11px]">
                <button
                  type="button"
                  disabled={previewing}
                  onClick={() => {
                    setPreferAi(true);
                    if (text.trim()) void runPreview(text, { useAi: true, autoExpandEdit: true });
                  }}
                  className={cn(
                    'inline-flex items-center gap-1 rounded-md px-2 py-0.5 font-medium transition-colors',
                    preferAi ? 'bg-primary text-primary-foreground' : 'text-muted-foreground hover:text-foreground',
                  )}
                >
                  <Sparkles className="size-3" />
                  AI 识别
                </button>
                <button
                  type="button"
                  disabled={previewing}
                  onClick={() => {
                    setPreferAi(false);
                    if (text.trim()) void runPreview(text, { useAi: false, autoExpandEdit: true });
                  }}
                  className={cn(
                    'rounded-md px-2 py-0.5 font-medium transition-colors',
                    !preferAi ? 'bg-card text-foreground shadow-xs' : 'text-muted-foreground hover:text-foreground',
                  )}
                >
                  仅规则
                </button>
              </div>
            ) : null}
            <Button
              type="button"
              size="sm"
              variant="secondary"
              className="h-7 px-2.5 text-xs"
              disabled={previewing || !text.trim()}
              onClick={() => {
                lastAutoTextRef.current = text.trim();
                void runPreview(text, { useAi: preferAi, autoExpandEdit: true });
              }}
            >
              {previewing ? <LoaderCircle className="size-3 animate-spin" /> : <RefreshCw className="size-3" />}
              {preview ? '重新识别' : '立即识别'}
            </Button>
          </div>
        </div>
        <Textarea
          id="paste-link-input"
          value={text}
          onChange={(e) => {
            const next = e.target.value;
            onTextChange(next);
            if (!next.trim()) {
              setPreview(null);
              setPreviewError('');
            }
          }}
          placeholder={'直接粘贴裸链接即可，不用手打片名：\n• 115 分享：https://115cdn.com/s/xxxx?password=yyyy\n• 电驴：ed2k://|file|...（支持一次粘多集）\n• 磁力：magnet:?xt=urn:btih:...'}
          className="min-h-24 font-mono text-xs leading-5"
        />
      </div>

      {/* 加载骨架 */}
      {previewing ? (
        <div className="space-y-3 rounded-xl border border-primary/30 bg-primary/5 p-3.5">
          <div className="flex items-center gap-2 text-xs text-foreground">
            <LoaderCircle className="size-4 shrink-0 animate-spin text-primary-ink" />
            <span>正在读取链接信息并匹配 TMDB（已配置 AI 时将自动深度提取）…</span>
          </div>
          <div className="flex gap-3">
            <Skeleton className="h-24 w-16 shrink-0 rounded-lg" />
            <div className="flex-1 space-y-2 py-1">
              <Skeleton className="h-4 w-2/3" />
              <Skeleton className="h-3.5 w-1/2" />
              <Skeleton className="h-3 w-full" />
            </div>
          </div>
        </div>
      ) : previewError ? (
        <div className="flex items-start gap-2 rounded-xl border border-destructive/35 bg-destructive/8 p-3 text-xs text-destructive-ink">
          <AlertTriangle className="mt-0.5 size-4 shrink-0" />
          <div className="min-w-0 space-y-1">
            <p className="font-medium">{previewError}</p>
            <p className="text-muted-foreground">确认链接有效后可点上方「立即识别」重试，或直接点底部按钮提交。</p>
          </div>
        </div>
      ) : preview ? (
        <div className={cn(
          'space-y-3 rounded-xl border p-3.5',
          preview.share_unavailable
            ? 'border-destructive/45 bg-destructive/8'
            : preview.matched
              ? 'border-border/90 bg-card'
              : 'border-warn/45 bg-warn/5',
        )}>
          {/* 顶部识别方式与链接类型徽标 */}
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
              <span className="inline-flex items-center gap-1 rounded-md bg-secondary px-2 py-0.5 font-medium text-foreground">
                <Link2 className="size-3" />
                {LINK_KIND_LABELS[preview.link_kind]}
                {preview.link_count > 1 ? ` ×${preview.link_count}` : ''}
              </span>
              {preview.mode === 'ai' ? (
                <span className="inline-flex items-center gap-1 rounded-md bg-primary/14 px-2 py-0.5 font-medium text-primary-ink">
                  <Sparkles className="size-3" />
                  AI 识别
                </span>
              ) : (
                <span className="rounded-md bg-muted px-2 py-0.5 text-muted-foreground">
                  规则识别{preview.ai_configured ? '' : '（未配置 AI）'}
                </span>
              )}
              {preview.matched && boundTmdbId && !titleEdited ? (
                <span className="inline-flex items-center gap-0.5 rounded-md bg-ok/15 px-1.5 py-0.5 font-mono font-medium text-ok-ink">
                  <CheckCircle2 className="size-3" />
                  TMDB #{boundTmdbId}
                </span>
              ) : null}
            </div>
            <button
              type="button"
              onClick={() => setEditing((v) => !v)}
              className="press inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] font-medium text-muted-foreground hover:bg-accent hover:text-foreground"
            >
              <Pencil className="size-3" />
              {editing ? '收起微调' : '微调信息'}
            </button>
          </div>

          {/* 不可用分享强提醒 */}
          {preview.share_unavailable ? (
            <div className="flex items-start gap-2 rounded-lg border border-destructive/35 bg-background/70 px-3 py-2 text-xs text-destructive-ink">
              <AlertTriangle className="mt-0.5 size-4 shrink-0" />
              <span>该 115 分享当前无法访问：{preview.share_unavailable}</span>
            </div>
          ) : null}

          {/* 海报 + 识别详情 */}
          <div className="flex gap-3">
            <div className="w-16 shrink-0">
              <MediaCover
                posterPath={titleEdited ? null : preview.poster_path}
                title={displayTitle}
                mediaType={draftType}
                quality="w185"
              />
            </div>
            <div className="min-w-0 flex-1 space-y-1.5">
              <div className="flex flex-wrap items-baseline gap-1.5">
                <h4 className="font-serif text-base font-bold leading-5 text-foreground">{displayTitle}</h4>
                {displayYear ? <span className="font-mono text-xs text-muted-foreground">({displayYear})</span> : null}
                {preview.rating ? (
                  <span className="inline-flex items-center gap-0.5 font-mono text-xs font-medium text-warn-ink">
                    <Star className="size-3 fill-current" />
                    {preview.rating}
                  </span>
                ) : null}
              </div>
              {preview.original_title && preview.original_title !== displayTitle ? (
                <p className="truncate text-xs text-muted-foreground">{preview.original_title}</p>
              ) : null}

              <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                <span className="rounded bg-secondary px-1.5 py-0.5 font-medium text-foreground">
                  {mediaTypeLabel(draftType)}
                </span>
                {draftType !== 'movie' && (draftSeason || draftEpisodes) ? (
                  <span className="rounded bg-secondary px-1.5 py-0.5 font-mono text-foreground">
                    {draftSeason ? `S${draftSeason.padStart(2, '0')} ` : ''}
                    {draftEpisodes ? `第 ${draftEpisodes} 集` : ''}
                  </span>
                ) : null}
                {preview.resolution ? (
                  <span className="rounded bg-secondary px-1.5 py-0.5 font-mono font-medium text-foreground">
                    {preview.resolution}
                  </span>
                ) : null}
                {preview.total_size_text ? (
                  <span className="rounded bg-secondary px-1.5 py-0.5 tabular-nums text-muted-foreground">
                    {preview.total_size_text}
                  </span>
                ) : null}
              </div>

              {preview.target_preview ? (
                <p className="flex items-center gap-1 text-[11.5px] text-primary-ink">
                  <FolderTree className="size-3.5 shrink-0" />
                  <span className="truncate">自动归档：{dir || preview.target_preview}</span>
                </p>
              ) : null}
            </div>
          </div>

          {/* 特殊提示：多电影合集 / 纯哈希裸磁力 / 备注 */}
          {preview.is_collection_hint ? (
            <div className="flex items-start gap-2 rounded-lg border border-primary/30 bg-primary/8 px-3 py-2 text-xs text-foreground">
              <Layers className="mt-0.5 size-3.5 shrink-0 text-primary-ink" />
              <span>检测到链接内包含多部不同电影，下载完成后可在详情页使用「按多部电影拆分入库」。</span>
            </div>
          ) : null}

          {preview.note && !preview.share_unavailable ? (
            <p className="text-[11.5px] leading-5 text-muted-foreground">{preview.note}</p>
          ) : null}

          {/* 可折叠：微调片名/年份/季集并重查 TMDB */}
          {editing ? (
            <div className="space-y-2.5 rounded-lg border border-border/80 bg-background/75 p-3">
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-12">
                <div className="sm:col-span-6">
                  <Input
                    value={draftTitle}
                    onChange={(e) => setDraftTitle(e.target.value)}
                    placeholder="电影或剧集片名"
                    className="h-8 text-xs"
                  />
                </div>
                <div className="sm:col-span-2">
                  <Input
                    value={draftYear}
                    onChange={(e) => setDraftYear(e.target.value.replace(/\D/g, '').slice(0, 4))}
                    placeholder="年份"
                    inputMode="numeric"
                    className="h-8 font-mono text-xs"
                  />
                </div>
                <div className="sm:col-span-4">
                  <Select
                    value={draftType}
                    onValueChange={(v) => setDraftType(v as 'movie' | 'tv' | 'anime')}
                    options={MEDIA_TYPE_OPTIONS}
                    placeholder="媒体类型"
                  />
                </div>
              </div>
              {draftType !== 'movie' ? (
                <div className="grid grid-cols-2 gap-2">
                  <Input
                    value={draftSeason}
                    onChange={(e) => setDraftSeason(e.target.value.replace(/\D/g, '').slice(0, 2))}
                    placeholder="季号（如 1）"
                    inputMode="numeric"
                    className="h-8 font-mono text-xs"
                  />
                  <Input
                    value={draftEpisodes}
                    onChange={(e) => setDraftEpisodes(e.target.value)}
                    placeholder="集数（如 1-12 或 5）"
                    className="h-8 font-mono text-xs"
                  />
                </div>
              ) : null}
              <div className="flex flex-wrap items-center justify-between gap-2">
                <Button
                  type="button"
                  size="sm"
                  variant="secondary"
                  className="h-7 px-2.5 text-xs"
                  disabled={previewing || !draftTitle.trim()}
                  onClick={() => void rematchTmdb()}
                >
                  <Search className="size-3" />
                  按修改项重查 TMDB
                </Button>
                {preview.candidates && preview.candidates.length > 0 ? (
                  <div className="flex flex-wrap items-center gap-1">
                    {preview.candidates.slice(0, 3).map((c) => (
                      <button
                        key={`${c.media_type ?? 'm'}-${c.id}`}
                        type="button"
                        disabled={previewing}
                        onClick={() => void rematchTmdb({
                          title: c.title,
                          year: c.year ?? null,
                          media_type: c.media_type ?? draftType,
                          tmdbid: c.id,
                        })}
                        className={cn(
                          'press rounded border px-1.5 py-0.5 text-[11px] transition-colors',
                          boundTmdbId === c.id
                            ? 'border-primary bg-primary/12 font-medium text-primary-ink'
                            : 'border-border/80 bg-card text-foreground hover:border-primary/50',
                        )}
                      >
                        {c.title}{c.year ? ` (${c.year})` : ''}
                      </button>
                    ))}
                  </div>
                ) : null}
              </div>
            </div>
          ) : null}

          {/* 可折叠：解析到的文件清单 */}
          {preview.files.length > 0 ? (
            <div className="border-t border-border/60 pt-2">
              <button
                type="button"
                onClick={() => setShowFiles((v) => !v)}
                className="flex w-full items-center justify-between text-[11.5px] font-medium text-muted-foreground hover:text-foreground"
              >
                <span>读取到的文件清单（{preview.files.length} 个）</span>
                <ChevronDown className={cn('size-3.5 transition-transform', showFiles && 'rotate-180')} />
              </button>
              {showFiles ? (
                <ul className="mt-1.5 max-h-40 space-y-1 overflow-y-auto rounded-lg bg-muted/50 p-2 font-mono text-[11px] text-muted-foreground">
                  {preview.files.map((f) => (
                    <li key={f.name} className="truncate">{f.name}</li>
                  ))}
                </ul>
              ) : null}
            </div>
          ) : null}
        </div>
      ) : (
        <div className="rounded-xl border border-dashed border-border/80 bg-muted/20 px-4 py-5 text-center text-xs leading-6 text-muted-foreground">
          <p className="font-medium text-foreground/85">粘贴链接后自动识别片名、年份、季集与目标目录</p>
          <p>支持 115 分享（免转存只读解析）、电驴多集裸链、磁力链接与资源站作品页</p>
        </div>
      )}
    </div>
  );
}
