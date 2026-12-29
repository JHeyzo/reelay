/** 设置页（极简总控 + 4 大清晰分组）：顶部 4 档模式即点即生效 + 一级直达核心服务 + 低频高级项自动折叠。 */
import {
  ArrowLeft, ChartColumn, ChevronDown, ChevronRight, Clapperboard, FolderCog, Globe, HardDrive,
  Link2, Loader2, LogOut, Plug, Plus, Radio, Save, ScrollText, SlidersHorizontal, Sparkles,
} from 'lucide-react';
import { Suspense, useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { toast } from 'sonner';
import { authApi } from '@/api/auth';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { Switch } from '@/components/ui/switch';
import { refreshDashboard, useDashboard } from '@/hooks/useDashboard';
import { useMediaQuery } from '@/hooks/useMediaQuery';
import { lazyWithRetry } from '@/lib/lazyRoute';
import { cn, errorMessage } from '@/lib/utils';
import { obj, type Obj } from '@/lib/values';
import { ConfigFrame } from './ConfigFrame';
import {
  buildPresetSections,
  countTelegramChannels,
  detectStrategyPreset,
  STRATEGY_PRESETS,
  type StrategyPresetId,
} from './presets';
import {
  ALL_SETTINGS_ITEMS,
  DEFAULT_DESKTOP_SECTION,
  getSectionStatus,
  resolveP115Status,
  resolveRequestedSection,
  resolveWebSourcesCounts,
  SETTINGS_GROUPS,
  type SettingsSectionId,
} from './settingsNav';
import { CONFIG_SECTIONS, SYSTEM_KEYS } from './shared';
import { useConfigDraft } from './useConfigDraft';

// 将设置各子页拆为独立按需 chunk：移动端打开设置首页只加载轻量总控与入口菜单，进具体子页再拉对应编辑器。
const Auth115Card = lazyWithRetry(() => import('@/components/Auth115Card'));
const AppearanceTab = lazyWithRetry(() => import('./AppearanceTab').then((m) => ({ default: m.AppearanceTab })));
const BasicTab = lazyWithRetry(() => import('./BasicTab').then((m) => ({ default: m.BasicTab })));
const ChannelQuickRuleCard = lazyWithRetry(() => import('./ChannelQuickRuleCard').then((m) => ({ default: m.ChannelQuickRuleCard })));
const ExternalPluginPanel = lazyWithRetry(() => import('./ExternalPluginPanel').then((m) => ({ default: m.ExternalPluginPanel })));
const MediaServerCard = lazyWithRetry(() => import('./MediaServerCard').then((m) => ({ default: m.MediaServerCard })));
const BtbtlaSettingsSection = lazyWithRetry(() => import('./PluginSectionPanel').then((m) => ({ default: m.BtbtlaSettingsSection })));
const LocalLibrarySettingsSection = lazyWithRetry(() => import('./PluginSectionPanel').then((m) => ({ default: m.LocalLibrarySettingsSection })));
const MorePluginsSection = lazyWithRetry(() => import('./PluginSectionPanel').then((m) => ({ default: m.MorePluginsSection })));
const OrganizerSettingsSection = lazyWithRetry(() => import('./PluginSectionPanel').then((m) => ({ default: m.OrganizerSettingsSection })));
const ProxyTab = lazyWithRetry(() => import('./ProxyTab').then((m) => ({ default: m.ProxyTab })));
const RecognitionTab = lazyWithRetry(() => import('./RecognitionTab').then((m) => ({ default: m.RecognitionTab })));
const P115LimitsPanel = lazyWithRetry(() => import('./ServiceTabs').then((m) => ({ default: m.P115LimitsPanel })));
const ServicesTab = lazyWithRetry(() => import('./ServiceTabs').then((m) => ({ default: m.ServicesTab })));
const SystemTab = lazyWithRetry(() => import('./ServiceTabs').then((m) => ({ default: m.SystemTab })));
const TelegramTab = lazyWithRetry(() => import('./ServiceTabs').then((m) => ({ default: m.TelegramTab })));
const SourcesTab = lazyWithRetry(() => import('./SourcesTab').then((m) => ({ default: m.SourcesTab })));

const SETTINGS_KEYS = [...SYSTEM_KEYS, 'plugins'];

function SectionLoading() {
  return (
    <div className="space-y-4" role="status" aria-label="正在加载设置项">
      <Skeleton className="h-44 w-full rounded-2xl" />
      <Skeleton className="h-32 w-full rounded-2xl" />
    </div>
  );
}

function StatusDot({ tone }: { tone: 'ok' | 'warn' | 'off' }) {
  return (
    <span
      className={cn(
        'size-1.5 shrink-0 rounded-full',
        tone === 'ok' ? 'bg-success' : tone === 'warn' ? 'bg-warning' : 'bg-muted-foreground/45',
      )}
    />
  );
}

/** 轻量折叠容器：把低频技术项与专家规则收敛起来，不抢占首屏视线。 */
function CollapsibleSection({
  title,
  hint,
  defaultOpen = false,
  children,
}: {
  title: string;
  hint?: string;
  defaultOpen?: boolean;
  children: React.ReactNode;
}) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <div className="rounded-2xl border border-border/80 bg-card/65">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center justify-between gap-3 px-4 py-3 text-left transition-colors hover:bg-accent/35"
      >
        <div className="min-w-0">
          <div className="text-[13px] font-medium text-foreground">{title}</div>
          {hint ? <div className="mt-0.5 text-xs text-muted-foreground">{hint}</div> : null}
        </div>
        <ChevronDown className={cn('size-4 shrink-0 text-muted-foreground transition-transform', open && 'rotate-180')} />
      </button>
      {open ? <div className="space-y-4 border-t border-border/70 p-4">{children}</div> : null}
    </div>
  );
}

