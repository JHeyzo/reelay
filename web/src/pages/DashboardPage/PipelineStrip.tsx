/** 首页顶部紧凑 3 节点自动化流水线状态条：一眼看清「找资源 → 识别优选 → 转存整理」全链路健康度，点节点直达对应设置。 */
import { ArrowRight, ChevronDown, ChevronUp, HardDrive, Radio, Sparkles } from 'lucide-react';
import { useState } from 'react';
import { Link } from 'react-router-dom';
import type { IConnection, IDashboard } from '@/lib/types';
import { cn } from '@/lib/utils';

const COLLAPSED_KEY = 'reelay-pipeline-strip-collapsed';

function readCollapsed(): boolean {
  try {
    return localStorage.getItem(COLLAPSED_KEY) === '1';
  } catch {
    return false;
  }
}

function storeCollapsed(v: boolean) {
  try {
    localStorage.setItem(COLLAPSED_KEY, v ? '1' : '0');
  } catch {
    // 忽略无痕模式存储失败
  }
}

type Tone = 'ok' | 'warn' | 'off';

function connTone(c?: IConnection): Tone {
  if (!c) return 'off';
  if (c.status === 'connected' || c.status === 'ok') return 'ok';
  if (c.status === 'expired' || c.status === 'error' || c.status === 'disconnected' || c.status === 'stale') return 'warn';
  if (c.configured) return 'warn';
  return 'off';
}

function Pill({ label, tone }: { label: string; tone: Tone }) {
  return (
    <span className={cn(
      'inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium leading-4',
      tone === 'ok'
        ? 'bg-success/14 text-success-ink'
        : tone === 'warn'
          ? 'bg-warning/16 text-warning-ink'
          : 'bg-muted text-muted-foreground',
    )}>
      <span className={cn(
        'size-1.5 rounded-full',
        tone === 'ok' ? 'bg-success' : tone === 'warn' ? 'bg-warning' : 'bg-muted-foreground/50',
      )} />
      {label}
    </span>
  );
}

