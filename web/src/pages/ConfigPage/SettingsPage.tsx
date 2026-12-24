/** 设置页（系统设置式分组流）：桌面左侧 4 大分组导航，手机原生分组列表 → 子页，彻底告别 3×3 九宫格墙。 */
import {
  ArrowLeft, ChartColumn, CheckCircle2, ChevronRight, Circle, Rocket, ScrollText, Sparkles, X,
} from 'lucide-react';
import { useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import { useMediaQuery } from '@/hooks/useMediaQuery';
import { cn } from '@/lib/utils';
import { obj, rows, type Obj } from '@/lib/values';
import { AppearanceTab } from './AppearanceTab';
import { BasicTab } from './BasicTab';
import { ConfigFrame } from './ConfigFrame';
import { ConnectionsTab } from './ConnectionsTab';
import {
  BtbtlaSettingsSection,
  LocalLibrarySettingsSection,
  OrganizerSettingsSection,
  MorePluginsSection,
} from './PluginSectionPanel';
import { ProxyTab } from './ProxyTab';
import { RecognitionTab } from './RecognitionTab';
import { ServicesTab, SystemTab, TelegramTab } from './ServiceTabs';
import {
  ALL_SETTINGS_ITEMS,
  DEFAULT_DESKTOP_SECTION,
  getSectionStatus,
  resolveRequestedSection,
  SETTINGS_GROUPS,
  type SettingsSectionId,
} from './settingsNav';
import { CONFIG_SECTIONS, sourceBots, SYSTEM_KEYS } from './shared';
import { SourcesTab } from './SourcesTab';
import { useConfigDraft } from './useConfigDraft';
import { YysubTab } from './YysubTab';

const SETTINGS_KEYS = [...SYSTEM_KEYS, 'plugins'];
const ONBOARDING_DISMISSED_KEY = 'reelay-onboarding-dismissed';

function readDismissed(): boolean {
  try {
    return localStorage.getItem(ONBOARDING_DISMISSED_KEY) === '1';
  } catch {
    return false;
  }
}

function saveDismissed() {
  try {
    localStorage.setItem(ONBOARDING_DISMISSED_KEY, '1');
  } catch {
    // 忽略无痕模式存储失败
  }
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

/** 顶部极简「新手 3 步跑通」清单：全部完成后自动收起，也可以手动点 × 关闭。 */
function OnboardingBanner({
  config,
  p115Connected,
  onJump,
}: {
  config: Obj;
  p115Connected: boolean;
  onJump: (id: SettingsSectionId) => void;
}) {
  const [dismissed, setDismissed] = useState(readDismissed);
  if (dismissed) return null;

  const plugins = obj(config.plugins);
  const hasChannel =
    rows(config.sources).length > 0
    || obj(plugins.web_sources).enabled === true
    || obj(config.yysub).enabled === true;
  const saveDirs = obj(config.save_dirs);
  const hasDir = Object.values(saveDirs).some((v) => typeof v === 'string' && v.trim() !== '' && v.trim() !== '0');

  const steps: Array<{ key: string; label: string; done: boolean; target: SettingsSectionId }> = [
    { key: '115', label: '① 连接 115 网盘', done: p115Connected, target: 'storage_115' },
    { key: 'ch', label: '② 开启资源渠道', done: hasChannel, target: 'channel_tg' },
    { key: 'dir', label: '③ 确认保存目录', done: hasDir, target: 'storage_115' },
  ];
  if (steps.every((s) => s.done)) return null;

  return (
    <div className="mb-5 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-primary/25 bg-primary/8 px-4 py-3 text-xs">
      <div className="flex flex-wrap items-center gap-2 sm:gap-3">
        <span className="inline-flex items-center gap-1.5 font-semibold text-primary-ink">
          <Rocket className="size-3.5" />
          新手 3 步跑通
        </span>
        <div className="flex flex-wrap items-center gap-1.5">
          {steps.map((step) => (
            <button
              key={step.key}
              type="button"
              onClick={() => onJump(step.target)}
              className={cn(
                'press inline-flex items-center gap-1 rounded-full px-2.5 py-1 font-medium transition-colors',
                step.done
                  ? 'bg-success/15 text-success-ink'
                  : 'bg-card text-foreground shadow-btn hover:bg-accent',
              )}
            >
              {step.done ? <CheckCircle2 className="size-3" /> : <Circle className="size-3 text-muted-foreground" />}
              {step.label}
            </button>
          ))}
        </div>
      </div>
      <button
        type="button"
        aria-label="隐藏引导条"
        onClick={() => { setDismissed(true); saveDismissed(); }}
        className="press rounded-md p-1 text-muted-foreground hover:bg-card hover:text-foreground"
      >
        <X className="size-3.5" />
      </button>
    </div>
  );
}

/** 二级轻切换条（如 Telegram 下的「群组与规则 | 账号与 Bot」、115 下的「登录与限速 | 保存目录」）。 */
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
    <div className="inline-flex rounded-lg border border-border/80 bg-muted/60 p-0.5 text-xs">
      {options.map((opt) => (
        <button
          key={opt.value}
          type="button"
          onClick={() => onChange(opt.value)}
          className={cn(
            'press rounded-md px-3 py-1.5 font-medium transition-colors',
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

export default function SettingsPage() {
  const [search, setSearch] = useSearchParams();
  const isMobile = useMediaQuery('(max-width: 1023px)');

  const requestedSection = resolveRequestedSection(search);
  const activeSection: SettingsSectionId = requestedSection ?? DEFAULT_DESKTOP_SECTION;
  const showMobileList = isMobile && requestedSection === null;

  const [tgSub, setTgSub] = useState<'rules' | 'account'>(() =>
    search.get('tab') === 'telegram' ? 'account' : 'rules',
  );
  const [storageSub, setStorageSub] = useState<'p115' | 'dirs' | null>(() =>
    search.get('tab') === 'connections' ? 'p115' : search.get('tab') === 'common' ? 'dirs' : null,
  );

  const openSection = (id: SettingsSectionId) => {
    setSearch((prev) => {
      const next = new URLSearchParams(prev);
      next.delete('tab');
      next.delete('channel');
      next.set('section', id);
      return next;
    }, { replace: false });
  };

  const backToMobileList = () => {
    setSearch((prev) => {
      const next = new URLSearchParams(prev);
      next.delete('section');
      next.delete('tab');
      next.delete('channel');
      return next;
    }, { replace: false });
  };

  const draft = useConfigDraft(SETTINGS_KEYS);
  const { data, config, setField, update } = draft;
  const dirtySections = CONFIG_SECTIONS.filter((s) => s.paths.some(draft.changed));
  const catalog = data?.extensions ?? null;
  const secretProps = data ? { secrets: data.secrets, onSecrets: draft.setSecrets } : null;

  const isSectionDirty = (paths: string[]) => paths.some((p) => draft.changed(p));
  const currentMeta = ALL_SETTINGS_ITEMS.find((item) => item.id === activeSection);

  const sourcesList = rows(config.sources);
  const hasBtRule = sourcesList.some((src) => sourceBots(src).some((b) => b.toLowerCase() === 'btbtla'));
  const createBtRule = () => {
    if (!hasBtRule) {
      update('sources', [...sourcesList, { bot: 'btbtla' }]);
      toast.success('已为「btbtla」新建渠道规则卡片，请调整保存目录或放行方式后点底部保存');
    }
    setTgSub('rules');
    openSection('channel_tg');
  };

  const p115Connected = data?.connections.p115?.status === 'connected';
  const effectiveStorageSub: 'p115' | 'dirs' = storageSub ?? (p115Connected ? 'dirs' : 'p115');

  const renderSectionContent = () => {
    if (!data || !secretProps) return null;
    switch (activeSection) {
      case 'channel_tg':
        return (
          <div className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <SubSwitch
                value={tgSub}
                onChange={setTgSub}
                options={[
                  { value: 'rules', label: '群组与渠道规则' },
                  { value: 'account', label: 'Telegram 账号与控制 Bot' },
                ]}
              />
              <span className="text-xs text-muted-foreground">
                {tgSub === 'rules'
                  ? '管理 TG 频道/群组监听，以及 btbtla / yysub 专属目录与放行规则'
                  : '配置 Telegram API 凭证、扫码登录与控制 Bot 推送'}
              </span>
            </div>
            {tgSub === 'rules'
              ? <SourcesTab config={config} catalog={catalog} update={update} />
              : <TelegramTab config={config} setField={setField} {...secretProps} />}
          </div>
        );

      case 'channel_bt':
        return (
          <BtbtlaSettingsSection
            config={config}
            saved={data.config}
            update={update}
            hasBtRule={hasBtRule}
            onCreateBtRule={createBtRule}
          />
        );

      case 'channel_yysub':
        return (
          <YysubTab
            config={config}
            saved={data.config}
            setField={setField}
            update={update}
            onGoRules={() => { setTgSub('rules'); openSection('channel_tg'); }}
            {...secretProps}
            pendingSecrets={draft.pendingSecrets}
            setPendingSecret={draft.setPendingSecret}
          />
        );

      case 'storage_115':
        return (
          <div className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <SubSwitch
                value={effectiveStorageSub}
                onChange={setStorageSub}
                options={[
                  { value: 'dirs', label: '保存目录与默认规则' },
                  { value: 'p115', label: '115 扫码登录与限速' },
                ]}
              />
              <span className="text-xs text-muted-foreground">
                {effectiveStorageSub === 'dirs'
                  ? '设置电影/剧集/动漫在 115 中的目标文件夹、默认确认方式与转发'
                  : '管理 115 网盘扫码凭证、请求限速与其他连接健康状态'}
              </span>
            </div>
            {effectiveStorageSub === 'dirs' ? (
              <BasicTab
                config={config}
                catalog={catalog}
                update={update}
                setField={setField}
                dirNames={draft.dirNames}
                rememberDir={draft.rememberDir}
                dirty={draft.dirty}
                applySections={draft.applySections}
              />
            ) : (
              <ConnectionsTab connections={data.connections} config={config} setField={setField} />
            )}
          </div>
        );

      case 'rules_quality':
        return <RecognitionTab config={config} setField={setField} />;

      case 'organizer':
        return <OrganizerSettingsSection config={config} saved={data.config} update={update} />;

      case 'local_library':
        return <LocalLibrarySettingsSection config={config} saved={data.config} update={update} />;

      case 'ai_tmdb':
        return (
          <ServicesTab
            config={config}
            saved={data.config}
            setField={setField}
            {...secretProps}
            pendingSecrets={draft.pendingSecrets}
            setPendingSecret={draft.setPendingSecret}
          />
        );

      case 'proxy':
        return (
          <ProxyTab
            config={config}
            saved={data.config}
            setField={setField}
            {...secretProps}
            pendingSecrets={draft.pendingSecrets}
            setPendingSecret={draft.setPendingSecret}
          />
        );

      case 'appearance':
        return <AppearanceTab />;

      case 'plugins_more':
        return <MorePluginsSection catalog={catalog} config={config} update={update} />;

      case 'system':
        return (
          <div className="space-y-5">
            {/* 常用运维快捷入口，不再藏在「更多」角落 */}
            <div className="grid gap-3 sm:grid-cols-3">
              {[
                { to: '/logs', title: '运行日志', desc: '实时查看后台抓取与转存日志', icon: ScrollText },
                { to: '/stats', title: '数据统计', desc: '查看入库量、来源质量与 AI 消耗', icon: ChartColumn },
                { to: '/update', title: '版本更新', desc: '检查版本与查看更新说明', icon: Sparkles },
              ].map((card) => {
                const Icon = card.icon;
                return (
                  <Link
                    key={card.to}
                    to={card.to}
                    className="press flex items-center gap-3 rounded-xl border border-border/70 bg-card/80 p-3.5 shadow-card hover:border-primary/40"
                  >
                    <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-primary/12 text-primary-ink">
                      <Icon className="size-4" />
                    </span>
                    <div className="min-w-0 flex-1">
                      <div className="text-[13.5px] font-semibold">{card.title}</div>
                      <p className="truncate text-xs text-muted-foreground">{card.desc}</p>
                    </div>
                    <ChevronRight className="size-4 shrink-0 text-muted-foreground/60" />
                  </Link>
                );
              })}
            </div>
            <SystemTab config={config} setField={setField} {...secretProps} />
          </div>
        );
    }
  };

  return (
    <ConfigFrame
      draft={draft}
      title={showMobileList ? '设置' : (isMobile && currentMeta ? currentMeta.label : '设置')}
      description={
        showMobileList
          ? '按使用场景分组管理渠道、115 网盘、整理与服务；修改后在底部统一保存。'
          : (isMobile && currentMeta
            ? currentMeta.subtitle
            : '按使用场景分组管理资源渠道、网盘整理与系统服务；常规项在底部统一保存，密钥与外观立即生效。')
      }
      dirtyLabels={dirtySections.map((s) => s.label)}
      onSave={() => void draft.save('设置已保存并立即生效')}
    >
      {data && secretProps ? (
        <>
          <OnboardingBanner
            config={config}
            p115Connected={p115Connected}
            onJump={(target) => {
              if (target === 'storage_115' && !p115Connected) setStorageSub('p115');
              openSection(target);
            }}
          />

          {/* 移动端：系统设置式分组列表（一级目录） */}
          {showMobileList ? (
            <div className="space-y-5 lg:hidden">
              {SETTINGS_GROUPS.map((group) => (
                <section key={group.id} className="space-y-2">
                  <h2 className="px-1 text-xs font-semibold tracking-wide text-muted-foreground">
                    {group.title}
                  </h2>
                  <div className="overflow-hidden rounded-xl border border-border/70 glass-panel shadow-card divide-y divide-border/60">
                    {group.items.map((item) => {
                      const Icon = item.icon;
                      const badge = getSectionStatus(item.id, { config, connections: data.connections, secrets: data.secrets });
                      const dirty = isSectionDirty(item.dirtyPaths);
                      return (
                        <button
                          key={item.id}
                          type="button"
                          onClick={() => openSection(item.id)}
                          className="press flex w-full items-center gap-3 px-4 py-3.5 text-left transition-colors hover:bg-accent/50"
                        >
                          <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-muted/80 text-primary-ink">
                            <Icon className="size-4" />
                          </span>
                          <div className="min-w-0 flex-1">
                            <div className="flex items-center gap-1.5">
                              <span className="truncate text-[14px] font-medium text-foreground">{item.label}</span>
                              {dirty ? <span className="size-1.5 shrink-0 rounded-full bg-warning" aria-label="有未保存修改" /> : null}
                            </div>
                            <p className="mt-0.5 truncate text-xs text-muted-foreground">{item.subtitle}</p>
                          </div>
                          <div className="flex shrink-0 items-center gap-2">
                            {badge ? (
                              <span className="inline-flex items-center gap-1.5 text-xs text-muted-foreground">
                                <StatusDot tone={badge.tone} />
                                <span className="max-w-[92px] truncate">{badge.text}</span>
                              </span>
                            ) : null}
                            <ChevronRight className="size-4 text-muted-foreground/60" />
                          </div>
                        </button>
                      );
                    })}
                  </div>
                </section>
              ))}
            </div>
          ) : (
            <div className="flex flex-col gap-5 lg:flex-row lg:items-start">
              {/* 移动端二级子页返回条 */}
              {isMobile ? (
                <div className="flex items-center justify-between lg:hidden">
                  <Button type="button" variant="ghost" size="sm" className="-ml-2 text-muted-foreground" onClick={backToMobileList}>
                    <ArrowLeft className="size-4" />
                    返回全部设置
                  </Button>
                </div>
              ) : null}

              {/* 桌面端左侧 4 大分组目录栏 */}
              <aside className="hidden w-64 shrink-0 space-y-5 lg:sticky lg:top-20 lg:block" aria-label="设置分组导航">
                {SETTINGS_GROUPS.map((group) => (
                  <div key={group.id} className="space-y-1">
                    <div className="px-2.5 text-[11.5px] font-semibold tracking-wide text-muted-foreground">
                      {group.title}
                    </div>
                    <div className="space-y-0.5">
                      {group.items.map((item) => {
                        const Icon = item.icon;
                        const active = activeSection === item.id;
                        const badge = getSectionStatus(item.id, { config, connections: data.connections, secrets: data.secrets });
                        const dirty = isSectionDirty(item.dirtyPaths);
                        return (
                          <button
                            key={item.id}
                            type="button"
                            onClick={() => openSection(item.id)}
                            aria-current={active ? 'page' : undefined}
                            className={cn(
                              'press flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-left text-[13px] transition-colors',
                              active
                                ? 'bg-card font-semibold text-foreground shadow-btn ring-1 ring-border/70'
                                : 'text-muted-foreground hover:bg-accent/60 hover:text-foreground',
                            )}
                          >
                            <Icon className={cn('size-4 shrink-0', active ? 'text-primary-ink' : 'text-muted-foreground')} />
                            <span className="min-w-0 flex-1 truncate">{item.label}</span>
                            {dirty ? (
                              <span className="size-1.5 shrink-0 rounded-full bg-warning" title="有未保存修改" />
                            ) : badge ? (
                              <StatusDot tone={badge.tone} />
                            ) : null}
                          </button>
                        );
                      })}
                    </div>
                  </div>
                ))}
              </aside>

              {/* 右侧主内容区 */}
              <div className="min-w-0 flex-1">
                {renderSectionContent()}
              </div>
            </div>
          )}
        </>
      ) : null}
    </ConfigFrame>
  );
}
