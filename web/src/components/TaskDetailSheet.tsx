import {
  AlertTriangle, Ban, BellPlus, Check, CheckSquare, ChevronDown, CircleAlert, Clock, Copy, FolderTree, Layers, Loader2, Pencil, RefreshCw, RotateCcw, Search, ShieldCheck, Square, Star, Trash2, X,
} from 'lucide-react';
import { useRef, useState } from 'react';
import { toast } from 'sonner';
import { inboxApi, type ISaveDirs } from '@/api/inbox';
import { subscriptionApi } from '@/api/subscriptions';
import { taskApi } from '@/api/tasks';
import { ActionMenu, type ActionMenuItem } from '@/components/app/ActionMenu';
import { ErrorState } from '@/components/app/ErrorState';
import { Field } from '@/components/app/Field';
import { MediaCover } from '@/components/app/MediaCover';
import { Select } from '@/components/app/Select';
import { Sheet } from '@/components/app/Sheet';
import { StatusBadge, ToneBadge } from '@/components/app/StatusBadge';
import { CollectionSplitSheet } from '@/components/CollectionSplitSheet';
import { ConflictDialog, OrganizeConflict } from '@/components/OrganizeConflict';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Skeleton } from '@/components/ui/skeleton';
import { Textarea } from '@/components/ui/textarea';
import { useAsync } from '@/hooks/useAsync';
import { refreshDashboard } from '@/hooks/useDashboard';
import { confirmDialog } from '@/lib/confirm';
import { CONFLICT_DONE, confirmAbandon, type ConflictChoice } from '@/lib/conflict';
import { episodeLabel, friendlySourceName, fullTime, mediaTypeLabel, rawSourceTitle, relativeTime } from '@/lib/format';
import { CONFIDENCE_CAP_LABELS, MEDIA_TYPE_LABELS } from '@/lib/status';
import { resolveSplitChild } from '@/lib/splitChild';
import { openSubmitDialog } from '@/lib/submitDialog';
import { announceIgnoredWork, announceSubscription, confirmIgnoreWork } from '@/lib/subscriptions';
import {
  ACTION_DONE, ACTION_ENDPOINT, actionBody, allows, buildParsedPatch, isParsedDirty, type PostedAction,
} from '@/lib/taskActions';
import type { IOrganizeConflict, IParsedResource, ITaskDetail, ITransferPartial, TaskActionName } from '@/lib/types';
import { cn, copyText, errorMessage } from '@/lib/utils';

const MEDIA_TYPES = Object.entries(MEDIA_TYPE_LABELS).map(([value, label]) => ({ value, label }));

const EXTRA_HINT_RE = /(?:^|[^a-z])(?:sample|trailer|teaser|featurette|preview|extras?|quick[ ._-]?view|recap|reaction|highlight)(?![a-z])|预告|花絮|片花|样片|彩蛋|特辑|幕后|速看|抢先看|先导片?|纯享|陪看|精编|看点|超前营业|衍生/i;
const EP_HINT_RE = /(?:S(\d{1,2})[ ._-]*EP?(\d{1,4})|(?<![a-z0-9])EP?[ ._-]?(\d{1,4})(?![0-9])|第\s*(\d{1,4})\s*[集话話])/i;

function candidateEpisodeTag(name: string): string | null {
  const m = name.match(EP_HINT_RE);
  if (!m) return null;
  if (m[1] && m[2]) return `S${m[1].padStart(2, '0')}E${m[2].padStart(2, '0')}`;
  const ep = m[3] || m[4];
  return ep ? `E${ep.padStart(2, '0')}` : null;
}

function defaultKeepNames(cands: Array<{ name: string; size?: number | null }>): string[] {
  const nonExtra = cands.filter((c) => !EXTRA_HINT_RE.test(c.name));
  const pool = nonExtra.length > 0 ? nonExtra : cands;
  const bestByEp = new Map<string, { name: string; size: number }>();
  const unkeyed: string[] = [];
  for (const c of pool) {
    const tag = candidateEpisodeTag(c.name);
    const sz = typeof c.size === 'number' ? c.size : 0;
    if (!tag) {
      unkeyed.push(c.name);
      continue;
    }
    const prev = bestByEp.get(tag);
    if (!prev || sz > prev.size) {
      bestByEp.set(tag, { name: c.name, size: sz });
    }
  }
  return [...[...bestByEp.values()].map((v) => v.name), ...unkeyed];
}

function Section({ title, badge, icon: Icon, children }: {
  title: string; badge?: React.ReactNode; icon?: typeof FolderTree; children: React.ReactNode;
}) {
  return (
    <section className="space-y-3 border-t border-border/75 pt-4 first:border-t-0 first:pt-0">
      <div className="flex items-center justify-between gap-2">
        <h3 className="flex items-center gap-1.5 text-[13px] font-semibold tracking-[0.01em] text-foreground">
          {Icon ? <Icon className="size-3.5 text-primary-ink" /> : null}
          {title}
        </h3>
        {badge}
      </div>
      {children}
    </section>
  );
}

interface TaskDetailSheetProps {
  taskId: string | null;
  onClose: () => void;
  /** 任务状态被修改后回调，用于刷新列表。 */
  onChanged?: () => void;
  /** 页面已经有的保存目录（收件箱接口顺带返回）；不传时打开需要选目录的任务再读取。 */
  saveDirs?: ISaveDirs;
  /** 打开后若存在整理冲突，直接弹出冲突处理对话框，省去再点一次「处理冲突」。 */
  autoOpenConflict?: boolean;
}

interface TaskMeta {
  confidence?: { score?: number; caps?: string[] };
  organize?: { plan?: Array<{ target_dir: string; target_name: string }>; error?: string; pending_conflict?: IOrganizeConflict };
  storage?: {
    partial?: ITransferPartial;
    landed?: unknown[];
    /** 拆包子任务/单选文件身份（存量任务兜底，字段类型防御式读取见 resolveSplitChild）。 */
    split_file_id?: unknown;
    split_file?: unknown;
    selection_hints?: unknown;
  };
  task?: { approval_round?: number };
  external_library?: {
    movie_in_library?: boolean;
    upgrade_basis?: string;
    actual_resolution?: string;
    actual_file?: string;
    existing_resolution?: string;
    unavailable?: boolean;
  };
}

