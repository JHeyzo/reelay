/** 在设置页内直接承载高频插件（文件重命名整理、本地库去重、BT影视、日报与其余插件），避免用户去「更多 → 扩展插件」翻找。 */
import { ArrowRight, FolderSync, Globe, HardDrive, Puzzle } from 'lucide-react';
import { Link } from 'react-router-dom';
import { Panel } from '@/components/app/Panel';
import { Button } from '@/components/ui/button';
import { Switch } from '@/components/ui/switch';
import type { IExtension } from '@/lib/types';
import { getPath, obj, setPath, text, type Obj } from '@/lib/values';
import { LocalLibraryEditor } from '@/plugins/local_library/LocalLibraryEditor';
import { OrganizerEditor } from '@/plugins/organizer/OrganizerEditor';
import { WebSourcesEditor } from '@/plugins/web_sources/WebSourcesEditor';
import { SwitchRow } from './fields';
import { isEnabled, type Catalog } from './shared';

interface PluginSectionProps {
  config: Obj;
  saved: Obj;
  update: (key: string, value: unknown) => void;
}

function usePluginSection(config: Obj, saved: Obj, update: (key: string, value: unknown) => void, name: string, defaultEnabled: boolean) {
  const plugins = obj(config.plugins);
  const savedPlugins = obj(saved.plugins);
  const section = obj(plugins[name]);
  const savedSection = obj(savedPlugins[name]);
  const enabled = typeof section.enabled === 'boolean' ? section.enabled : defaultEnabled;
  const setSection = (updater: (cur: Obj) => Obj) => {
    const next = updater(section);
    update('plugins', { ...plugins, [name]: next });
  };
  return { section, savedSection, enabled, setSection };
}

/** 设置 → 资源渠道 → 网页资源站（自定义 RSS / HTML 站点抓取与仓库链接导入） */
export function BtbtlaSettingsSection({
  config,
  saved,
  update,
  initialAddOpen = false,
  initialImportOpen = false,
  hasRepoToken = false,
  onConfigMutated,
  onOpenExternalPlugin,
}: PluginSectionProps & {
  initialAddOpen?: boolean;
  initialImportOpen?: boolean;
  hasRepoToken?: boolean;
  onConfigMutated?: () => void;
  onOpenExternalPlugin?: (pluginName: string) => void;
}) {
  const { section, savedSection, enabled, setSection } = usePluginSection(config, saved, update, 'web_sources', false);
  return (
    <Panel
      icon={Globe}
      title="网页资源站与源包导入"
      description="支持直接从仓库链接导入或上传自定义 YAML 站点与外部资源插件，定时抓取与聚合搜片独立控制。"
      actions={(
        <div className="flex items-center gap-2 text-xs">
          <span className="text-muted-foreground">{enabled ? '已开启' : '已关闭'}</span>
          <Switch
            checked={enabled}
            aria-label="开启网页资源站自动抓取"
            onCheckedChange={(checked) => setSection((cur) => ({ ...cur, enabled: checked }))}
          />
        </div>
      )}
      bodyClassName="p-4 sm:p-5"
    >
      <WebSourcesEditor
        section={section}
        savedSection={savedSection}
        setSection={setSection}
        initialAddOpen={initialAddOpen}
        initialImportOpen={initialImportOpen}
        hasRepoToken={hasRepoToken}
        onConfigMutated={onConfigMutated}
        onOpenExternalPlugin={onOpenExternalPlugin}
      />
    </Panel>
  );
}

/** 设置 → 网盘与整理 → 文件重命名整理（原「扩展插件 → 媒体库整理」） */
export function OrganizerSettingsSection({ config, saved, update }: PluginSectionProps) {
  const { section, savedSection, enabled, setSection } = usePluginSection(config, saved, update, 'organizer', true);
  return (
    <Panel
      icon={FolderSync}
      title="文件重命名整理"
      description="转存到 115 后自动按 Jellyfin / Emby / Infuse 规范重命名、分季建目录，并按题材进行二级分类。"
      actions={(
        <div className="flex items-center gap-2 text-xs">
          <span className="text-muted-foreground">{enabled ? '已开启' : '已关闭'}</span>
          <Switch
            checked={enabled}
            aria-label="开启文件重命名整理"
            onCheckedChange={(checked) => setSection((cur) => ({ ...cur, enabled: checked }))}
          />
        </div>
      )}
      bodyClassName="p-4 sm:p-5"
    >
      <OrganizerEditor section={section} savedSection={savedSection} setSection={setSection} />
    </Panel>
  );
}

