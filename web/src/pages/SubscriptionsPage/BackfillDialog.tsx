import { CheckCircle2, Download, Loader2, Sparkles } from 'lucide-react';
import { useEffect, useState } from 'react';
import { toast } from 'sonner';
import {
  subscriptionApi,
  type IBackfillPreviewResp,
  type IBackfillRunResp,
  type ISubscription,
} from '@/api/subscriptions';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { compactEpisodes } from '@/lib/format';
import { cn, errorMessage } from '@/lib/utils';

/** 追剧一键补齐已播缺集弹窗：实时核对 TMDB 已播缺集，支持勾选要补的集号后多源择优提交。 */
export function BackfillDialog({
  subscription,
  open,
  onOpenChange,
  onSubmitted,
}: {
  subscription: ISubscription | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSubmitted: () => void;
}) {
  const subId = subscription?.id ?? null;
  const [preview, setPreview] = useState<IBackfillPreviewResp | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [selected, setSelected] = useState<number[]>([]);
  const [submitting, setSubmitting] = useState(false);
  const [result, setResult] = useState<IBackfillRunResp | null>(null);

  const loading = open && subId !== null && preview?.subscription_id !== subId && loadError === null;

  useEffect(() => {
    if (!open || subId === null) return;
    let active = true;
    subscriptionApi.backfillPreview(subId).then(
      (res) => {
        if (!active) return;
        setPreview(res);
        setSelected(res.missing);
        setLoadError(null);
        setResult(null);
      },
      (err) => {
        if (!active) return;
        setPreview(null);
        setLoadError(errorMessage(err, '获取已播缺集失败'));
      },
    );
    return () => { active = false; };
  }, [open, subId]);

  const toggleEp = (ep: number) => {
    setSelected((prev) => (prev.includes(ep) ? prev.filter((x) => x !== ep) : [...prev, ep].sort((a, b) => a - b)));
  };

  const handleOpenChange = (next: boolean) => {
    if (!next) {
      setResult(null);
      setLoadError(null);
    }
    onOpenChange(next);
  };

  const runBackfill = async () => {
    if (!subscription || selected.length === 0) return;
    setSubmitting(true);
    try {
      const res = await subscriptionApi.backfillRun(subscription.id, {
        episodes: selected,
        source: 'all',
        probe_trackers: true,
      });
      setResult(res);
      if (res.submitted_episodes.length > 0) {
        toast.success(res.note);
        onSubmitted();
      } else {
        toast.warning(res.note);
      }
    } catch (err) {
      toast.error(errorMessage(err, '一键补齐失败'));
    } finally {
      setSubmitting(false);
    }
  };

  const missing = preview?.missing ?? [];

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Sparkles className="size-4 text-primary-ink" />
            <span>
              一键补齐已播缺集
              {subscription ? ` · 《${subscription.title}》S${String(subscription.season).padStart(2, '0')}` : ''}
            </span>
          </DialogTitle>
          <DialogDescription>
            只搜已播出且库里没有的集数（自动跳过已入库集），多源按画质/中字偏好与 Tracker 活种择优；缺集较多时优先整季包，缺 1–2 集且只有多集包时也会选用多集包、只转存缺集。
          </DialogDescription>
        </DialogHeader>

        {loading ? (
          <div className="flex items-center justify-center gap-2 py-8 text-sm text-muted-foreground">
            <Loader2 className="size-4 animate-spin" />
            <span>正在核对 TMDB 已播进度与当前库存…</span>
          </div>
        ) : loadError ? (
          <div className="rounded-lg border border-destructive/30 bg-destructive/10 p-3 text-sm text-destructive-ink">
            {loadError}
          </div>
        ) : result ? (
          <div className="space-y-3 py-1 text-sm">
            <div className="flex items-start gap-2 rounded-lg border border-border/80 bg-secondary/40 p-3">
              <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-success-ink" />
              <div className="min-w-0 space-y-1">
                <p className="font-medium text-foreground">{result.note}</p>
                {result.submitted_episodes.length ? (
                  <p className="font-mono text-xs text-success-ink">
                    已提交：{compactEpisodes(result.submitted_episodes)}（共 {result.tasks.length} 个任务）
                  </p>
                ) : null}
                {result.unmatched_episodes.length ? (
                  <p className="font-mono text-xs text-warning-ink">
                    暂未找到：{compactEpisodes(result.unmatched_episodes)}
                  </p>
                ) : null}
              </div>
            </div>
            {result.tasks.length ? (
              <div className="space-y-1.5">
                <p className="text-xs font-medium text-muted-foreground">将用以下资源补集：</p>
                {result.tasks.map((task, idx) => (
                  <div
                    key={task.task_id ?? `${task.source}-${idx}`}
                    className="space-y-1 rounded-lg border border-border/75 bg-background/60 px-3 py-2"
                  >
                    {(task.names?.length ? task.names : [`${task.source} 资源（${task.items} 条）`]).map((name) => (
                      <p key={name} className="break-all font-mono text-xs leading-5 text-foreground">{name}</p>
                    ))}
                    <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                      <span className="rounded bg-primary/15 px-1.5 py-0.5 font-mono font-medium text-primary-ink">
                        补 {compactEpisodes(task.episodes)}
                      </span>
                      {task.is_pack ? (
                        <span className="rounded bg-secondary px-1.5 py-0.5 font-medium text-foreground/85">
                          多集包 · 只转存缺集
                        </span>
                      ) : null}
                      {task.presumed_coverage ? (
                        <span className="rounded bg-warn/15 px-1.5 py-0.5 font-medium text-warn-ink">
                          全集包 · 推测覆盖
                        </span>
                      ) : null}
                      <span className="text-muted-foreground">来源 {task.source}</span>
                    </div>
                  </div>
                ))}
              </div>
            ) : null}
            {result.errors?.length ? (
              <div className="space-y-1 rounded-lg border border-destructive/30 bg-destructive/10 p-3 text-xs text-destructive-ink">
                {result.errors.map((err) => (
                  <p key={err} className="break-words">{err}</p>
                ))}
              </div>
            ) : null}
          </div>
        ) : preview ? (
          <div className="space-y-4 py-1 text-sm">
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1 rounded-lg bg-secondary/45 px-3 py-2 font-mono text-xs text-muted-foreground">
              <span>已入库 <b className="text-foreground">{preview.have.length}</b> 集</span>
              {preview.aired ? <span>TMDB 已播 <b className="text-foreground">{preview.aired}</b> 集</span> : null}
              <span>缺 <b className="text-destructive-ink">{missing.length}</b> 集</span>
            </div>

            {missing.length === 0 ? (
              <p className="py-4 text-center text-sm text-muted-foreground">
                当前所有已播出集数均已入库，无需补齐。
              </p>
            ) : (
              <div className="space-y-2">
                <div className="flex items-center justify-between text-xs">
                  <span className="font-medium text-foreground">选择要补齐的集号（已选 {selected.length} / {missing.length}）</span>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => setSelected(missing)}
                      className="text-primary-ink hover:underline"
                    >
                      全选
                    </button>
                    <button
                      type="button"
                      onClick={() => setSelected([])}
                      className="text-muted-foreground hover:text-foreground"
                    >
                      清空
                    </button>
                  </div>
                </div>
                <div className="flex max-h-44 flex-wrap gap-1.5 overflow-y-auto rounded-lg border border-border/75 bg-background/60 p-2.5">
                  {missing.map((ep) => {
                    const checked = selected.includes(ep);
                    return (
                      <button
                        key={ep}
                        type="button"
                        onClick={() => toggleEp(ep)}
                        className={cn(
                          'press rounded-md px-2.5 py-1 font-mono text-xs font-medium transition-colors',
                          checked
                            ? 'bg-primary text-primary-foreground shadow-sm'
                            : 'border border-border/80 bg-card text-muted-foreground hover:text-foreground',
                        )}
                      >
                        E{String(ep).padStart(2, '0')}
                      </button>
                    );
                  })}
                </div>
              </div>
            )}

            <div className="text-xs text-muted-foreground">
              可用搜索源：
              {preview.sources.length
                ? preview.sources.map((s) => s.label).join('、')
                : <span className="text-destructive-ink">暂无可用搜索源（请先在「设置 → 网页资源站」中启用支持搜索的站点或导入外部插件）</span>}
            </div>
          </div>
        ) : null}

        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => handleOpenChange(false)}>
            {result ? '完成' : '取消'}
          </Button>
          {!result && missing.length > 0 ? (
            <Button
              type="button"
              disabled={submitting || selected.length === 0 || !(preview?.sources?.length)}
              onClick={() => void runBackfill()}
            >
              {submitting ? <Loader2 className="animate-spin" /> : <Download />}
              <span>{submitting ? '搜索并择优提交中…' : `确认补齐（${selected.length} 集）`}</span>
            </Button>
          ) : null}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
