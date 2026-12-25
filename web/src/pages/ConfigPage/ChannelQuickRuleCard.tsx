import { Loader2 } from 'lucide-react';
import { Panel } from '@/components/app/Panel';
import { cn } from '@/lib/utils';
import { obj, type Obj } from '@/lib/values';
import { getChannelRule, upsertChannelRule, type ChannelOverrideMode } from './presets';

const MODE_OPTIONS: Array<{ value: ChannelOverrideMode; label: string; hint: string }> = [
  { value: 'inherit', label: '跟随全局', hint: '沿用首页所选运行模式' },
  { value: 'manual', label: '人工审片', hint: '全部进审片确认后再存' },
  { value: 'auto', label: '自动入库', hint: '准的直接转存到 115' },
];

/** 统一网页渠道（BT影视 / YYSUB）的「处理方式 + 保存目录」快捷配置卡，点选即刻保存生效。 */
export function ChannelQuickRuleCard({
  channelKey,
  channelLabel,
  config,
  busy,
  onUpdateSources,
}: {
  channelKey: 'btbtla' | 'yysub';
  channelLabel: string;
  config: Obj;
  busy?: boolean;
  onUpdateSources: (nextSources: Obj[]) => void;
}) {
  const rule = getChannelRule(config, channelKey);
  const dirs = Object.keys(obj(config.save_dirs));

  return (
    <Panel
      title={`${channelLabel} · 入库策略`}
      description="决定这个渠道抓到资源后怎么处理、存到哪个目录；点选后立即生效。"
      actions={busy ? <Loader2 className="size-3.5 animate-spin text-muted-foreground" /> : undefined}
    >
      <div className="space-y-4">
        <div>
          <div className="mb-2 text-xs font-medium text-muted-foreground">处理方式</div>
          <div className="grid grid-cols-3 gap-2">
            {MODE_OPTIONS.map((opt) => {
              const active = rule.mode === opt.value;
              return (
                <button
                  key={opt.value}
                  type="button"
                  disabled={busy}
                  onClick={() => onUpdateSources(upsertChannelRule(config, channelKey, { mode: opt.value }))}
                  className={cn(
                    'press flex flex-col items-start rounded-xl border px-3 py-2.5 text-left transition-colors disabled:opacity-60',
                    active
                      ? 'border-primary/60 bg-primary/12 text-foreground'
                      : 'border-border/80 bg-secondary/50 text-muted-foreground hover:bg-accent hover:text-foreground',
                  )}
                >
                  <span className={cn('text-xs font-semibold', active && 'text-primary-ink')}>{opt.label}</span>
                  <span className="mt-0.5 line-clamp-1 text-[11px] text-faint">{opt.hint}</span>
                </button>
              );
            })}
          </div>
        </div>

        <div>
          <div className="mb-2 text-xs font-medium text-muted-foreground">保存到 115 目录</div>
          <div className="flex flex-wrap gap-1.5">
            <button
              type="button"
              disabled={busy}
              onClick={() => onUpdateSources(upsertChannelRule(config, channelKey, { saveTo: '' }))}
              className={cn(
                'press rounded-full px-3 py-1.5 text-xs font-medium transition-colors disabled:opacity-60',
                !rule.saveTo
                  ? 'bg-primary text-primary-foreground shadow-sm'
                  : 'border border-border/80 bg-secondary/50 text-muted-foreground hover:text-foreground',
              )}
            >
              自动分类（默认）
            </button>
            {dirs.map((dirName) => {
              const active = rule.saveTo === dirName;
              return (
                <button
                  key={dirName}
                  type="button"
                  disabled={busy}
                  onClick={() => onUpdateSources(upsertChannelRule(config, channelKey, { saveTo: dirName }))}
                  className={cn(
                    'press rounded-full px-3 py-1.5 text-xs font-medium transition-colors disabled:opacity-60',
                    active
                      ? 'bg-primary text-primary-foreground shadow-sm'
                      : 'border border-border/80 bg-secondary/50 text-muted-foreground hover:text-foreground',
                  )}
                >
                  {dirName}
                </button>
              );
            })}
          </div>
        </div>
      </div>
    </Panel>
  );
}