/** 顶部「当前运行模式」4 档场景预设总控卡（点击即刻保存生效）。 */
function PresetModeCard({
  config,
  busy,
  onSelectPreset,
}: {
  config: Obj;
  busy: boolean;
  onSelectPreset: (id: StrategyPresetId) => void;
}) {
  const current = detectStrategyPreset(config);
  const currentPreset = STRATEGY_PRESETS.find((p) => p.id === current);

  return (
    <div className="rounded-2xl border border-border/80 bg-card/85 p-3.5 shadow-sm sm:p-4">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2 text-[13px] font-semibold text-foreground">
          <span className="size-2 shrink-0 rounded-full bg-primary shadow-[0_0_8px_color-mix(in_srgb,var(--primary)_60%,transparent)]" />
          <span>当前运行模式：{currentPreset ? currentPreset.label : '自定义'}</span>
        </div>
        {busy ? <Loader2 className="size-3.5 animate-spin text-muted-foreground" /> : null}
      </div>

      <div className="mt-2.5 grid grid-cols-2 gap-2 sm:mt-3 sm:grid-cols-4">
        {STRATEGY_PRESETS.map((preset) => {
          const active = current === preset.id;
          return (
            <button
              key={preset.id}
              type="button"
              disabled={busy}
              onClick={() => onSelectPreset(preset.id)}
              className={cn(
                'press flex flex-col items-start rounded-xl border px-3 py-2 text-left transition-colors disabled:opacity-60',
                active
                  ? 'border-primary/65 bg-primary/14 text-foreground shadow-sm'
                  : 'border-border/80 bg-secondary/55 text-muted-foreground hover:bg-accent hover:text-foreground',
              )}
            >
              <span className={cn('text-xs font-semibold', active && 'text-primary-ink')}>
                {preset.label}
              </span>
              <span className="mt-0.5 line-clamp-1 text-[11px] text-faint">
                {preset.shortDesc}
              </span>
            </button>
          );
        })}
      </div>

      <p className="mt-2.5 text-xs leading-5 text-muted-foreground">
        {currentPreset ? currentPreset.detail : '你已通过专家规则微调过处理参数，点击上方任一预设可一键切换。'}
      </p>
    </div>
  );
}

/** 二级轻切换条（用于子页内整合关联配置，例如 TG 频道 | 账号与 Bot）。 */
function SubSwitch<T extends string>({
  value,
  onChange,
  options,
}: {
  value: T;
  onChange: (next: T) => void;
  options: Array<{ value: T; label: string }>;
}) {
  return (
    <div className="inline-flex flex-wrap rounded-xl border border-border/80 bg-muted/60 p-0.5 text-xs">
      {options.map((opt) => (
        <button
          key={opt.value}
          type="button"
          onClick={() => onChange(opt.value)}
          className={cn(
            'press rounded-lg px-3 py-1.5 font-medium transition-colors',
            value === opt.value
              ? 'bg-card text-foreground shadow-btn'
              : 'text-muted-foreground hover:text-foreground',
          )}
        >
          {opt.label}
        </button>
      ))}
    </div>
  );
}

