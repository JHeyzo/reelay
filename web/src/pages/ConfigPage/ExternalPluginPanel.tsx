/** 通用外部资源插件设置面板：根据插件声明的 ui_secrets / ui_fields / ui_action_buttons 自动渲染配置与测试按钮。 */
import { Loader2, Play, Plug, Trash2 } from 'lucide-react';
import { useState } from 'react';
import { toast } from 'sonner';
import { configApi } from '@/api/config';
import { sourcesImportApi } from '@/api/search';
import { Field } from '@/components/app/Field';
import { Panel } from '@/components/app/Panel';
import { Select } from '@/components/app/Select';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Switch } from '@/components/ui/switch';
import { confirmDialog } from '@/lib/confirm';
import type { IExtension, ISecretStatus } from '@/lib/types';
import { cn, errorMessage } from '@/lib/utils';
import { getPath, numberOrBlank, obj, setPath, text, type Obj } from '@/lib/values';
import { SecretField } from './SecretField';

export function ExternalPluginPanel({
  extension,
  config,
  update,
  secrets,
  onSecrets,
  pendingSecrets,
  onUninstalled,
}: {
  extension: IExtension;
  config: Obj;
  update: (key: string, value: unknown) => void;
  secrets: ISecretStatus;
  onSecrets: (next: ISecretStatus) => void;
  pendingSecrets?: Record<string, string>;
  setPendingSecret?: (name: string, value: string) => void;
  onUninstalled?: () => void;
}) {
  const [runningAction, setRunningAction] = useState<string | null>(null);
  const [actionOutput, setActionOutput] = useState<{ label: string; ok: boolean; text: string } | null>(null);
  const [uninstalling, setUninstalling] = useState(false);

  const plugins = obj(config.plugins);
  const section = obj(plugins[extension.name]);
  const enabled = typeof section.enabled === 'boolean' ? section.enabled : extension.enabled;

  const setEnabled = (checked: boolean) => {
    update('plugins', { ...plugins, [extension.name]: { ...section, enabled: checked } });
  };

  const setFieldPath = (fullPath: string, value: unknown) => {
    const next = setPath(config, fullPath, value);
    update('plugins', next.plugins);
  };

  const runAction = async (action: string, label: string) => {
    if (runningAction) return;
    setRunningAction(action);
    try {
      const extraPayload: Record<string, unknown> = { ...section };
      for (const sec of extension.secrets ?? []) {
        const draft = pendingSecrets?.[sec.key];
        if (draft && draft.trim()) {
          extraPayload[sec.key] = draft.trim();
        }
      }
      const res = await configApi.extensionAction<Record<string, unknown>>(extension.name, action, extraPayload);
      const summary = text(res.message)
        || (res.nickname ? `登录有效：${text(res.nickname)}${res.group_name ? `（${text(res.group_name)}）` : ''}` : '')
        || (res.emitted !== undefined ? `检查 ${String(res.checked ?? 0)} 项，新推送 ${String(res.emitted)} 条` : '执行成功');
      setActionOutput({ label, ok: res.ok !== false, text: summary });
      toast.success(`${label}：${summary}`);
    } catch (err) {
      const msg = errorMessage(err, `${label}失败`);
      setActionOutput({ label, ok: false, text: msg });
      toast.error(msg);
    } finally {
      setRunningAction(null);
    }
  };

  const handleUninstall = async () => {
    const ok = await confirmDialog({
      title: `卸载外部插件「${extension.label}」？`,
      description: '将从 data/plugins/ 删除该插件文件，不会删除已入库的任务记录；后续可随时重新链接导入。',
      confirmText: '确认卸载',
      destructive: true,
    });
    if (!ok) return;
    setUninstalling(true);
    try {
      await sourcesImportApi.deletePlugin(extension.name);
      toast.success(`已卸载外部插件「${extension.label}」`);
      onUninstalled?.();
    } catch (err) {
      toast.error(errorMessage(err, '卸载插件失败'));
    } finally {
      setUninstalling(false);
    }
  };

  return (
    <Panel
      icon={Plug}
      title={extension.label}
      description={extension.description}
      actions={(
        <div className="flex items-center gap-2 text-xs">
          <span className="text-muted-foreground">{enabled ? '已开启' : '已关闭'}</span>
          <Switch
            checked={enabled}
            aria-label={`开启或关闭 ${extension.label}`}
            onCheckedChange={setEnabled}
          />
        </div>
      )}
      bodyClassName="space-y-4 p-4 sm:p-5"
    >
      {/* 1. 插件声明的密钥（如 Cookie / API Token） */}
      {(extension.secrets ?? []).length > 0 ? (
        <div className="space-y-3">
          {(extension.secrets ?? []).map((sec) => (
            <SecretField
              key={sec.key}
              name={sec.key}
              secrets={{ ...secrets, [sec.key]: secrets[sec.key] ?? { label: sec.label, set: false } }}
              placeholder={sec.placeholder || `粘贴 ${sec.label}`}
              hint={sec.hint}
              onSaved={onSecrets}
            />
          ))}
        </div>
      ) : null}

      {/* 2. 插件声明的配置字段 */}
      {extension.fields.length > 0 ? (
        <div className="grid gap-3 sm:grid-cols-2">
          {extension.fields.map((field) => {
            const raw = getPath(config, field.path);
            const val = raw === undefined ? field.default : raw;
            if (field.type === 'boolean') {
              return (
                <div
                  key={field.path}
                  className="flex items-center justify-between gap-3 rounded-lg border border-border/70 bg-card px-3.5 py-2.5 sm:col-span-2"
                >
                  <span className="text-[13px] font-medium text-foreground">{field.label}</span>
                  <Switch
                    checked={Boolean(val)}
                    onCheckedChange={(v) => setFieldPath(field.path, v)}
                  />
                </div>
              );
            }
            if (field.choices?.length) {
              return (
                <Field key={field.path} label={field.label}>
                  <Select
                    value={text(val)}
                    onValueChange={(v) => setFieldPath(field.path, v)}
                    options={field.choices.map((c) => ({ value: c, label: c }))}
                  />
                </Field>
              );
            }
            return (
              <Field key={field.path} label={field.label}>
                <Input
                  type={field.type === 'number' ? 'number' : 'text'}
                  min={field.min}
                  max={field.max}
                  value={text(val)}
                  onChange={(e) =>
                    setFieldPath(
                      field.path,
                      field.type === 'number' ? numberOrBlank(e.target.value) : e.target.value,
                    )
                  }
                />
              </Field>
            );
          })}
        </div>
      ) : null}

      {/* 3. 插件动作按钮（如测试连接 / 立即巡检）与卸载 */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border/60 pt-3">
        <div className="flex flex-wrap items-center gap-2">
          {(extension.action_buttons ?? []).map((btn) => (
            <Button
              key={btn.action}
              type="button"
              size="sm"
              variant="outline"
              disabled={runningAction !== null}
              onClick={() => void runAction(btn.action, btn.label)}
              title={btn.hint}
            >
              {runningAction === btn.action
                ? <Loader2 className="size-3.5 animate-spin" />
                : <Play className="size-3.5" />}
              {btn.label}
            </Button>
          ))}
        </div>
        {extension.external ? (
          <Button
            type="button"
            size="sm"
            variant="ghost"
            disabled={uninstalling}
            className="text-destructive-ink hover:bg-destructive/10 hover:text-destructive-ink"
            onClick={() => void handleUninstall()}
          >
            <Trash2 className="size-3.5" />
            {uninstalling ? '卸载中…' : '卸载插件'}
          </Button>
        ) : null}
      </div>

      {actionOutput ? (
        <div
          className={cn(
            'rounded-lg border px-3 py-2 text-xs',
            actionOutput.ok
              ? 'border-success/40 bg-success/10 text-success-ink'
              : 'border-destructive/40 bg-destructive/10 text-destructive-ink',
          )}
        >
          <span className="font-medium">{actionOutput.label}：</span>
          {actionOutput.text}
        </div>
      ) : null}
    </Panel>
  );
}
