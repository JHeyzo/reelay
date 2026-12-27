import { AlertTriangle, ChevronDown, ChevronUp, Loader2, RefreshCw, ShieldAlert } from 'lucide-react';
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { toast } from 'sonner';
import { subscriptionApi } from '@/api/subscriptions';
import { Button } from '@/components/ui/button';
import { refreshDashboard } from '@/hooks/useDashboard';
import { compactEpisodes } from '@/lib/format';
import type { IDashboard } from '@/lib/types';
import { errorMessage } from '@/lib/utils';

const STUCK_KIND_LABEL: Record<string, string> = {
  magnet_stalled: '磁力僵死',
  magnet_waiting: '磁力下载中',
  organize_conflict: '整理冲突',
  manual_selection: '待人工选片',
  need_manual: '待人工核验',
};

function formatMins(mins: number): string {
  if (mins >= 120) return `${Math.floor(mins / 60)} 小时 ${mins % 60} 分`;
  if (mins >= 60) return `1 小时 ${mins - 60} 分`;
  return `${Math.max(1, mins)} 分钟`;
}

/** 全局卡点与落地告警条：当存在 need_manual 卡住任务或 115 已入库但 Jellyfin 超时未见条目时在顶部醒目提醒。 */
export function PipelineAlertStrip({ dashboard }: { dashboard: IDashboard | null }) {
  const [expanded, setExpanded] = useState(false);
  const [triggering, setTriggering] = useState(false);
  const [verifying, setVerifying] = useState(false);

  const stuck = dashboard?.stuck_manual;
  const stuckTotal = stuck?.total ?? 0;
  const landing = dashboard?.landing_alerts ?? [];

  if (stuckTotal === 0 && landing.length === 0) return null;

  const triggerSync = async () => {
    setTriggering(true);
    try {
      const res = await subscriptionApi.triggerDownstream({ moviepilot: true, jellyfin: true, delay_jellyfin_sec: 0 });
      const parts: string[] = [];
      if (res.moviepilot) {
        parts.push(res.moviepilot.ok ? '已触发 MoviePilot STRM 同步' : `MP 失败：${res.moviepilot.error}`);
      }
      if (res.jellyfin) {
        parts.push(res.jellyfin.ok ? '已触发 Jellyfin 扫库' : `Jellyfin 失败：${res.jellyfin.error}`);
      }
      if (res.ok) toast.success(parts.join('，') || '已触发刷新');
      else toast.error(parts.join('；') || '刷新触发失败');
      void refreshDashboard();
    } catch (err) {
      toast.error(errorMessage(err, '触发同步失败'));
    } finally {
      setTriggering(false);
    }
  };

  const reverify = async () => {
    setVerifying(true);
    try {
      const res = await subscriptionApi.verifyLanding();
      if (res.missing.length === 0) {
        toast.success('重新核验通过：近期入库均已在 Jellyfin 中可见');
      } else {
        toast.warning(`仍有 ${res.missing.length} 项未在 Jellyfin 中出现`);
      }
      void refreshDashboard();
    } catch (err) {
      toast.error(errorMessage(err, '重新核验失败'));
    } finally {
      setVerifying(false);
    }
  };

  return (
    <div className="mx-auto w-full max-w-[1440px] px-4 pt-3 sm:px-6 lg:px-8">
      <div
        role="alert"
        className="rounded-lg border border-destructive/35 bg-destructive/10 px-3.5 py-2.5 text-xs text-foreground shadow-sm"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
            {stuckTotal > 0 ? (
              <span className="inline-flex items-center gap-1.5 font-semibold text-destructive-ink">
                <AlertTriangle className="size-3.5 shrink-0" />
                <span>
                  {stuckTotal} 条任务卡在待人工
                  {stuck?.magnet_stalled ? `（含 ${stuck.magnet_stalled} 条磁力僵死）` : ''}
                  {stuck?.oldest_min ? ` · 最久已卡 ${formatMins(stuck.oldest_min)}` : ''}
                </span>
              </span>
            ) : null}

            {landing.length > 0 ? (
              <span className="inline-flex items-center gap-1.5 font-semibold text-destructive-ink">
                <ShieldAlert className="size-3.5 shrink-0" />
                <span>
                  {landing.length} 项 115 已入库但 Jellyfin 未见（最久 {formatMins(landing[0].elapsed_min)}）
                </span>
              </span>
            ) : null}
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            {stuckTotal > 0 ? (
              <Link
                to="/tasks?state=need_manual"
                className="press inline-flex h-7 items-center rounded-md border border-destructive/40 bg-card/85 px-2.5 text-xs font-medium text-destructive-ink hover:bg-destructive/15"
              >
                去处理待人工
              </Link>
            ) : null}
            {landing.length > 0 ? (
              <>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  className="h-7 border-destructive/40 bg-card/85 px-2.5 text-xs text-destructive-ink hover:bg-destructive/15"
                  disabled={triggering}
                  onClick={() => void triggerSync()}
                >
                  {triggering ? <Loader2 className="size-3 animate-spin" /> : <RefreshCw className="size-3" />}
                  一键刷新 MP + Jellyfin
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  className="h-7 px-2 text-xs text-muted-foreground hover:text-foreground"
                  disabled={verifying}
                  onClick={() => void reverify()}
                >
                  {verifying ? <Loader2 className="size-3 animate-spin" /> : null}
                  重新核验
                </Button>
              </>
            ) : null}
            <button
              type="button"
              onClick={() => setExpanded((v) => !v)}
              className="press inline-flex h-7 items-center gap-1 rounded-md px-2 text-xs text-muted-foreground hover:bg-accent/60 hover:text-foreground"
            >
              {expanded ? <ChevronUp className="size-3.5" /> : <ChevronDown className="size-3.5" />}
              <span>{expanded ? '收起' : '明细'}</span>
            </button>
          </div>
        </div>

        {expanded ? (
          <div className="mt-2.5 grid gap-2.5 border-t border-destructive/20 pt-2.5 md:grid-cols-2">
            {stuckTotal > 0 && stuck?.items?.length ? (
              <div className="space-y-1">
                <div className="text-[11px] font-semibold text-muted-foreground">待人工 / 卡住任务</div>
                {stuck.items.slice(0, 6).map((it) => (
                  <div key={it.task_id} className="flex items-center justify-between gap-2 rounded bg-card/70 px-2.5 py-1.5">
                    <div className="min-w-0 truncate">
                      <span className="font-medium text-foreground">{it.title}</span>
                      {it.episodes.length ? (
                        <span className="ml-1.5 font-mono text-[11px] text-muted-foreground">
                          {it.season ? `S${String(it.season).padStart(2, '0')} ` : ''}{compactEpisodes(it.episodes)}
                        </span>
                      ) : null}
                      <span className="ml-1.5 rounded bg-destructive/15 px-1 py-0.5 text-[10px] font-medium text-destructive-ink">
                        {STUCK_KIND_LABEL[it.kind] ?? '待人工'}
                      </span>
                    </div>
                    <span className="shrink-0 font-mono text-[11px] text-faint">已卡 {formatMins(it.stuck_min)}</span>
                  </div>
                ))}
              </div>
            ) : null}

            {landing.length > 0 ? (
              <div className="space-y-1">
                <div className="text-[11px] font-semibold text-muted-foreground">115 已入库但 Jellyfin 未见（按 TMDB ID 精准核验）</div>
                {landing.slice(0, 6).map((item) => (
                  <div key={item.task_id} className="flex items-center justify-between gap-2 rounded bg-card/70 px-2.5 py-1.5">
                    <div className="min-w-0 truncate">
                      <span className="font-medium text-foreground">{item.title}</span>
                      {item.media_type === 'tv' && item.missing_episodes.length ? (
                        <span className="ml-1.5 font-mono text-[11px] text-destructive-ink">
                          {item.season ? `S${String(item.season).padStart(2, '0')} ` : ''}缺 {compactEpisodes(item.missing_episodes)}
                        </span>
                      ) : (
                        <span className="ml-1.5 font-mono text-[11px] text-destructive-ink">电影未扫入</span>
                      )}
                    </div>
                    <span className="shrink-0 font-mono text-[11px] text-faint">已过 {formatMins(item.elapsed_min)}</span>
                  </div>
                ))}
              </div>
            ) : null}
          </div>
        ) : null}
      </div>
    </div>
  );
}
