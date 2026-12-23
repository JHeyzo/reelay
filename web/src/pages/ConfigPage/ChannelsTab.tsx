/** 统一资源渠道设置：将 Telegram 群组/频道规则、BT影视 (btbtla) 与 YYSUB (人人影视) 整合在同一入口。 */
import { ArrowRight, Globe, Radio, Send, Tv } from 'lucide-react';
import { toast } from 'sonner';
import { Panel } from '@/components/app/Panel';
import { Button } from '@/components/ui/button';
import { Switch } from '@/components/ui/switch';
import type { IConnection, ISecretStatus } from '@/lib/types';
import { cn } from '@/lib/utils';
import { obj, rows, text, type Obj } from '@/lib/values';
import { WebSourcesEditor } from '@/plugins/web_sources/WebSourcesEditor';
import { webSourcesFlowNote } from '@/plugins/web_sources/config';
import { sourceBots, type Catalog } from './shared';
import { SourcesTab } from './SourcesTab';
import { YysubTab } from './YysubTab';

export type ChannelView = 'rules' | 'btbtla' | 'yysub';

interface ChannelsTabProps {
  channel: ChannelView;
  onChannelChange: (next: ChannelView) => void;
  onSwitchTab: (tab: string) => void;
  config: Obj;
  saved: Obj;
  catalog: Catalog | null;
  connections: Record<string, IConnection>;
  update: (key: string, value: unknown) => void;
  setField: (key: string, name: string, value: unknown) => void;
  secrets: ISecretStatus;
  onSecrets: (status: ISecretStatus) => void;
  pendingSecrets: Record<string, string>;
  setPendingSecret: (name: string, value: string) => void;
}