export function TaskDetailSheet({ taskId, onClose, onChanged, saveDirs, autoOpenConflict = false }: TaskDetailSheetProps) {
  const loaded = useAsync(() => (taskId ? taskApi.get(taskId) : Promise.resolve(null)), [taskId], '读取任务详情失败');
  const detail = loaded.stale ? null : loaded.data ?? null;
  const [shown, setShown] = useState<ITaskDetail | null>(null);
  const [draft, setDraft] = useState<Partial<IParsedResource>>({});
  const [episodesText, setEpisodesText] = useState('');
  const [targetDir, setTargetDir] = useState('');
  const [busy, setBusy] = useState(false);
  const [choosing, setChoosing] = useState(false);
  const [actionError, setActionError] = useState('');
  const [editing, setEditing] = useState(false);
  const [showRaw, setShowRaw] = useState(false);
  const editSectionRef = useRef<HTMLElement | null>(null);

  // 换了任务或保存了修改：表单回到这份详情（渲染时同步，而不是在 effect 里再设一次）
  if (detail !== shown) {
    const switchedTask = detail?.task_id !== shown?.task_id;
    setShown(detail);
    setDraft(detail?.context.parsed ?? {});
    setEpisodesText((detail?.context.parsed?.episodes ?? []).join(', '));
    if (switchedTask) {
      setTargetDir('');
      const hasConflict = Boolean((detail?.context.meta as TaskMeta | undefined)?.organize?.pending_conflict);
      setChoosing(Boolean(autoOpenConflict && hasConflict));
      setActionError('');
      setEditing(detail?.state === 'need_manual');
      setShowRaw(false);
    }
  }

  const can = (action: TaskActionName) => allows(detail?.actions, action);
  const needDirs = can('approve') || can('reorganize');
  const fetchedDirs = useAsync(
    () => (needDirs && !saveDirs ? inboxApi.saveDirs() : Promise.resolve(null)),
    [taskId, needDirs, Boolean(saveDirs)],
  );
  const dirs = saveDirs ?? fetchedDirs.data ?? null;

  const parsed = detail?.context.parsed;
  const isMovie = draft.media_type === 'movie';
  const patchPayload = () => buildParsedPatch(draft, episodesText);
  const dirty = can('correct') && isParsedDirty(draft, episodesText, parsed);

  const updateDraft = (patch: Partial<IParsedResource>) => {
    setActionError('');
    setDraft((prev) => ({ ...prev, ...patch }));
  };

  const finish = (message: string) => {
    toast.success(message);
    void refreshDashboard();
    onChanged?.();
    onClose();
  };

  const requestClose = () => {
    if (busy) return;
    if (!dirty) { onClose(); return; }
    void confirmDialog({
      title: '放弃未保存的识别修改？',
      description: '你修改了识别结果但尚未保存，关闭后这些更改将丢失。',
      confirmText: '放弃并关闭',
      cancelText: '继续编辑',
      destructive: true,
    }).then((ok) => { if (ok) onClose(); });
  };

  const run = async (
    action: PostedAction,
    conflictChoice?: ConflictChoice,
    conflictOpts?: { applyAll?: boolean; includeSameWork?: boolean },
  ) => {
    if (!detail) return;
    setBusy(true);
    setActionError('');
    let savedFirst = false;
    try {
      let current = detail;
      if (
        dirty
        && can('correct')
        && (action === 'approve' || action === 'reorganize' || action === 'resolve_conflict' || action === 'reconcile')
      ) {
        const next = await taskApi.correct(detail.task_id, patchPayload());
        current = next;
        loaded.mutate(() => next);
        savedFirst = true;
        void refreshDashboard();
        onChanged?.();
      }
      const extMeta = (current.context.meta?.external_library ?? {}) as NonNullable<TaskMeta['external_library']>;
      const taskMeta = (current.context.meta?.task ?? {}) as NonNullable<TaskMeta['task']>;
      const isMismatchReconfirm = Boolean(extMeta.movie_in_library && extMeta.upgrade_basis === 'mismatch_reconfirm');
      const isUnavailableReconfirm = Boolean(extMeta.unavailable);
      const resp = await taskApi.act(
        detail.task_id,
        ACTION_ENDPOINT[action],
        actionBody(action, {
          dir: targetDir,
          conflict: conflictChoice,
          applyAll: conflictOpts?.applyAll,
          includeSameWork: conflictOpts?.includeSameWork,
          ...(action === 'approve' && isMismatchReconfirm
            ? { confirmMismatch: true, approvalRound: taskMeta.approval_round ?? 0 }
            : action === 'approve' && isUnavailableReconfirm
              ? { confirmUnavailable: true, approvalRound: taskMeta.approval_round ?? 0 }
              : action === 'approve' && (taskMeta.approval_round ?? 0) > 0
                ? { approvalRound: taskMeta.approval_round }
                : {}),
        }),
      ) as { applied_tasks?: number } | undefined;
      const appliedCount = typeof resp?.applied_tasks === 'number' ? resp.applied_tasks : 1;
      const conflictToast = conflictChoice
        ? (appliedCount > 1
          ? `${CONFLICT_DONE[conflictChoice]}（已一并处理本剧 ${appliedCount} 条冲突任务）`
          : conflictOpts?.applyAll
            ? `${CONFLICT_DONE[conflictChoice]}（已应用到本任务全部集）`
            : CONFLICT_DONE[conflictChoice])
        : null;
      finish(
        conflictToast
          ?? (action === 'approve'
            ? `已加入转存队列「${parsed?.title ?? '资源'}」`
            : ACTION_DONE[action]),
      );
    } catch (err) {
      const base = errorMessage(err, '操作失败');
      const msg = savedFirst ? `识别修改已保存，但操作失败：${base}` : base;
      setActionError(msg);
      toast.error(msg);
    } finally {
      setBusy(false);
    }
  };

  const subscribe = async () => {
    if (!detail) return;
    setBusy(true);
    setActionError('');
    try {
      const { subscription, pending } = await subscriptionApi.addFromTask(detail.task_id);
      announceSubscription(subscription, pending, () => {
        onChanged?.();
        loaded.reload();
      });
      void refreshDashboard();
      onChanged?.();
      loaded.reload();
    } catch (err) {
      const msg = errorMessage(err, '订阅失败');
      setActionError(msg);
      toast.error(msg);
    } finally {
      setBusy(false);
    }
  };

  const ignoreWork = async () => {
    if (!detail) return;
    if (!(await confirmIgnoreWork(parsed?.title))) return;
    setBusy(true);
    setActionError('');
    try {
      const { work, rejected } = await subscriptionApi.ignoreWorkFromTask(detail.task_id);
      announceIgnoredWork(work, rejected, detail.task_id);
      void refreshDashboard();
      onChanged?.();
      if (rejected.includes(detail.task_id)) onClose();
      else loaded.reload();
    } catch (err) {
      const msg = errorMessage(err, '设置不再接收失败');
      setActionError(msg);
      toast.error(msg);
    } finally {
      setBusy(false);
    }
  };

  const saveParsed = async () => {
    if (!detail) return;
    setBusy(true);
    setActionError('');
    try {
      const next = await taskApi.correct(detail.task_id, patchPayload());
      loaded.mutate(() => next);
      toast.success('识别信息已保存');
      void refreshDashboard();
      onChanged?.();
    } catch (err) {
      const msg = errorMessage(err, '保存失败');
      setActionError(msg);
      toast.error(msg);
    } finally {
      setBusy(false);
    }
  };

  const backdrop = parsed?.raw_fields?.backdrop_path as string | undefined;
  const tmdbid = parsed?.raw_fields?.tmdbid as number | undefined;
  const meta = (detail?.context.meta ?? {}) as TaskMeta;
  const plan = meta.organize?.plan ?? [];
  const organizeError = meta.organize?.error;
  const partial = meta.storage?.partial;
  const conflict = can('resolve_conflict') ? meta.organize?.pending_conflict : undefined;
  const reorganize = () => (conflict ? setChoosing(true) : void run('reorganize'));

  const isShareCollection = Boolean(
    parsed?.share_code
    && !(Array.isArray(meta.storage?.landed) && (meta.storage.landed?.length ?? 0) > 0),
  );
  // 拆包子任务守卫：已选定单文件（split_context / meta.storage.split_file_id /
  // selection_hints.movie_file）时不再渲染父包拆分/多候选块，改为已选文件提示 + 重试。
  const splitChild = detail ? resolveSplitChild(detail.split_context, meta.storage) : null;
  // 多正片候选列表：支持待人工暂存任务与转存前校验拦截的 115 分享多候选任务（含历史 failed 任务兜底解析）
  const manualCandidates: Array<{ name: string; size?: number | null }> = (() => {
    if (!detail || splitChild) return [];
    const eligibleState = detail.state === 'need_manual' || (detail.state === 'failed' && isShareCollection);
    if (!eligibleState) return [];
    if (detail.manual_candidates?.length) return detail.manual_candidates;
    const rawErr = (detail.error ?? '').split(/[（(]AI\s*方案未通过校验/)[0];
    const m = rawErr.match(/需人工选择[：:]\s*(.+)$/);
    if (!m) return [];
    return m[1]
      .split('、')
      .map((s) => s.trim())
      .filter(Boolean)
      .map((name) => ({ name, size: null }));
  })();
  const isManualSelectionBlock = Boolean(
    manualCandidates.length > 0 || detail?.error?.includes('无法自动筛选视频'),
  );
  const candidateSig = `${detail?.task_id ?? ''}:${manualCandidates.map((c) => c.name).join('|')}`;
  const [keepSig, setKeepSig] = useState('');
  const [keepFiles, setKeepFiles] = useState<string[]>([]);
  if (candidateSig !== keepSig) {
    setKeepSig(candidateSig);
    setKeepFiles(manualCandidates.length > 0 ? defaultKeepNames(manualCandidates) : []);
  }
  const keepSet = new Set(keepFiles);

  const toggleKeepFile = (name: string) => {
    setKeepFiles((prev) => (prev.includes(name) ? prev.filter((n) => n !== name) : [...prev, name]));
  };

  const selectCandidate = async (movieFile: string) => {
    if (!detail || busy) return;
    setBusy(true);
    setActionError('');
    try {
      if (dirty && can('correct')) {
        const next = await taskApi.correct(detail.task_id, patchPayload());
        loaded.mutate(() => next);
      }
      await taskApi.selectFile(detail.task_id, movieFile);
      toast.success(`已选定「${movieFile}」，正在自动核验并整理入库`);
      void refreshDashboard();
      onChanged?.();
      onClose();
    } catch (err) {
      const msg = errorMessage(err, '选定文件失败');
      setActionError(msg);
      toast.error(msg);
    } finally {
      setBusy(false);
    }
  };

  const submitKeepFiles = async () => {
    if (!detail || busy || keepFiles.length === 0) return;
    setBusy(true);
    setActionError('');
    try {
      if (dirty && can('correct')) {
        const next = await taskApi.correct(detail.task_id, patchPayload());
        loaded.mutate(() => next);
      }
      await taskApi.selectFiles(detail.task_id, keepFiles);
      toast.success(`已选定保留 ${keepFiles.length} 个文件，正在自动核验并整理入库`);
      void refreshDashboard();
      onChanged?.();
      onClose();
    } catch (err) {
      const msg = errorMessage(err, '提交保留文件失败');
      setActionError(msg);
      toast.error(msg);
    } finally {
      setBusy(false);
    }
  };

  // 底部按钮明确主次：每个状态只突出一个主推荐操作
  const primaryAction = can('approve') ? 'approve'
    : (conflict || can('reorganize')) ? 'reorganize'
      : can('accept_partial') ? 'accept_partial'
        : can('reconcile') ? 'reconcile'
          : can('retry') ? 'retry'
            : dirty && can('correct') ? 'correct' : null;

  const epText = episodeLabel(parsed?.season, parsed?.episodes);
  const confScore = meta.confidence?.score;
  const confPct = confScore !== undefined ? Math.round(confScore * 100) : null;
  const searchTitle = (parsed?.title ?? '').trim();
  const rawFields = (parsed?.raw_fields ?? {}) as Record<string, unknown>;
  const originalTitle = typeof rawFields.original_title === 'string' ? rawFields.original_title.trim() : '';
  const canSearchAlt = Boolean(detail && detail.state !== 'done' && searchTitle);
  const cloudRecheck = detail?.cloud_recheck ?? null;
  const [copiedOrig, setCopiedOrig] = useState(false);
  const [splitOpen, setSplitOpen] = useState(false);

  const copyOriginalTitle = () => {
    if (!originalTitle) return;
    copyText(originalTitle).then(() => {
      setCopiedOrig(true);
      toast.success('已复制原片名');
      window.setTimeout(() => setCopiedOrig(false), 1500);
    }).catch(() => toast.error('无法访问剪贴板，请手动复制'));
  };

  const searchAlternative = () => {
    if (!searchTitle) return;
    onClose();
    openSubmitDialog({
      tab: 'search',
      source: 'all',
      query: searchTitle,
      originalTitle: originalTitle || undefined,
      replaceTask: detail ? { taskId: detail.task_id, title: searchTitle } : undefined,
    });
  };

  const secondaryMenu: ActionMenuItem[] = detail
    ? [
        ...(canSearchAlt
          ? [{
              key: 'search_alt',
              label: '换源重搜',
              hint: '按片名重搜其他种子或磁力',
              icon: <Search />,
              disabled: busy,
              onSelect: searchAlternative,
            } satisfies ActionMenuItem]
          : []),
        ...(can('reparse')
          ? [{
              key: 'reparse',
              label: '重新识别',
              hint: '清空识别结果重新解析',
              icon: <RotateCcw />,
              disabled: busy,
              onSelect: () => void run('reparse'),
            } satisfies ActionMenuItem]
          : []),
        ...(can('subscribe')
          ? [{
              key: 'subscribe',
              label: '追剧',
              hint: '加入追剧列表自动跟进新集',
              icon: <BellPlus />,
              disabled: busy,
              onSelect: () => void subscribe(),
            } satisfies ActionMenuItem]
          : []),
        ...(can('dismiss')
          ? [{
              key: 'dismiss',
              label: '忽略',
              icon: <X />,
              destructive: true,
              dividerBefore: true,
              disabled: busy,
              onSelect: () => void run('dismiss'),
            } satisfies ActionMenuItem]
          : []),
        ...(can('reject')
          ? [{
              key: 'reject',
              label: '忽略',
              icon: <X />,
              destructive: true,
              dividerBefore: true,
              disabled: busy,
              onSelect: () => void run('reject'),
            } satisfies ActionMenuItem]
          : []),
        ...(can('abandon')
          ? [{
              key: 'abandon',
              label: '取消任务',
              hint: '取消云下载并清理暂存目录',
              icon: <Trash2 />,
              destructive: true,
              dividerBefore: !can('dismiss') && !can('reject'),
              disabled: busy,
              onSelect: () => void confirmAbandon(parsed?.title, partial).then((ok) => { if (ok) void run('abandon'); }),
            } satisfies ActionMenuItem]
          : []),
        ...(can('ignore_work')
          ? [{
              key: 'ignore_work',
              label: '不再接收',
              hint: '屏蔽整部作品的后续消息',
              icon: <Ban />,
              destructive: true,
              dividerBefore: !can('dismiss') && !can('reject') && !can('abandon'),
              disabled: busy,
              onSelect: () => void ignoreWork(),
            } satisfies ActionMenuItem]
          : []),
      ]
    : [];

  const footer = detail && (detail.actions.length > 0 || canSearchAlt) ? (
    <div className="space-y-2.5">
      {actionError ? (
        <div role="alert" className="flex items-start gap-2 rounded-md border-l-[3px] border-destructive bg-destructive/12 px-3 py-2 text-xs leading-5 text-destructive-ink">
          <CircleAlert className="mt-0.5 size-3.5 shrink-0" />
          <span className="min-w-0 break-words">{actionError}</span>
        </div>
      ) : null}
      <div className="flex items-center justify-between gap-2">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          {can('approve') ? (
            <Button size="sm" disabled={busy} onClick={() => void run('approve')}>
              {busy ? <Loader2 className="animate-spin" /> : <Check />}
              {dirty
                ? '保存并入库'
                : meta.external_library?.upgrade_basis === 'mismatch_reconfirm'
                  ? '确认入库'
                  : meta.external_library?.unavailable
                    ? '仍要入库'
                    : '入库'}
            </Button>
          ) : null}
          {can('reorganize') || conflict ? (
            <Button variant={primaryAction === 'reorganize' ? 'default' : 'outline'} size="sm" disabled={busy} onClick={reorganize}>
              <FolderTree />{conflict ? (dirty ? '保存并处理冲突' : '处理冲突') : dirty ? '保存并整理' : '重新整理'}
            </Button>
          ) : null}
          {can('reconcile') ? (
            <Button variant={primaryAction === 'reconcile' ? 'default' : 'outline'} size="sm" disabled={busy} onClick={() => void run('reconcile')}>
              <ShieldCheck />核验转存
            </Button>
          ) : null}
          {can('accept_partial') ? (
            <Button variant={primaryAction === 'accept_partial' ? 'default' : 'outline'} size="sm" disabled={busy} onClick={() => void run('accept_partial')}>
              <Check />按已到{partial ? ` ${partial.landed} 个` : ''}继续
            </Button>
          ) : null}
          {can('retry') ? (
            <Button variant={primaryAction === 'retry' ? 'default' : 'outline'} size="sm" disabled={busy} onClick={() => void run('retry')} title="从上次失败的步骤继续执行">
              <RefreshCw />重试
            </Button>
          ) : null}
          {can('correct') && (dirty || primaryAction === 'correct') ? (
            <Button variant={primaryAction === 'correct' ? 'default' : 'outline'} size="sm" disabled={busy || !dirty} onClick={() => void saveParsed()}>
              {busy && primaryAction === 'correct' ? <Loader2 className="animate-spin" /> : null}
              保存修改{dirty ? ' *' : ''}
            </Button>
          ) : null}
        </div>
        {secondaryMenu.length ? (
          <ActionMenu
            side="top"
            disabled={busy}
            label="更多操作"
            buttonClassName="size-9 rounded-lg border border-border/80 bg-secondary/50 hover:bg-accent"
            items={secondaryMenu}
          />
        ) : null}
      </div>
    </div>
  ) : null;

  const autoAlias = detail?.state === 'pending_approval' ? detail.auto_dir?.split('/')[0] : detail?.context.save_dir_alias;
  const rating = typeof rawFields.rating === 'number' && rawFields.rating > 0 ? rawFields.rating : null;
  const overview = typeof rawFields.overview === 'string' ? rawFields.overview.trim() : '';
  const metadataSource = typeof rawFields.metadata_source === 'string' ? rawFields.metadata_source.trim() : '';
  const parseCategory = typeof (detail?.context.meta?.parse as Record<string, unknown> | undefined)?.category === 'string'
    ? String((detail?.context.meta?.parse as Record<string, unknown>).category)
    : '';
  const cast = Array.isArray(rawFields.cast)
    ? rawFields.cast.filter((v): v is string => typeof v === 'string' && v.trim().length > 0).slice(0, 6)
    : [];
  const genres = Array.isArray(parsed?.genres)
    ? parsed.genres
      .filter((v): v is string => typeof v === 'string' && v.trim().length > 0)
      .map((g) => g.replace('（剧集）', '').replace('（电影）', '').trim())
    : [];
  const sourceTitle = rawSourceTitle(detail?.context.raw.source);
  const editorExpanded = editing || dirty;
  const capLabel = (cap: string) => {
    if (cap === 'parse_fallback') {
      if (parseCategory === 'unavailable') return '未配置 AI，已用规则识别';
      if (parseCategory) return `AI 识别失败（${parseCategory}），已降级`;
    }
    return CONFIDENCE_CAP_LABELS[cap] ?? cap;
  };

  return (
    <>
    <Sheet
      open={taskId !== null}
      onOpenChange={(open) => { if (!open) requestClose(); }}
      title={detail ? (parsed?.title || '尚未识别片名') : '任务详情'}
      description={detail ? `${friendlySourceName(detail.context.raw.source)} · ${relativeTime(detail.created_at)}` : undefined}
      footer={footer}
      backdrop={detail ? backdrop : null}
    >
      {!detail ? (
        loaded.error ? (
          <ErrorState title="读取任务详情失败" error={loaded.error} onRetry={loaded.reload} retrying={loaded.loading} className="border-none" />
        ) : (
          <div className="space-y-3"><Skeleton className="h-32 w-full rounded-md" /><Skeleton className="h-48 w-full rounded-md" /></div>
        )
      ) : (
        <div className="space-y-5">
          {/* 顶部 35mm 影片档案摘要 */}
          <div className={cn('flex gap-4', backdrop ? 'items-end pt-24' : 'items-start')}>
            <MediaCover
              title={parsed?.title}
              posterPath={parsed?.raw_fields?.poster_path as string | undefined}
              backdropPath={parsed?.raw_fields?.backdrop_path as string | undefined}
              mediaType={parsed?.media_type}
              className="relative w-16 shrink-0 rounded-md shadow-xl ring-1 ring-border sm:w-[76px]"
              quality="w185"
            />
            <div className="relative min-w-0 flex-1 space-y-2">
              <div className="flex flex-wrap items-center gap-2">
                <StatusBadge state={detail.state} />
                {rating ? (
                  <span className="inline-flex items-center gap-0.5 rounded-sm bg-black/75 px-1.5 py-0.5 font-mono text-xs font-bold text-[#e5a93c]">
                    <Star className="size-3 fill-current" />
                    {rating.toFixed(1)}
                  </span>
                ) : null}
                {parsed?.year ? <span className="font-mono text-xs text-muted-foreground">{parsed.year}</span> : null}
                {tmdbid ? <span className="font-mono text-xs text-success-ink">TMDB #{tmdbid}</span> : null}
              </div>

              {originalTitle && originalTitle !== parsed?.title ? (
                <div className="flex items-center gap-1.5 min-w-0">
                  <p className="truncate text-xs text-muted-foreground">{originalTitle}</p>
                  <button
                    type="button"
                    onClick={copyOriginalTitle}
                    aria-label="复制原片名"
                    title="复制原片名"
                    className="press grid size-5 shrink-0 place-items-center rounded text-muted-foreground hover:bg-accent hover:text-foreground"
                  >
                    {copiedOrig ? <Check className="size-3 text-success-ink" /> : <Copy className="size-3" />}
                  </button>
                </div>
              ) : null}

              {/* 35mm 规格栏 */}
              <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 font-mono text-xs text-muted-foreground">
                <span className="font-semibold text-foreground">{mediaTypeLabel(parsed?.media_type)}</span>
                {epText ? <><span className="text-faint">/</span><span className="font-semibold text-primary-ink">{epText}</span></> : null}
                {parsed?.resolution ? <><span className="text-faint">/</span><span>{parsed.resolution}</span></> : null}
                {parsed?.size ? <><span className="text-faint">/</span><span className="tabular-nums">{parsed.size}</span></> : null}
              </div>

              {confPct !== null ? (
                <div className="flex flex-wrap items-center gap-2 font-mono text-xs text-muted-foreground">
                  <span className="inline-flex items-center gap-1.5">
                    <span>推荐度</span>
                    <span className="h-[3px] w-10 overflow-hidden rounded-full bg-muted">
                      <span
                        className={cn('block h-full', (confScore ?? 0) >= 0.8 ? 'bg-success' : (confScore ?? 0) >= 0.5 ? 'bg-primary' : 'bg-destructive')}
                        style={{ width: `${Math.max(confPct, 6)}%` }}
                      />
                    </span>
                    <span className="font-semibold tabular-nums text-foreground">{confPct}%</span>
                  </span>
                  {(meta.confidence?.caps ?? []).map((cap) => (
                    <ToneBadge key={cap} tone="warning">{capLabel(cap)}</ToneBadge>
                  ))}
                </div>
              ) : null}

              <div className="truncate font-mono text-[11.5px] text-faint">
                {detail.context.save_dir_alias ? <>目录「{detail.context.save_dir_alias}」 · </>
                  : detail.auto_dir ? <>自动落盘「{detail.auto_path ?? detail.auto_dir}」 · </> : null}
                <span title={fullTime(detail.updated_at)}>更新于 {relativeTime(detail.updated_at)}</span>
              </div>
            </div>
          </div>

          {/* 剧情简介、类型与主演预览 */}
          {(overview || genres.length > 0 || cast.length > 0) ? (
            <Section
              title="剧情概览"
              badge={metadataSource && metadataSource !== 'TMDB' ? (
                <span className="rounded-full bg-secondary px-2 py-0.5 text-[11px] font-medium text-muted-foreground">
                  资料来源：{metadataSource}
                </span>
              ) : null}
            >
              {(genres.length > 0 || cast.length > 0) ? (
                <div className="flex flex-wrap items-center gap-1.5">
                  {genres.map((genre) => (
                    <span key={genre} className="rounded-md bg-secondary px-2 py-0.5 text-[11.5px] font-medium text-foreground/85">
                      {genre}
                    </span>
                  ))}
                  {cast.length > 0 ? (
                    <span className="text-xs text-muted-foreground">主演：{cast.join(' / ')}</span>
                  ) : null}
                </div>
              ) : null}
              {overview ? (
                <p className="text-[13.5px] leading-6 text-foreground/95">{overview}</p>
              ) : null}
            </Section>
          ) : null}

          {/* 115 云下载 / 转存落盘后台自动蹲守提示（已下完等人工选片时隐藏，避免误导） */}
          {cloudRecheck && !isManualSelectionBlock ? (
            <div className={cn(
              'flex gap-2.5 rounded-md border-l-[3px] px-3.5 py-3 text-sm',
              cloudRecheck.active
                ? 'border-primary bg-primary/10'
                : 'border-warning bg-warning/10',
            )}>
              <Clock className={cn('mt-0.5 size-4 shrink-0', cloudRecheck.active ? 'text-primary-ink' : 'text-warning-ink')} />
              <div className="min-w-0 space-y-1">
                <p className="font-medium leading-6 text-foreground">
                  {cloudRecheck.active
                    ? (cloudRecheck.is_magnet
                        ? '115 磁力云下载后台自动蹲守中，下完自动整理入库'
                        : '115 后台自动核验中，文件到齐后会自动整理入库')
                    : (cloudRecheck.is_magnet
                        ? '已蹲守满 24 小时仍未完成，疑似死种或无速度'
                        : '已自动复查满 24 小时仍未到齐，已停止自动复查')}
                </p>
                <p className="text-xs leading-5 text-muted-foreground">
                  {cloudRecheck.active
                    ? `已自动复查 ${cloudRecheck.count} 次${cloudRecheck.next_at ? ` · 下次复查 ${relativeTime(cloudRecheck.next_at)}` : ''}。你无需守着；如果不想等，可直接点下方「换源重搜」挑其他版本，或点「取消任务」。`
                    : '建议点下方「换源重搜」挑其他资源，或点「取消任务」清理暂存目录。'}
                </p>
              </div>
            </div>
          ) : null}

          {/* 异常与待人工诊断块：电影多选卡片有专属引导时隐藏；剧集多文件时保留真实原因便于勾选判断 */}
          {(detail.error || organizeError || detail.explanation) && (manualCandidates.length === 0 || !isMovie) ? (
            <div className="flex gap-2.5 rounded-md border-l-[3px] border-destructive bg-destructive/10 px-3.5 py-3 text-sm">
              <AlertTriangle className="mt-0.5 size-4 shrink-0 text-destructive-ink" />
              <div className="min-w-0 space-y-1.5">
                <p className="break-words leading-6 text-foreground/95">{detail.explanation?.text ?? (organizeError || detail.error)}</p>
                {detail.explanation ? <p className="text-xs font-semibold text-destructive-ink">建议：{detail.explanation.label}</p> : null}
                {detail.explanation && (organizeError || detail.error) ? (
                  <p className="break-words font-mono text-xs text-muted-foreground">原始错误：{organizeError || detail.error}</p>
                ) : null}
                {can('correct') && !isMovie && String(organizeError || detail.error || detail.explanation?.text || '').includes('无法从文件名识别集号') ? (
                  <div className="flex flex-wrap items-center gap-2 pt-1">
                    <span className="text-xs text-foreground/85">若下载的实际是电影（无集号），请先将类型改为电影并修正片名：</span>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      className="h-7 border-primary/50 bg-background/80 px-2.5 text-xs text-foreground hover:bg-primary/15"
                      onClick={() => {
                        updateDraft({ media_type: 'movie', season: null, episodes: [] });
                        setEpisodesText('');
                        setEditing(true);
                        requestAnimationFrame(() => editSectionRef.current?.scrollIntoView({ behavior: 'smooth', block: 'center' }));
                      }}
                    >
                      <Pencil className="size-3" />
                      切换为电影并去修正
                    </Button>
                  </div>
                ) : null}
              </div>
            </div>
          ) : null}

          {/* 拆包子任务：已选定单文件，不再拆包；失败时直接重试该文件 */}
          {splitChild ? (
            <div className="flex flex-wrap items-center justify-between gap-2.5 rounded-xl border border-primary/40 bg-primary/8 px-3.5 py-3">
              <div className="min-w-0 flex-1 space-y-0.5">
                <p className="text-[13px] font-semibold text-foreground">
                  拆包子任务 · 已选文件
                  {splitChild.fileName ? (
                    <span className="ml-1 break-all font-mono text-xs font-medium">{splitChild.fileName}</span>
                  ) : splitChild.fileId ? (
                    <span className="ml-1 font-mono text-xs font-medium">ID {splitChild.fileId}</span>
                  ) : null}
                </p>
                <p className="text-xs text-muted-foreground">
                  该任务只转存上面这一个文件，不再按整包拆分；失败后点重试会继续处理这个文件。
                </p>
              </div>
              {can('retry') ? (
                <Button type="button" size="sm" disabled={busy} onClick={() => void run('retry')} className="shrink-0">
                  {busy ? <Loader2 className="animate-spin" /> : <RefreshCw />}
                  重试
                </Button>
              ) : null}
            </div>
          ) : null}

          {/* 多个正片候选：电影支持合集拆分或单选，剧集/动漫支持勾选多集正片原地入库 */}
          {!splitChild && manualCandidates.length > 0 ? (
            isMovie ? (
              <div className="rounded-xl border border-primary/40 bg-primary/8 p-3.5 space-y-3">
                <div className="space-y-0.5">
                  <p className="text-[13px] font-semibold text-foreground">
                    {isShareCollection ? '115 分享包含多部电影 · 请选择处理方式' : '115 已下载完成 · 请选择处理方式'}
                  </p>
                  <p className="text-xs text-muted-foreground">
                    {manualCandidates.length >= 2
                      ? (isShareCollection
                        ? '如果是多部电影合集，推荐点「按多部电影拆分入库」勾选需要的影片按部转存；若只需其中一部，点下方单条「选这个」即可。'
                        : '如果是多部电影合集，推荐直接拆分入库（零重下）；若只是同一部电影的多个版本，点下方单条「选这个」即可。')
                      : '点击下方文件，后台会立刻按你选的版本完成核验并整理入库（推荐优先选 `.mkv`）。'}
                  </p>
                </div>
                {manualCandidates.length >= 2 ? (
                  <div className="flex flex-wrap items-center justify-between gap-2.5 rounded-lg border border-primary/45 bg-card/90 px-3 py-2.5">
                    <div className="min-w-0 flex-1 space-y-0.5">
                      <p className="text-xs font-semibold text-foreground">
                        这是多部电影合集？（已检出 {manualCandidates.length} 个候选）
                      </p>
                      <p className="text-[11px] text-muted-foreground">
                        {isShareCollection
                          ? '实时列出分享内全部电影并匹配 TMDB 规范名，勾选需要的按部单独转存整理'
                          : '逐一识别每部电影的 TMDB 规范名并原地分目录整理，已下载文件不用重下'}
                      </p>
                    </div>
                    <Button
                      type="button"
                      size="sm"
                      disabled={busy}
                      onClick={() => setSplitOpen(true)}
                      className="shrink-0"
                    >
                      <Layers className="size-3.5" />
                      按多部电影拆分入库
                    </Button>
                  </div>
                ) : null}
                <div className="space-y-1.5">
                  {manualCandidates.map((cand) => {
                    const ext = cand.name.includes('.') ? cand.name.split('.').pop()?.toUpperCase() : '';
                    const sizeGb = typeof cand.size === 'number' && cand.size > 0
                      ? `${(cand.size / (1024 ** 3)).toFixed(2)} GB`
                      : null;
                    return (
                      <button
                        key={cand.name}
                        type="button"
                        disabled={busy}
                        onClick={() => void selectCandidate(cand.name)}
                        className="press flex w-full items-center justify-between gap-2.5 rounded-lg border border-border/80 bg-card px-3 py-2.5 text-left transition-colors hover:border-primary/60 hover:bg-primary/10 disabled:opacity-60"
                      >
                        <div className="min-w-0 flex-1">
                          <p className="break-all font-mono text-xs leading-5 text-foreground">{cand.name}</p>
                          <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground">
                            {ext ? <span className="rounded bg-secondary px-1.5 py-0.5 font-medium text-foreground">{ext}</span> : null}
                            {sizeGb ? <span className="tabular-nums">{sizeGb}</span> : null}
                          </div>
                        </div>
                        <span className="shrink-0 rounded-md bg-primary px-2.5 py-1 text-xs font-semibold text-primary-foreground">
                          选这个
                        </span>
                      </button>
                    );
                  })}
                </div>
              </div>
            ) : (
              <div className="rounded-xl border border-primary/40 bg-primary/8 p-3.5 space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="space-y-0.5">
                    <p className="text-[13px] font-semibold text-foreground">115 已下载完成 · 勾选要保留入库的剧集文件</p>
                    <p className="text-xs text-muted-foreground">
                      已自动预选每集最大正片并跳过速看/花絮类衍生文件；未勾选的不会入库。
                    </p>
                  </div>
                </div>
                <div className="space-y-1.5">
                  {manualCandidates.map((cand) => {
                    const checked = keepSet.has(cand.name);
                    const ext = cand.name.includes('.') ? cand.name.split('.').pop()?.toUpperCase() : '';
                    const sizeGb = typeof cand.size === 'number' && cand.size > 0
                      ? `${(cand.size / (1024 ** 3)).toFixed(2)} GB`
                      : null;
                    const epTag = candidateEpisodeTag(cand.name);
                    const looksExtra = EXTRA_HINT_RE.test(cand.name);
                    return (
                      <button
                        key={cand.name}
                        type="button"
                        disabled={busy}
                        onClick={() => toggleKeepFile(cand.name)}
                        className={cn(
                          'press flex w-full items-start gap-2.5 rounded-lg border px-3 py-2.5 text-left transition-colors disabled:opacity-60',
                          checked
                            ? 'border-primary/60 bg-card'
                            : 'border-border/70 bg-card/50 opacity-75 hover:opacity-100',
                        )}
                      >
                        {checked
                          ? <CheckSquare className="mt-0.5 size-4 shrink-0 text-primary-ink" />
                          : <Square className="mt-0.5 size-4 shrink-0 text-faint" />}
                        <div className="min-w-0 flex-1">
                          <p className="break-all font-mono text-xs leading-5 text-foreground">{cand.name}</p>
                          <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground">
                            {epTag ? <span className="rounded bg-primary/15 px-1.5 py-0.5 font-mono font-semibold text-primary-ink">{epTag}</span> : null}
                            {looksExtra ? <span className="rounded bg-muted px-1.5 py-0.5 text-faint">疑似衍生</span> : null}
                            {ext ? <span className="rounded bg-secondary px-1.5 py-0.5 font-medium text-foreground">{ext}</span> : null}
                            {sizeGb ? <span className="tabular-nums">{sizeGb}</span> : null}
                          </div>
                        </div>
                      </button>
                    );
                  })}
                </div>
                <div className="flex items-center justify-between gap-2 pt-0.5">
                  <span className="text-xs text-muted-foreground">
                    已选 {keepFiles.length} / {manualCandidates.length} 个文件
                  </span>
                  <Button
                    type="button"
                    size="sm"
                    disabled={busy || keepFiles.length === 0}
                    onClick={() => void submitKeepFiles()}
                  >
                    {busy ? <Loader2 className="animate-spin" /> : <Check />}
                    保留已选（{keepFiles.length}）并入库
                  </Button>
                </div>
              </div>
            )
          ) : null}

          {conflict ? (
            <Section title="库里已有同一份资源">
              <OrganizeConflict conflict={conflict} />
              <p className="text-xs leading-5 text-muted-foreground">点击下方「处理冲突」选择保留哪一份，被替换文件会移入 115 回收站。</p>
              <ConflictDialog
                conflict={conflict}
                open={choosing}
                onOpenChange={setChoosing}
                canReplan={can('reorganize')}
                isMultiEpisode={
                  (Array.isArray((meta.storage as { landed?: unknown[] } | undefined)?.landed)
                    && ((meta.storage as { landed?: unknown[] }).landed?.length ?? 0) > 1)
                  || (parsed?.episodes?.length ?? 0) > 1
                }
                siblingConflictCount={detail.sibling_conflict_count ?? 0}
                onChoose={(choice, opts) => void (choice ? run('resolve_conflict', choice, opts) : run('reorganize'))}
              />
            </Section>
          ) : null}

          {needDirs && dirs?.dirs.length && !conflict ? (
            <Section title="115 保存目录">
              <Select
                value={targetDir}
                onValueChange={setTargetDir}
                className="font-mono text-xs"
                options={dirs.dirs.map((d) => ({ value: d, label: dirs.paths[d] ? `${d}（${dirs.paths[d]}）` : d }))}
                placeholder={detail.state === 'pending_approval' ? `自动 · ${detail.auto_path ?? detail.auto_dir ?? '按分类'}`
                  : `保持当前目录「${detail.context.save_dir_alias ?? '默认'}」`}
                fallback={detail.state === 'pending_approval'
                  ? { value: autoAlias ?? '', label: `${detail.auto_path ?? detail.auto_dir} · 自动` }
                  : { value: autoAlias ?? '', note: '当前' }}
              />
              {targetDir && targetDir !== autoAlias ? (
                <p className="mt-1.5 text-xs text-muted-foreground">直接存入「{dirs.paths[targetDir] ?? targetDir}」，不再套用分类子目录。</p>
              ) : null}
            </Section>
          ) : null}

          {can('correct') ? (
            <section ref={editSectionRef} className="space-y-3 border-t border-border/75 pt-4">
              <button
                type="button"
                onClick={() => setEditing((v) => !v)}
                className="flex w-full items-center justify-between gap-2 rounded-lg bg-secondary/50 px-3 py-2.5 text-left transition-colors hover:bg-secondary/80"
              >
                <span className="flex items-center gap-2 text-[13px] font-semibold text-foreground">
                  <Pencil className="size-3.5 text-primary-ink" />
                  <span>修正识别信息</span>
                  {dirty ? <ToneBadge tone="primary" dot={false}>有未保存修改</ToneBadge> : null}
                </span>
                <ChevronDown className={cn('size-4 text-muted-foreground transition-transform duration-200', editorExpanded && 'rotate-180')} />
              </button>
              {editorExpanded ? (
                <div className="grid grid-cols-2 gap-3 pt-1">
                  <Field label="片名" className="col-span-2">
                    <Input value={String(draft.title ?? '')} onChange={(e) => updateDraft({ title: e.target.value })} />
                  </Field>
                  <Field label="类型">
                    <Select
                      value={String(draft.media_type ?? '')}
                      onValueChange={(v) => {
                        const nextType = v || null;
                        if (nextType === 'movie') {
                          updateDraft({ media_type: 'movie', season: null, episodes: [] });
                          setEpisodesText('');
                        } else {
                          updateDraft({ media_type: nextType });
                        }
                      }}
                      placeholder="未识别"
                      options={MEDIA_TYPES}
                    />
                  </Field>
                  <Field label="年份">
                    <Input
                      inputMode="numeric"
                      className="font-mono"
                      value={String(draft.year ?? '')}
                      onChange={(e) => updateDraft({ year: Number(e.target.value) || null })}
                    />
                  </Field>
                  {!isMovie ? (
                    <Field label="季">
                      <Input
                        inputMode="numeric"
                        className="font-mono"
                        value={String(draft.season ?? '')}
                        onChange={(e) => {
                          const value = e.target.value.trim();
                          if (value === '' || /^\d+$/.test(value)) updateDraft({ season: value === '' ? null : Number(value) });
                        }}
                      />
                    </Field>
                  ) : null}
                  <Field label="清晰度" className={isMovie ? 'col-span-2' : undefined}>
                    <Input className="font-mono" value={String(draft.resolution ?? '')} onChange={(e) => updateDraft({ resolution: e.target.value })} />
                  </Field>
                  {!isMovie ? (
                    <Field label="集号（逗号分隔）" className="col-span-2">
                      <Input className="font-mono" value={episodesText} onChange={(e) => { setActionError(''); setEpisodesText(e.target.value); }} />
                    </Field>
                  ) : null}
                  <Field label="判断理由" className="col-span-2">
                    <Textarea
                      value={String(draft.reason ?? '')}
                      onChange={(e) => updateDraft({ reason: e.target.value })}
                      placeholder="可选：补充说明或判断依据"
                      className="min-h-10 resize-y"
                    />
                  </Field>
                </div>
              ) : null}
            </section>
          ) : parsed?.reason ? (
            <Section title="识别说明">
              <p className="text-sm leading-6 text-muted-foreground">{parsed.reason}</p>
            </Section>
          ) : null}

          {plan.length ? (
            <Section title="整理结果" icon={FolderTree}>
              <ul className="space-y-1 rounded-md bg-muted/75 p-3 font-mono text-xs leading-5">
                {plan.map((item) => (
                  <li key={`${item.target_dir}/${item.target_name}`} className="break-all">
                    <span className="text-faint">{item.target_dir}/</span>
                    <span className="text-foreground">{item.target_name}</span>
                  </li>
                ))}
              </ul>
            </Section>
          ) : null}

          <section className="space-y-3 border-t border-border/75 pt-4">
            <button
              type="button"
              onClick={() => setShowRaw((v) => !v)}
              className="flex w-full items-center justify-between gap-2 rounded-lg bg-secondary/35 px-3 py-2 text-left text-xs font-medium text-muted-foreground transition-colors hover:bg-secondary/65 hover:text-foreground"
            >
              <span>{sourceTitle}与处理过程</span>
              <ChevronDown className={cn('size-4 transition-transform duration-200', showRaw && 'rotate-180')} />
            </button>
            {showRaw ? (
              <div className="space-y-4 pt-1">
                <div className="space-y-2">
                  <h4 className="text-xs font-semibold text-foreground">{sourceTitle}</h4>
                  <div className="max-h-56 overflow-y-auto whitespace-pre-wrap break-words rounded-md bg-muted/75 p-3 font-mono text-xs leading-6 text-muted-foreground">
                    {detail.context.raw.text || '（空内容）'}
                  </div>
                </div>
                <div className="space-y-2">
                  <h4 className="text-xs font-semibold text-foreground">处理过程</h4>
                  <ol className="relative ml-1.5 border-l border-border pl-4">
                    {detail.context.trail.length ? detail.context.trail.map((line, index) => (
                      <li key={`${index}-${line}`} className="relative pb-2.5 font-mono text-xs leading-5 text-muted-foreground last:pb-0">
                        <span className={cn(
                          'absolute -left-[21px] top-1.5 size-2 rounded-full ring-2 ring-popover',
                          index === detail.context.trail.length - 1 ? 'bg-primary' : 'bg-success/75',
                        )} />
                        {line}
                      </li>
                    )) : <li className="text-xs text-muted-foreground">暂无处理记录</li>}
                  </ol>
                </div>
              </div>
            ) : null}
          </section>
        </div>
      )}
    </Sheet>
    <CollectionSplitSheet
      open={splitOpen && Boolean(detail) && !splitChild}
      taskId={detail?.task_id ?? null}
      parentTitle={parsed?.title ?? undefined}
      isShare={isShareCollection}
      onClose={() => setSplitOpen(false)}
      onCompleted={() => {
        setSplitOpen(false);
        onChanged?.();
        onClose();
      }}
    />
    </>
  );
}