/** 设置 → 网盘与整理 → 本地库去重（原「扩展插件 → 本地影视库索引」） */
export function LocalLibrarySettingsSection({ config, saved, update }: PluginSectionProps) {
  const { section, savedSection, enabled, setSection } = usePluginSection(config, saved, update, 'local_library', false);
  return (
    <Panel
      icon={HardDrive}
      title="本地库去重"
      description="扫描本地影视目录（支持视频文件、.strm 与 NFO），避免重复转存已有剧集，并支持更高画质洗版提醒。"
      actions={(
        <div className="flex items-center gap-2 text-xs">
          <span className="text-muted-foreground">{enabled ? '已开启' : '已关闭'}</span>
          <Switch
            checked={enabled}
            aria-label="开启本地库去重"
            onCheckedChange={(checked) => setSection((cur) => ({ ...cur, enabled: checked }))}
          />
        </div>
      )}
      bodyClassName="p-4 sm:p-5"
    >
      <LocalLibraryEditor section={section} savedSection={savedSection} setSection={setSection} />
    </Panel>
  );
}

const PROMOTED_PLUGINS = new Set(['organizer', 'local_library', 'web_sources']);

/** 设置 → 系统与外观 → 日报与更多插件 */
export function MorePluginsSection({
  catalog,
  config,
  update,
}: {
  catalog: Catalog | null;
  config: Obj;
  update: (key: string, value: unknown) => void;
}) {
  const plugins = obj(config.plugins);
  const items: IExtension[] = [
    ...(catalog?.hooks ?? []),
    ...(catalog?.events ?? []),
  ].filter((ext) => !PROMOTED_PLUGINS.has(ext.name));

  const setPluginBool = (extName: string, key: string, value: boolean) => {
    const next = setPath(config, `plugins.${extName}.${key}`, value);
    update('plugins', obj(next.plugins));
  };

  return (
    <div className="space-y-4">
      <Panel
        icon={Puzzle}
        title="日报与更多插件"
        description="高频的文件重命名整理、本地库去重与网页资源站已直接移入「资源渠道」和「网盘与整理」；这里是其余辅助扩展开关。"
        actions={(
          <Button asChild variant="outline" size="sm">
            <Link to="/extensions">高级扩展视图<ArrowRight className="size-3.5" /></Link>
          </Button>
        )}
        bodyClassName="p-4 sm:p-5"
      >
        <div className="space-y-3">
          {items.map((ext) => {
            const enabled = isEnabled(ext, plugins);
            return (
              <div key={ext.name} className="rounded-lg border border-border/70 bg-background/50 p-3.5 space-y-2.5">
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0">
                    <div className="text-[13.5px] font-medium">{ext.label}</div>
                    <p className="mt-0.5 text-xs leading-5 text-muted-foreground">{ext.description}</p>
                  </div>
                  <Switch
                    checked={enabled}
                    aria-label={`${enabled ? '关闭' : '开启'} ${ext.label}`}
                    onCheckedChange={(checked) => setPluginBool(ext.name, 'enabled', checked)}
                  />
                </div>
                {enabled && ext.fields.length > 0 ? (
                  <div className="space-y-2 border-t border-border/60 pt-2.5">
                    {ext.fields
                      .filter((f) => f.type === 'boolean')
                      .map((f) => {
                        const fieldKey = f.path.replace(/^plugins\.[^.]+\./, '');
                        const cur = getPath(config, f.path);
                        return (
                          <SwitchRow
                            key={f.path}
                            className="bg-card"
                            title={f.label}
                            checked={Boolean(cur ?? f.default)}
                            onCheckedChange={(v) => setPluginBool(ext.name, fieldKey, v)}
                          />
                        );
                      })}
                    {ext.fields.some((f) => f.type !== 'boolean') ? (
                      <p className="text-[11.5px] text-muted-foreground">
                        更多参数可在{' '}
                        <Link to="/extensions" className="text-primary-ink hover:underline">
                          高级扩展视图（{text(ext.label)}）
                        </Link>{' '}
                        中调整。
                      </p>
                    ) : null}
                  </div>
                ) : null}
              </div>
            );
          })}
        </div>
      </Panel>
    </div>
  );
}
