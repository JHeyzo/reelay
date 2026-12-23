import { useSearchParams } from 'react-router-dom';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { AppearanceTab } from './AppearanceTab';
import { BasicTab } from './BasicTab';
import { ChannelsTab, type ChannelView } from './ChannelsTab';
import { ConfigFrame } from './ConfigFrame';
import { ConnectionsTab } from './ConnectionsTab';
import { ProxyTab } from './ProxyTab';
import { RecognitionTab } from './RecognitionTab';
import { ServicesTab, SystemTab, TelegramTab } from './ServiceTabs';
import { CONFIG_SECTIONS, SYSTEM_KEYS } from './shared';
import { useConfigDraft } from './useConfigDraft';

const TABS = [
  { value: 'common', label: '基础' },
  { value: 'sources', label: '资源渠道' },
  { value: 'advanced', label: '识别与确认' },
  { value: 'services', label: 'AI 与 TMDB' },
  { value: 'telegram', label: 'Telegram' },
  { value: 'connections', label: '115 网盘' },
  { value: 'proxy', label: '网络代理' },
  { value: 'system', label: '运行与安全' },
  { value: 'appearance', label: '外观' },
];
const SETTINGS_KEYS = [...SYSTEM_KEYS, 'plugins'];
const TRIGGER_CLASS = [
  'h-9 gap-1.5 rounded-md px-2 text-[13px] text-muted-foreground sm:h-8 sm:px-3.5',
  'data-[state=active]:bg-card data-[state=active]:text-foreground data-[state=active]:shadow-btn',
  'dark:text-muted-foreground dark:data-[state=active]:border-transparent dark:data-[state=active]:bg-card dark:data-[state=active]:text-foreground',
].join(' ');

/** 设置：系统配置的各个分区，按页签组织，修改后在页面底部统一保存。 */
export default function SettingsPage() {
  const [search, setSearch] = useSearchParams();
  const requested = search.get('tab');
  // 兼容旧链接 ?tab=yysub → 自动落到「资源渠道」下的 YYSUB 子视图
  const tab = requested === 'yysub' ? 'sources' : (TABS.find(t => t.value === requested)?.value ?? 'common');
  const rawChannel = search.get('channel');
  const channel: ChannelView =
    rawChannel === 'btbtla' || rawChannel === 'yysub' || rawChannel === 'rules'
      ? rawChannel
      : (requested === 'yysub' ? 'yysub' : 'rules');

  const setTab = (value: string) => setSearch(prev => {
    const next = new URLSearchParams(prev);
    next.set('tab', value);
    if (value !== 'sources') next.delete('channel');
    return next;
  }, { replace: true });

  const setChannel = (value: ChannelView) => setSearch(prev => {
    const next = new URLSearchParams(prev);
    next.set('tab', 'sources');
    if (value === 'rules') next.delete('channel');
    else next.set('channel', value);
    return next;
  }, { replace: true });

  const draft = useConfigDraft(SETTINGS_KEYS);
  const { data, config, setField, update } = draft;
  const dirtySections = CONFIG_SECTIONS.filter(s => s.paths.some(draft.changed));
  const dirtyTabs = new Set(dirtySections.map(s => s.tab));
  const catalog = data?.extensions ?? null;
  const secretProps = data ? { secrets: data.secrets, onSecrets: draft.setSecrets } : null;

  return (
    <ConfigFrame
      draft={draft}
      title="设置"
      description="调整目录、资源渠道与服务参数；常规项在底部统一保存，密钥与外观立即生效。"
      dirtyLabels={dirtySections.map(s => s.label)}
      onSave={() => void draft.save('设置已保存并立即生效')}
    >
      {data && secretProps ? (
        <Tabs value={tab} onValueChange={setTab} className="gap-5">
          <TabsList className="grid h-auto w-full grid-cols-3 rounded-lg bg-muted p-1 sm:grid-cols-5 md:inline-flex md:w-fit">
            {TABS.map(t => (
              <TabsTrigger key={t.value} value={t.value} className={TRIGGER_CLASS}>
                {t.label}
                {dirtyTabs.has(t.value) ? <span className="size-1.5 rounded-full bg-warning" aria-label="有未保存的修改" /> : null}
              </TabsTrigger>
            ))}
          </TabsList>
          <TabsContent value="common">
            <BasicTab
              config={config} catalog={catalog} update={update} setField={setField}
              dirNames={draft.dirNames} rememberDir={draft.rememberDir}
              dirty={draft.dirty} applySections={draft.applySections}
            />
          </TabsContent>
          <TabsContent value="sources">
            <ChannelsTab
              channel={channel}
              onChannelChange={setChannel}
              onSwitchTab={setTab}
              config={config}
              saved={data.config}
              catalog={catalog}
              connections={data.connections}
              update={update}
              setField={setField}
              {...secretProps}
              pendingSecrets={draft.pendingSecrets}
              setPendingSecret={draft.setPendingSecret}
            />
          </TabsContent>
          <TabsContent value="advanced">
            <RecognitionTab config={config} setField={setField} />
          </TabsContent>
          <TabsContent value="services">
            <ServicesTab config={config} saved={data.config} setField={setField} {...secretProps}
              pendingSecrets={draft.pendingSecrets} setPendingSecret={draft.setPendingSecret} />
          </TabsContent>
          <TabsContent value="telegram">
            <TelegramTab config={config} setField={setField} {...secretProps} />
          </TabsContent>
          <TabsContent value="connections">
            <ConnectionsTab connections={data.connections} config={config} setField={setField} />
          </TabsContent>
          <TabsContent value="proxy">
            <ProxyTab config={config} saved={data.config} setField={setField} {...secretProps}
              pendingSecrets={draft.pendingSecrets} setPendingSecret={draft.setPendingSecret} />
          </TabsContent>
          <TabsContent value="system">
            <SystemTab config={config} setField={setField} {...secretProps} />
          </TabsContent>
          <TabsContent value="appearance">
            <AppearanceTab />
          </TabsContent>
        </Tabs>
      ) : null}
    </ConfigFrame>
  );
}