/** 外观与运维页内的快捷卡片（日志 / 统计 / 更新）与退出登录。 */
function SystemShortcutsCard({ authRequired, onLogout }: { authRequired: boolean; onLogout: () => void }) {
  const shortcuts = [
    { to: '/logs', title: '运行日志', desc: '排查转存、巡检与识别问题', icon: ScrollText },
    { to: '/stats', title: '数据统计', desc: '入库趋势与 AI 调用开销', icon: ChartColumn },
    { to: '/update', title: '版本与更新', desc: '检查并升级到最新版本', icon: Sparkles },
  ];
  return (
    <div className="space-y-3">
      <div className="grid gap-3 sm:grid-cols-3">
        {shortcuts.map((item) => {
          const Icon = item.icon;
          return (
            <Link
              key={item.to}
              to={item.to}
              className="press flex items-center gap-3 rounded-xl border border-border/80 bg-card/85 px-4 py-3.5 transition-colors hover:bg-accent/50"
            >
              <div className="grid size-9 shrink-0 place-items-center rounded-lg bg-secondary text-primary-ink">
                <Icon className="size-4" />
              </div>
              <div className="min-w-0 flex-1">
                <div className="text-sm font-medium text-foreground">{item.title}</div>
                <div className="truncate text-xs text-muted-foreground">{item.desc}</div>
              </div>
              <ChevronRight className="size-4 shrink-0 text-faint" />
            </Link>
          );
        })}
      </div>
      {authRequired ? (
        <button
          type="button"
          onClick={onLogout}
          className="press flex h-11 w-full items-center justify-center gap-2 rounded-xl border border-destructive/30 bg-destructive/10 text-xs font-medium text-destructive-ink hover:bg-destructive/15"
        >
          <LogOut className="size-3.5" />
          退出当前管理台登录
        </button>
      ) : null}
    </div>
  );
}