export function ChannelsTab({
  channel,
  onChannelChange,
  onSwitchTab,
  config,
  saved,
  catalog,
  connections,
  update,
  setField,
  secrets,
  onSecrets,
  pendingSecrets,
  setPendingSecret,
}: ChannelsTabProps) {
  const sourcesList = rows(config.sources);
  const plugins = obj(config.plugins);
  const savedPlugins = obj(saved.plugins);
  const wsSection = obj(plugins.web_sources);
  const savedWsSection = obj(savedPlugins.web_sources);
  const wsEnabled = wsSection.enabled === true;

  const yysubCfg = obj(config.yysub);
  const yysubEnabled = yysubCfg.enabled === true;
  const yysubCookieSet = Boolean(secrets.yysub_cookie?.set);

  const tgConn = connections.telegram;
  const tgOk = tgConn?.status === 'connected';

  const hasBtRule = sourcesList.some((src) =>
    sourceBots(src).some((b) => b.toLowerCase() === 'btbtla'),
  );

  const setWsSection = (updater: (cur: Obj) => Obj) => {
    const nextSection = updater(wsSection);
    update('plugins', { ...plugins, web_sources: nextSection });
  };

  const createBtSourceRule = () => {
    if (!hasBtRule) {
      update('sources', [...sourcesList, { bot: 'btbtla' }]);
      toast.success('已为「btbtla」新建来源规则卡片，请调整目录或放行方式后点击底部保存');
    }
    onChannelChange('rules');
  };

  const channelCards: Array<{
    id: ChannelView;
    title: string;
    icon: typeof Radio;
    dot: 'ok' | 'warn' | 'off';
    meta: string;
  }> = [
    {
      id: 'rules',
      title: 'TG 群组与渠道规则',
      icon: Radio,
      dot: tgOk ? 'ok' : sourcesList.length > 0 ? 'warn' : 'off',
      meta: `${sourcesList.length} 条规则 · ${tgOk ? 'TG 已连接' : '点此管理群组与放行规则'}`,
    },
    {
      id: 'btbtla',
      title: 'BT影视 (btbtla)',
      icon: Globe,
      dot: wsEnabled ? 'ok' : 'off',
      meta: wsEnabled ? (webSourcesFlowNote(wsSection) ?? '已开启定时抓取') : '未开启 · 免登录直连抓磁力',
    },
    {
      id: 'yysub',
      title: 'YYSUB (人人影视)',
      icon: Tv,
      dot: yysubEnabled && yysubCookieSet ? 'ok' : yysubCookieSet ? 'warn' : 'off',
      meta: yysubEnabled
        ? (yysubCookieSet ? `已开启 · 每 ${text(yysubCfg.poll_interval_min || 30)} 分钟巡检` : '待填写 Cookie')
        : (yysubCookieSet ? '已保存 Cookie · 仅手动搜剧' : '未开启 · 支持巡检与搜剧'),
    },
  ];

  return (
    <div className="space-y-5">
      {/* 三大资源渠道统一导航卡片 */}
      <div className="grid gap-3 sm:grid-cols-3" role="tablist" aria-label="资源渠道分类">
        {channelCards.map((item) => {
          const Icon = item.icon;
          const active = channel === item.id;
          return (
            <button
              key={item.id}
              type="button"
              role="tab"
              aria-selected={active}
              onClick={() => onChannelChange(item.id)}
              className={cn(
                'press flex items-start gap-3 rounded-xl border p-3.5 text-left transition-all',
                active
                  ? 'border-primary/50 bg-card shadow-card ring-1 ring-primary/15'
                  : 'border-border/70 bg-muted/30 hover:bg-card/70',
              )}
            >
              <div className={cn(
                'grid size-8 shrink-0 place-items-center rounded-lg',
                active ? 'bg-primary/15 text-primary-ink' : 'bg-muted text-muted-foreground',
              )}>
                <Icon className="size-4" />
              </div>
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <span className="truncate text-[13.5px] font-semibold">{item.title}</span>
                  <span
                    className={cn(
                      'size-1.5 shrink-0 rounded-full',
                      item.dot === 'ok' ? 'bg-success' : item.dot === 'warn' ? 'bg-warning' : 'bg-muted-foreground/45',
                    )}
                  />
                </div>
                <p className="mt-0.5 truncate text-xs text-muted-foreground">{item.meta}</p>
              </div>
            </button>
          );
        })}
      </div>

      {channel === 'rules' ? (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border/70 bg-muted/30 px-3.5 py-2.5 text-xs text-muted-foreground">
            <span className="flex items-center gap-1.5">
              <Send className="size-3.5 text-primary-ink shrink-0" />
              下方规则统一管理 Telegram 群组/频道/Bot 监听，也可为 <code className="rounded bg-muted px-1">btbtla</code> 或 <code className="rounded bg-muted px-1">yysub</code> 单独指定目录与放行模式。
            </span>
            <Button type="button" variant="ghost" size="sm" className="h-7 px-2 text-xs" onClick={() => onSwitchTab('telegram')}>
              Telegram 账号与 Bot 连接<ArrowRight className="size-3" />
            </Button>
          </div>
          <SourcesTab config={config} catalog={catalog} update={update} />
        </div>
      ) : null}

      {channel === 'btbtla' ? (
        <Panel
          icon={Globe}
          title="BT影视 (btbtla.com) 自动抓取"
          description="免登录定时拉取实时更新列表并解析磁力链接，按「版本偏好」执行三层异步优选，与 Telegram 监听并行入库。"
          actions={(
            <div className="flex items-center gap-3">
              <Button type="button" variant="outline" size="sm" onClick={createBtSourceRule}>
                <Radio className="size-3.5" />
                {hasBtRule ? '查看 btbtla 规则' : '创建 btbtla 专属规则'}
              </Button>
              <div className="flex items-center gap-2 text-xs">
                <span className="text-muted-foreground">{wsEnabled ? '已开启' : '已关闭'}</span>
                <Switch
                  checked={wsEnabled}
                  aria-label="开启 BT影视 自动抓取"
                  onCheckedChange={(checked) => setWsSection((cur) => ({ ...cur, enabled: checked }))}
                />
              </div>
            </div>
          )}
          bodyClassName="p-4 sm:p-5"
        >
          <WebSourcesEditor section={wsSection} savedSection={savedWsSection} setSection={setWsSection} />
        </Panel>
      ) : null}

      {channel === 'yysub' ? (
        <YysubTab
          config={config}
          saved={saved}
          setField={setField}
          update={update}
          onGoRules={() => onChannelChange('rules')}
          secrets={secrets}
          onSecrets={onSecrets}
          pendingSecrets={pendingSecrets}
          setPendingSecret={setPendingSecret}
        />
      ) : null}
    </div>
  );
}