export function PipelineStrip({ dashboard }: { dashboard: IDashboard | null }) {
  const [collapsed, setCollapsed] = useState(readCollapsed);
  if (!dashboard) return null;

  const conns = dashboard.connections ?? {};
  const tg = conns.telegram;
  const bt = conns.web_sources;
  const yy = conns.yysub;
  const llm = conns.llm;
  const tmdb = conns.tmdb;
  const p115 = conns.p115;

  const tgTone = connTone(tg);
  const btTone = connTone(bt);
  const yyTone = connTone(yy);
  const p115Tone = connTone(p115);

  const toggle = () => {
    setCollapsed((prev) => {
      const next = !prev;
      storeCollapsed(next);
      return next;
    });
  };

  if (collapsed) {
    return (
      <div className="flex items-center justify-between gap-2 border-b border-border/70 bg-card/45 px-4 py-1.5 text-xs lg:px-6">
        <div className="flex min-w-0 items-center gap-2 overflow-x-auto">
          <span className="shrink-0 font-medium text-muted-foreground">自动化链路</span>
          <Pill label={tgTone === 'ok' ? 'TG 已连' : 'TG 待连'} tone={tgTone} />
          {bt ? <Pill label={btTone === 'ok' ? 'BT影视' : 'BT异常'} tone={btTone} /> : null}
          {yy ? <Pill label={yyTone === 'ok' ? 'YYSUB' : 'YYSUB待查'} tone={yyTone} /> : null}
          <Pill label={p115Tone === 'ok' ? '115 已连' : '115 待登录'} tone={p115Tone} />
        </div>
        <button
          type="button"
          onClick={toggle}
          className="press inline-flex shrink-0 items-center gap-1 rounded-md px-2 py-0.5 text-[11.5px] text-muted-foreground hover:bg-accent hover:text-foreground"
        >
          展开<ChevronDown className="size-3.5" />
        </button>
      </div>
    );
  }

  return (
    <div className="border-b border-border/75 bg-card/55 px-4 py-2.5 lg:px-6">
      <div className="flex flex-col gap-2 lg:flex-row lg:items-center lg:justify-between">
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-3 lg:flex lg:flex-1 lg:items-center lg:gap-2">
          {/* 节点 1：找资源 */}
          <Link
            to="/config?section=channel_tg"
            className="press group flex min-w-0 flex-1 items-center gap-2.5 rounded-lg border border-border/70 bg-background/60 px-3 py-2 transition-colors hover:border-primary/40 hover:bg-card"
          >
            <span className="grid size-7 shrink-0 place-items-center rounded-md bg-primary/12 text-primary-ink">
              <Radio className="size-3.5" />
            </span>
            <div className="min-w-0 flex-1">
              <div className="text-[12px] font-semibold text-foreground group-hover:text-primary-ink">① 找资源</div>
              <div className="mt-0.5 flex flex-wrap items-center gap-1">
                <Pill label={tgTone === 'ok' ? 'TG 已连' : tg?.configured ? 'TG 断开' : 'TG 未配'} tone={tgTone} />
                {bt ? <Pill label={btTone === 'ok' ? 'BT影视' : 'BT影视异常'} tone={btTone} /> : null}
                {yy ? <Pill label={yyTone === 'ok' ? 'YYSUB' : 'YYSUB需检查'} tone={yyTone} /> : null}
              </div>
            </div>
          </Link>

          <ArrowRight className="hidden size-3.5 shrink-0 text-muted-foreground/50 lg:block" aria-hidden />

          {/* 节点 2：识别与优选 */}
          <Link
            to="/config?section=rules_quality"
            className="press group flex min-w-0 flex-1 items-center gap-2.5 rounded-lg border border-border/70 bg-background/60 px-3 py-2 transition-colors hover:border-primary/40 hover:bg-card"
          >
            <span className="grid size-7 shrink-0 place-items-center rounded-md bg-primary/12 text-primary-ink">
              <Sparkles className="size-3.5" />
            </span>
            <div className="min-w-0 flex-1">
              <div className="text-[12px] font-semibold text-foreground group-hover:text-primary-ink">② 识别与优选</div>
              <div className="mt-0.5 flex flex-wrap items-center gap-1">
                <Pill label={llm?.configured ? 'AI 解析' : '规则解析'} tone={llm?.configured ? 'ok' : 'off'} />
                <Pill label={tmdb?.configured ? 'TMDB' : 'TMDB 未配'} tone={tmdb?.configured ? 'ok' : 'off'} />
              </div>
            </div>
          </Link>

          <ArrowRight className="hidden size-3.5 shrink-0 text-muted-foreground/50 lg:block" aria-hidden />

          {/* 节点 3：转存与整理 */}
          <Link
            to="/config?section=storage_115"
            className="press group flex min-w-0 flex-1 items-center gap-2.5 rounded-lg border border-border/70 bg-background/60 px-3 py-2 transition-colors hover:border-primary/40 hover:bg-card"
          >
            <span className="grid size-7 shrink-0 place-items-center rounded-md bg-primary/12 text-primary-ink">
              <HardDrive className="size-3.5" />
            </span>
            <div className="min-w-0 flex-1">
              <div className="text-[12px] font-semibold text-foreground group-hover:text-primary-ink">③ 转存与整理</div>
              <div className="mt-0.5 flex flex-wrap items-center gap-1">
                <Pill
                  label={p115Tone === 'ok' ? '115 已连' : p115?.status === 'expired' ? '115 过期' : '115 待登录'}
                  tone={p115Tone}
                />
                {dashboard.recent?.done_24h ? (
                  <span className="text-[11px] text-muted-foreground">24h 入库 {dashboard.recent.done_24h}</span>
                ) : null}
              </div>
            </div>
          </Link>
        </div>

        <button
          type="button"
          onClick={toggle}
          aria-label="收起自动化流水线状态条"
          className="press inline-flex shrink-0 items-center self-end gap-1 rounded-md px-2 py-1 text-[11.5px] text-muted-foreground hover:bg-accent hover:text-foreground lg:self-center"
        >
          收起<ChevronUp className="size-3.5" />
        </button>
      </div>
    </div>
  );
}