export default function SettingsPage() {
  const draft = useConfigDraft(SETTINGS_KEYS);
  const { dashboard } = useDashboard();
  const { data, config, update, setField, changed, busy, dirty } = draft;
  const [searchParams, setSearchParams] = useSearchParams();
  const isDesktop = useMediaQuery('(min-width: 1024px)');

  const [tgSub, setTgSub] = useState<'rules' | 'account'>('rules');
  const [organizerSub, setOrganizerSub] = useState<'rename' | 'local'>('rename');
  const [openAddWebSite, setOpenAddWebSite] = useState(false);
  const [openImportWebSite, setOpenImportWebSite] = useState(false);
  const [authRequired, setAuthRequired] = useState(false);

  const requestedSection = resolveRequestedSection(searchParams);
  const activeSection: SettingsSectionId | null = requestedSection ?? (isDesktop ? DEFAULT_DESKTOP_SECTION : null);

  useEffect(() => {
    if (activeSection !== 'appearance_system') return;
    authApi.status()
      .then((s) => setAuthRequired(Boolean(s.auth_required)))
      .catch(() => undefined);
  }, [activeSection]);

  const selectSection = (id: SettingsSectionId | null) => {
    if (id !== 'channel_bt') {
      setOpenAddWebSite(false);
      setOpenImportWebSite(false);
    }
    const next = new URLSearchParams(searchParams);
    next.delete('tab');
    next.delete('channel');
    if (id) next.set('section', id);
    else next.delete('section');
    setSearchParams(next, { replace: false });
  };

  const dirtyLabels = CONFIG_SECTIONS.filter((s) => s.paths.some(changed)).map((s) => s.label);
  const p115Conn = dashboard?.connections?.p115 ?? data?.connections?.p115;
  const p115Badge = resolveP115Status(p115Conn);
  const catalog = data?.extensions ?? null;

  /** 已安装的外部资源渠道插件（如通过仓库链接导入的动态插件），自动出现在「全部资源渠道」里。 */
  const externalChannels = [
    ...(catalog?.events ?? []),
    ...(catalog?.hooks ?? []),
  ].filter((ext, idx, arr) =>
    arr.findIndex((x) => x.name === ext.name) === idx
    && (ext.category === 'media_source' || (ext.external && ((ext.secrets?.length ?? 0) > 0 || (ext.action_buttons?.length ?? 0) > 0))),
  );

  /** 即时切换运行模式预设（自动保存并生效）。 */
  const handleSelectPreset = async (presetId: StrategyPresetId) => {
    if (!data || busy) return;
    if (dirty) {
      toast.info('当前子页还有未保存的表单改动，请先点「保存」后再切换预设。');
      return;
    }
    const preset = STRATEGY_PRESETS.find((p) => p.id === presetId);
    const sections = buildPresetSections(data.config, presetId);
    const ok = await draft.applySections(sections, data.revision);
    if (ok && preset) toast.success(`已切换为「${preset.label}」并立即生效`);
  };

  /** 即时保存网页渠道专属策略卡（有其他未保存表单修改时回退草稿更新）。 */
  const handleQuickSourcesUpdate = async (label: string, nextSources: Obj[]) => {
    if (!data || busy) return;
    if (dirty) {
      update('sources', nextSources);
      toast.info('当前页还有其他未保存改动，请点右上角「保存」一并生效');
      return;
    }
    const ok = await draft.applySections({ sources: nextSources }, data.revision);
    if (ok) toast.success(`${label}入库策略已保存并生效`);
  };

  /** 即时开关网页资源站（只操作 plugins.web_sources.enabled）。 */
  const toggleBtbtla = async (enabled: boolean) => {
    if (!data || busy) return;
    if (dirty) {
      toast.info('请先保存当前未保存的修改再拨动快捷开关。');
      return;
    }
    const plugins = { ...obj(data.config.plugins) };
    const ws = { ...obj(plugins.web_sources) };
    delete ws.btbtla;
    const nextPlugins = { ...plugins, web_sources: { ...ws, enabled } };
    const ok = await draft.applySections({ plugins: nextPlugins }, data.revision);
    if (ok) toast.success(`网页资源站已${enabled ? '开启' : '关闭'}并立即生效`);
  };

  /** 即时开关某个已安装的外部资源插件。 */
  const toggleExternalPlugin = async (name: string, label: string, enabled: boolean) => {
    if (!data || busy) return;
    if (dirty) {
      toast.info('请先保存当前未保存的修改再拨动快捷开关。');
      return;
    }
    const plugins = { ...obj(data.config.plugins) };
    const nextPlugins = { ...plugins, [name]: { ...obj(plugins[name]), enabled } };
    const ok = await draft.applySections({ plugins: nextPlugins }, data.revision);
    if (ok) toast.success(`${label}已${enabled ? '开启' : '关闭'}并立即生效`);
  };

  /** 即时开关文件自动整理。 */
  const toggleOrganizer = async (enabled: boolean) => {
    if (!data || busy) return;
    if (dirty) {
      toast.info('请先保存当前未保存的修改再拨动快捷开关。');
      return;
    }
    const plugins = { ...obj(data.config.plugins) };
    const nextPlugins = { ...plugins, organizer: { ...obj(plugins.organizer), enabled } };
    const ok = await draft.applySections({ plugins: nextPlugins }, data.revision);
    if (ok) toast.success(`文件自动整理已${enabled ? '开启' : '关闭'}并立即生效`);
  };

  const handleLogout = async () => {
    try {
      await authApi.logout();
      window.location.reload();
    } catch (e) {
      toast.error(errorMessage(e, '退出登录失败'));
    }
  };

  const activeExt = activeSection?.startsWith('ext:')
    ? externalChannels.find((e) => e.name === activeSection.slice(4)) ?? null
    : null;
  const activeMeta = activeSection
    ? (ALL_SETTINGS_ITEMS.find((i) => i.id === activeSection)
      ?? (activeExt ? { id: activeSection, label: activeExt.label, subtitle: activeExt.description } : null))
    : null;

  const plugins = obj(config.plugins);
  const wsCfg = obj(plugins.web_sources);
  const btEnabled = wsCfg.enabled === true;
  const wsCounts = resolveWebSourcesCounts(config, catalog);
  const orgEnabled = obj(plugins.organizer).enabled !== false;
  const tgCount = countTelegramChannels(config);
  const mediaServerBadge = data ? getSectionStatus('media_server', config, data.secrets, p115Conn, catalog) : null;
  const aiProxyBadge = data ? getSectionStatus('ai_proxy', config, data.secrets, p115Conn, catalog) : null;

  const renderActiveSection = (sectionId: SettingsSectionId) => {
    if (!data) return null;
    const secretProps = { secrets: data.secrets, onSecrets: draft.setSecrets };
    if (sectionId.startsWith('ext:')) {
      const extName = sectionId.slice(4);
      const ext = externalChannels.find((e) => e.name === extName);
      if (!ext) {
        return (
          <div className="rounded-2xl border border-dashed border-border/80 bg-card/70 p-6 text-center space-y-3">
            <Plug className="mx-auto size-7 text-muted-foreground/70" />
            <div className="text-sm font-medium text-foreground">未安装扩展「{extName}」</div>
            <p className="text-xs text-muted-foreground">
              可在「网页资源站 → 链接导入」里填入你的资源源仓库链接，一键导入并自动启用外部插件。
            </p>
            <Button
              type="button"
              size="sm"
              onClick={() => { setOpenImportWebSite(true); selectSection('channel_bt'); }}
            >
              <Link2 className="size-3.5" />
              去链接导入
            </Button>
          </div>
        );
      }
      return (
        <div className="space-y-4">
          <ExternalPluginPanel
            extension={ext}
            config={config}
            update={update}
            {...secretProps}
            pendingSecrets={draft.pendingSecrets}
            setPendingSecret={draft.setPendingSecret}
            onUninstalled={() => {
              selectSection(isDesktop ? 'channel_bt' : null);
              void draft.reload();
            }}
          />
          <ChannelQuickRuleCard
            channelKey={ext.name}
            channelLabel={ext.label}
            config={config}
            busy={busy}
            onUpdateSources={(next) => void handleQuickSourcesUpdate(ext.label, next)}
          />
        </div>
      );
    }
    switch (sectionId) {
      case 'channel_tg':
        return (
          <div className="space-y-4">
            <SubSwitch
              value={tgSub}
              onChange={setTgSub}
              options={[
                { value: 'rules', label: '频道列表' },
                { value: 'account', label: '账号登录与控制 Bot' },
              ]}
            />
            {tgSub === 'rules' ? (
              <SourcesTab config={config} catalog={catalog} update={update} />
            ) : (
              <TelegramTab
                config={config}
                setField={setField}
                {...secretProps}
                onOwnerFilled={() => void draft.syncServerField('telegram.owner_id')}
              />
            )}
          </div>
        );

      case 'channel_bt':
        return (
          <div className="space-y-4">
            <BtbtlaSettingsSection
              config={config}
              saved={data.config}
              update={update}
              initialAddOpen={openAddWebSite}
              initialImportOpen={openImportWebSite}
              hasRepoToken={Boolean(data.secrets.source_repo_token?.set)}
              onConfigMutated={() => void draft.reload()}
              onOpenExternalPlugin={(name) => selectSection(`ext:${name}`)}
            />
          </div>
        );

      case 'storage_115':
        return (
          <div className="space-y-4">
            <Auth115Card />
            <BasicTab
              mode="dirs_only"
              config={config}
              catalog={catalog}
              update={update}
              setField={setField}
              dirNames={draft.dirNames}
              rememberDir={draft.rememberDir}
              dirty={draft.dirty}
              applySections={draft.applySections}
            />
            <CollapsibleSection
              title="高级设置：115 限速、默认规则与消息转发"
              hint="平时使用首页 4 档模式即可，仅需精细微调限速或转发时展开"
            >
              <P115LimitsPanel config={config} setField={setField} />
              <BasicTab
                mode="advanced_only"
                config={config}
                catalog={catalog}
                update={update}
                setField={setField}
                dirNames={draft.dirNames}
                rememberDir={draft.rememberDir}
                dirty={draft.dirty}
                applySections={draft.applySections}
              />
            </CollapsibleSection>
          </div>
        );

      case 'organizer':
        return (
          <div className="space-y-4">
            <SubSwitch
              value={organizerSub}
              onChange={setOrganizerSub}
              options={[
                { value: 'rename', label: '文件重命名整理' },
                { value: 'local', label: '本地影视库去重' },
              ]}
            />
            {organizerSub === 'rename' ? (
              <OrganizerSettingsSection config={config} saved={data.config} update={update} />
            ) : (
              <LocalLibrarySettingsSection config={config} saved={data.config} update={update} />
            )}
          </div>
        );

      case 'media_server':
        return (
          <MediaServerCard
            config={config}
            saved={data.config}
            setField={setField}
            {...secretProps}
            pendingSecrets={draft.pendingSecrets}
            setPendingSecret={draft.setPendingSecret}
          />
        );

      case 'ai_proxy':
        return (
          <div className="space-y-5">
            <ServicesTab
              config={config}
              saved={data.config}
              setField={setField}
              {...secretProps}
              pendingSecrets={draft.pendingSecrets}
              setPendingSecret={draft.setPendingSecret}
            />
            <ProxyTab
              config={config}
              saved={data.config}
              setField={setField}
              {...secretProps}
              pendingSecrets={draft.pendingSecrets}
              setPendingSecret={draft.setPendingSecret}
            />
          </div>
        );

      case 'appearance_system':
        return (
          <div className="space-y-4">
            <AppearanceTab />
            <SystemShortcutsCard authRequired={authRequired} onLogout={() => void handleLogout()} />
            <CollapsibleSection
              title="安全密码、MCP 与系统参数"
              hint="登录访问密码、外部 MCP 接入及日志级别"
            >
              <SystemTab config={config} setField={setField} {...secretProps} />
            </CollapsibleSection>
            <CollapsibleSection
              title="专家识别规则与更多扩展插件"
              hint="清晰度打分权重、识别置信度阈值与日报等辅助扩展"
            >
              <RecognitionTab config={config} setField={setField} />
              <MorePluginsSection catalog={catalog} config={config} update={update} />
            </CollapsibleSection>
          </div>
        );

      default:
        return null;
    }
  };

  const mobileSubPage = !isDesktop && Boolean(activeSection && activeMeta);

  return (
    <ConfigFrame
      draft={draft}
      title="设置"
      hideHeader={mobileSubPage}
      description={isDesktop ? '运行模式与快捷开关点完立即生效；进入子页修改表单后点保存即可。' : undefined}
      dirtyLabels={dirtyLabels}
      onSave={() => void draft.save('设置已保存并生效')}
      onReload={refreshDashboard}
    >
      {data ? (
        <>
          {/* ========== 移动端（< lg）：极简总控首页 ↔ 清晰子页 ========== */}
          {!isDesktop ? (
            activeSection && activeMeta ? (
              <div className="space-y-4">
                <div className="glass-page glass-blur sticky top-[calc(3.25rem+env(safe-area-inset-top))] z-20 -mx-4 -mt-3.5 flex items-center justify-between gap-2 border-b border-border/80 px-4 py-2.5">
                  <button
                    type="button"
                    onClick={() => selectSection(null)}
                    className="press inline-flex items-center gap-1.5 text-sm font-medium text-foreground"
                  >
                    <ArrowLeft className="size-4 text-primary-ink" />
                    <span>设置</span>
                  </button>
                  <span className="truncate text-sm font-semibold text-foreground">{activeMeta.label}</span>
                  {dirty ? (
                    <Button
                      size="sm"
                      disabled={busy || Boolean(data.config_error)}
                      onClick={() => void draft.save('设置已保存并生效')}
                    >
                      {busy ? <Loader2 className="size-3.5 animate-spin" /> : <Save className="size-3.5" />}
                      保存
                    </Button>
                  ) : (
                    <span className="w-10" />
                  )}
                </div>

                <Suspense fallback={<SectionLoading />}>
                  {renderActiveSection(activeSection)}
                </Suspense>
              </div>
            ) : (
              <div className="space-y-3.5 pb-4">
                {/* 1. 当前运行模式 4 档总控 */}
                <PresetModeCard
                  config={config}
                  busy={busy}
                  onSelectPreset={(id) => void handleSelectPreset(id)}
                />

                {/* 2. 全部资源渠道统一开关总卡 */}
                <section>
                  <div className="mb-1.5 px-1 text-[11.5px] font-medium text-muted-foreground">全部资源渠道</div>
                  <div className="divide-y divide-border/70 overflow-hidden rounded-2xl border border-border/80 bg-card/85">
                    <button
                      type="button"
                      onClick={() => selectSection('channel_tg')}
                      className="press flex w-full items-center gap-3 px-3.5 py-3 text-left transition-colors hover:bg-accent/40"
                    >
                      <div className="grid size-8 shrink-0 place-items-center rounded-lg bg-primary/12 text-primary-ink">
                        <Radio className="size-4" />
                      </div>
                      <div className="min-w-0 flex-1">
                        <div className="text-[13.5px] font-medium text-foreground">Telegram 频道</div>
                        <div className="mt-0.5 truncate text-xs text-muted-foreground">
                          {tgCount > 0 ? `${tgCount} 个频道监听中` : '点击添加 TG 频道与账号'}
                        </div>
                      </div>
                      <span className="inline-flex shrink-0 items-center gap-1.5 text-xs text-muted-foreground">
                        <StatusDot tone={tgCount > 0 ? 'ok' : 'off'} />
                        <ChevronRight className="size-4 text-faint" />
                      </span>
                    </button>

                    <div className="flex items-center gap-3 px-3.5 py-3">
                      <button
                        type="button"
                        onClick={() => { setOpenAddWebSite(false); setOpenImportWebSite(false); selectSection('channel_bt'); }}
                        className="flex min-w-0 flex-1 items-center gap-3 text-left"
                      >
                        <div className="grid size-8 shrink-0 place-items-center rounded-lg bg-primary/12 text-primary-ink">
                          <Globe className="size-4" />
                        </div>
                        <div className="min-w-0 flex-1">
                          <div className="text-[13.5px] font-medium text-foreground">网页资源站</div>
                          <div className="mt-0.5 truncate text-xs text-muted-foreground">
                            {btEnabled
                              ? (wsCounts.total > 0
                                  ? `已开启 · ${wsCounts.enabled} 个站点${wsCounts.total > wsCounts.enabled ? `（共 ${wsCounts.total}）` : ''}`
                                  : '已开启 · 尚未添加站点')
                              : (wsCounts.total > 0 ? `已关闭 · 已配置 ${wsCounts.total} 个站点` : '支持自定义 YAML 站点与仓库链接导入')}
                          </div>
                        </div>
                      </button>
                      <Switch
                        checked={btEnabled}
                        disabled={busy}
                        aria-label="开启或关闭网页资源站"
                        onCheckedChange={(v) => void toggleBtbtla(v)}
                      />
                    </div>

                    {externalChannels.map((ext) => {
                      const extCfg = obj(plugins[ext.name]);
                      const extOn = typeof extCfg.enabled === 'boolean' ? extCfg.enabled : ext.enabled;
                      const missingSec = (ext.secrets ?? []).find((s) => !data.secrets[s.key]?.set);
                      return (
                        <div key={ext.name} className="flex items-center gap-3 px-3.5 py-3">
                          <button
                            type="button"
                            onClick={() => selectSection(`ext:${ext.name}`)}
                            className="flex min-w-0 flex-1 items-center gap-3 text-left"
                          >
                            <div className="grid size-8 shrink-0 place-items-center rounded-lg bg-primary/12 text-primary-ink">
                              <Plug className="size-4" />
                            </div>
                            <div className="min-w-0 flex-1">
                              <div className="text-[13.5px] font-medium text-foreground">{ext.label}</div>
                              <div className="mt-0.5 truncate text-xs text-muted-foreground">
                                {extOn
                                  ? (missingSec ? `待填 ${missingSec.label}` : '已开启 · 外部扩展渠道')
                                  : (ext.description || '外部扩展资源渠道')}
                              </div>
                            </div>
                          </button>
                          <Switch
                            checked={extOn}
                            disabled={busy}
                            aria-label={`开启或关闭 ${ext.label}`}
                            onCheckedChange={(v) => void toggleExternalPlugin(ext.name, ext.label, v)}
                          />
                        </div>
                      );
                    })}

                    <div className="grid grid-cols-2 divide-x divide-border/70">
                      <button
                        type="button"
                        onClick={() => { setTgSub('rules'); selectSection('channel_tg'); }}
                        className="press flex items-center justify-center gap-1.5 px-3 py-2.5 text-xs font-medium text-primary-ink transition-colors hover:bg-accent/40"
                      >
                        <Plus className="size-3.5" />
                        <span>接入 TG 频道</span>
                      </button>
                      <button
                        type="button"
                        onClick={() => { setOpenAddWebSite(false); setOpenImportWebSite(true); selectSection('channel_bt'); }}
                        className="press flex items-center justify-center gap-1.5 px-3 py-2.5 text-xs font-medium text-primary-ink transition-colors hover:bg-accent/40"
                      >
                        <Link2 className="size-3.5" />
                        <span>导入资源源</span>
                      </button>
                    </div>
                  </div>
                </section>

                {/* 3. 网盘与整理 */}
                <section>
                  <div className="mb-1.5 px-1 text-[11.5px] font-medium text-muted-foreground">网盘与整理</div>
                  <div className="divide-y divide-border/70 overflow-hidden rounded-2xl border border-border/80 bg-card/85">
                    <button
                      type="button"
                      onClick={() => selectSection('storage_115')}
                      className="press flex w-full items-center gap-3 px-3.5 py-3 text-left transition-colors hover:bg-accent/40"
                    >
                      <div className="grid size-8 shrink-0 place-items-center rounded-lg bg-primary/12 text-primary-ink">
                        <HardDrive className="size-4" />
                      </div>
                      <div className="min-w-0 flex-1">
                        <div className="text-[13.5px] font-medium text-foreground">115 网盘</div>
                        <div className="mt-0.5 truncate text-xs text-muted-foreground">扫码登录、保存目录与限速</div>
                      </div>
                      <span className="inline-flex shrink-0 items-center gap-1.5 text-xs text-muted-foreground">
                        <StatusDot tone={p115Badge.tone} />
                        <span>{p115Badge.label}</span>
                        <ChevronRight className="size-4 text-faint" />
                      </span>
                    </button>

                    <div className="flex items-center gap-3 px-3.5 py-3">
                      <button
                        type="button"
                        onClick={() => selectSection('organizer')}
                        className="flex min-w-0 flex-1 items-center gap-3 text-left"
                      >
                        <div className="grid size-8 shrink-0 place-items-center rounded-lg bg-primary/12 text-primary-ink">
                          <FolderCog className="size-4" />
                        </div>
                        <div className="min-w-0 flex-1">
                          <div className="text-[13.5px] font-medium text-foreground">文件自动整理</div>
                          <div className="mt-0.5 truncate text-xs text-muted-foreground">重命名归档、分类落盘与本地去重</div>
                        </div>
                      </button>
                      <Switch
                        checked={orgEnabled}
                        disabled={busy}
                        aria-label="开启或关闭文件自动整理"
                        onCheckedChange={(v) => void toggleOrganizer(v)}
                      />
                    </div>
                  </div>
                </section>

                {/* 4. 外部服务（独立拎出，不再埋在高级菜单里） */}
                <section>
                  <div className="mb-1.5 px-1 text-[11.5px] font-medium text-muted-foreground">外部服务</div>
                  <div className="divide-y divide-border/70 overflow-hidden rounded-2xl border border-border/80 bg-card/85">
                    <button
                      type="button"
                      onClick={() => selectSection('media_server')}
                      className="press flex w-full items-center gap-3 px-3.5 py-3 text-left transition-colors hover:bg-accent/40"
                    >
                      <div className="grid size-8 shrink-0 place-items-center rounded-lg bg-primary/12 text-primary-ink">
                        <Clapperboard className="size-4" />
                      </div>
                      <div className="min-w-0 flex-1">
                        <div className="text-[13.5px] font-medium text-foreground">媒体服务器</div>
                        <div className="mt-0.5 truncate text-xs text-muted-foreground">Jellyfin / Emby 观看记录与自动清理</div>
                      </div>
                      <span className="inline-flex shrink-0 items-center gap-1.5 text-xs text-muted-foreground">
                        {mediaServerBadge ? (
                          <>
                            <StatusDot tone={mediaServerBadge.tone} />
                            <span>{mediaServerBadge.label}</span>
                          </>
                        ) : null}
                        <ChevronRight className="size-4 text-faint" />
                      </span>
                    </button>

                    <button
                      type="button"
                      onClick={() => selectSection('ai_proxy')}
                      className="press flex w-full items-center gap-3 px-3.5 py-3 text-left transition-colors hover:bg-accent/40"
                    >
                      <div className="grid size-8 shrink-0 place-items-center rounded-lg bg-primary/12 text-primary-ink">
                        <Sparkles className="size-4" />
                      </div>
                      <div className="min-w-0 flex-1">
                        <div className="text-[13.5px] font-medium text-foreground">AI / TMDB 与代理</div>
                        <div className="mt-0.5 truncate text-xs text-muted-foreground">大模型识别、TMDB 元数据与网络代理</div>
                      </div>
                      <span className="inline-flex shrink-0 items-center gap-1.5 text-xs text-muted-foreground">
                        {aiProxyBadge ? (
                          <>
                            <StatusDot tone={aiProxyBadge.tone} />
                            <span>{aiProxyBadge.label}</span>
                          </>
                        ) : null}
                        <ChevronRight className="size-4 text-faint" />
                      </span>
                    </button>
                  </div>
                </section>

                {/* 5. 外观与运维 */}
                <section>
                  <div className="mb-1.5 px-1 text-[11.5px] font-medium text-muted-foreground">外观与运维</div>
                  <div className="overflow-hidden rounded-2xl border border-border/80 bg-card/85">
                    <button
                      type="button"
                      onClick={() => selectSection('appearance_system')}
                      className="press flex w-full items-center gap-3 px-3.5 py-3 text-left transition-colors hover:bg-accent/40"
                    >
                      <div className="grid size-8 shrink-0 place-items-center rounded-lg bg-primary/12 text-primary-ink">
                        <SlidersHorizontal className="size-4" />
                      </div>
                      <div className="min-w-0 flex-1">
                        <div className="text-[13.5px] font-medium text-foreground">外观、日志与系统</div>
                        <div className="mt-0.5 truncate text-xs text-muted-foreground">主题切换、运行日志、更新与专家参数</div>
                      </div>
                      <ChevronRight className="size-4 shrink-0 text-faint" />
                    </button>
                  </div>
                </section>
              </div>
            )
          ) : (
            /* ========== 桌面端（lg+）：顶部 4 档总控 + 左 4 分组导航 + 右配置内容 ========== */
            <div className="space-y-5">
              <PresetModeCard
                config={config}
                busy={busy}
                onSelectPreset={(id) => void handleSelectPreset(id)}
              />

              <div className="grid gap-6 lg:grid-cols-[248px_minmax(0,1fr)]">
                <aside className="lg:sticky lg:top-[4.5rem] lg:self-start">
                  <nav aria-label="设置分组" className="space-y-4">
                    {SETTINGS_GROUPS.map((group) => {
                      const items = group.id === 'channels'
                        ? [
                            ...group.items,
                            ...externalChannels.map((ext) => ({
                              id: `ext:${ext.name}` as SettingsSectionId,
                              label: ext.label,
                              subtitle: ext.description,
                              icon: Plug,
                              dirtyPaths: [`plugins.${ext.name}`, 'sources'],
                            })),
                          ]
                        : group.items;
                      return (
                        <div key={group.id}>
                          <div className="mb-1.5 px-2.5 text-[11px] font-medium tracking-wide text-faint">
                            {group.title}
                          </div>
                          <div className="space-y-0.5">
                            {items.map((item) => {
                              const Icon = item.icon;
                              const status = getSectionStatus(item.id, config, data.secrets, p115Conn, catalog);
                              const isDirty = item.dirtyPaths.some(changed);
                              const active = activeSection === item.id;
                              return (
                                <button
                                  key={item.id}
                                  type="button"
                                  onClick={() => selectSection(item.id)}
                                  className={cn(
                                    'press flex w-full items-center gap-2.5 rounded-xl px-2.5 py-2.5 text-left text-[13px] transition-colors',
                                    active
                                      ? 'bg-accent font-semibold text-foreground shadow-[inset_0_0_0_1px_var(--line)]'
                                      : 'text-muted-foreground hover:bg-accent/55 hover:text-foreground',
                                  )}
                                >
                                  <Icon className={cn('size-4 shrink-0', active ? 'text-primary-ink' : 'text-muted-foreground')} strokeWidth={1.8} />
                                  <span className="min-w-0 flex-1 truncate">{item.label}</span>
                                  {isDirty ? (
                                    <span className="size-1.5 shrink-0 rounded-full bg-warning" title="有未保存修改" />
                                  ) : status ? (
                                    <span className="inline-flex shrink-0 items-center gap-1.5 text-[11px] text-faint">
                                      <StatusDot tone={status.tone} />
                                      <span className="max-w-[84px] truncate">{status.label}</span>
                                    </span>
                                  ) : null}
                                </button>
                              );
                            })}
                          </div>
                        </div>
                      );
                    })}
                  </nav>
                </aside>

                <div className="min-w-0">
                  <Suspense fallback={<SectionLoading />}>
                    {activeSection ? renderActiveSection(activeSection) : null}
                  </Suspense>
                </div>
              </div>
            </div>
          )}
        </>
      ) : null}
    </ConfigFrame>
  );
}
