import { Check, Loader2, RefreshCw, Tv } from 'lucide-react';
import { useState } from 'react';
import { toast } from 'sonner';
import { subscriptionApi, type IMediaServerTestResp } from '@/api/subscriptions';
import { Field } from '@/components/app/Field';
import { Panel } from '@/components/app/Panel';
import { Select } from '@/components/app/Select';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Switch } from '@/components/ui/switch';
import type { ISecretStatus } from '@/lib/types';
import { cn, errorMessage } from '@/lib/utils';
import { obj, text, type Obj } from '@/lib/values';
import { MaskedInput, SecretField } from './SecretField';

/** Jellyfin / Emby 观看记录检测设置卡：测试连接后可直接点选用户，配置片尾容错阈值。 */
export function MediaServerCard({
  config,
  saved,
  secrets,
  setField,
  onSecrets,
  pendingSecrets,
  setPendingSecret,
}: {
  config: Obj;
  saved: Obj;
  secrets: ISecretStatus;
  setField: (key: string, name: string, value: unknown) => void;
  onSecrets: (status: ISecretStatus) => void;
  pendingSecrets: Record<string, string>;
  setPendingSecret: (name: string, value: string) => void;
}) {
  const ms = obj(config.media_server);
  const savedMs = obj(saved.media_server);
  const enabled = ms.enabled === true;
  const serverType = text(ms.type) || 'jellyfin';
  const baseUrl = text(ms.base_url);
  const userId = text(ms.user_id);
  const pollMin = Number(ms.poll_interval_min ?? 30);
  const watchedPct = Number(ms.watched_percent ?? 85);
  const remainingMin = Number(ms.remaining_minutes ?? 5);
  const useProxy = ms.use_proxy === true;
  const urlMoved = baseUrl.trim().replace(/\/+$/, '') !== text(savedMs.base_url).trim().replace(/\/+$/, '');

  const [testing, setTesting] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [testInfo, setTestInfo] = useState<IMediaServerTestResp | null>(null);

  const runTest = async () => {
    setTesting(true);
    try {
      const res = await subscriptionApi.testMediaServer({
        base_url: baseUrl.trim(),
        api_key: pendingSecrets.media_server_api_key?.trim() || undefined,
        use_proxy: useProxy,
      });
      setTestInfo(res);
      toast.success(`连接成功：${res.server_name || res.product} ${res.version}`);
      if (!userId && res.users.length === 1) {
        setField('media_server', 'user_id', res.users[0].id);
      }
    } catch (e) {
      toast.error(errorMessage(e, '连接测试失败'));
    } finally {
      setTesting(false);
    }
  };

  const runSyncNow = async () => {
    setSyncing(true);
    try {
      const res = await subscriptionApi.syncWatched();
      if (res.newly_watched.length > 0) {
        const names = res.newly_watched.map((x) => `《${x.title}》`).join('、');
        toast.success(`已自动结束并标注已看完：${names}`);
      } else {
        toast.info(`已检测 ${res.checked} 部完结全集剧，暂无新看完记录`);
      }
    } catch (e) {
      toast.error(errorMessage(e, '检测观看记录失败'));
    } finally {
      setSyncing(false);
    }
  };

  return (
    <Panel
      icon={Tv}
      title="观看记录检测（Jellyfin / Emby）"
      description="订阅剧完结且全集入库后，检测最后一集是否播完（支持片尾容错），自动结束订阅并在「影库 → 追剧 → 已完结」中标注「已看完」方便清理。"
      actions={(
        <Switch
          checked={enabled}
          aria-label="开启观看记录检测"
          onCheckedChange={(v) => setField('media_server', 'enabled', v)}
        />
      )}
    >
      <div className="space-y-4">
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="媒体服务器类型" hint="Wholphin 等三方 Jellyfin 客户端选 Jellyfin 即可。">
            <Select
              value={serverType}
              onValueChange={(v) => setField('media_server', 'type', v)}
              options={[
                { value: 'jellyfin', label: 'Jellyfin（含 Wholphin 等客户端）' },
                { value: 'emby', label: 'Emby Server' },
              ]}
            />
          </Field>

          <Field label="服务器地址" hint="填写容器可访问的局域网或反代地址，如 http://192.168.1.10:8096">
            <MaskedInput
              value={baseUrl}
              placeholder="http://192.168.1.10:8096"
              onChange={(e) => setField('media_server', 'base_url', e.target.value)}
            />
          </Field>
        </div>

        {urlMoved ? (
          <Field
            label="新地址的 Jellyfin / Emby API Key"
            hint="服务器地址已修改，保存设置时会清除旧地址的 API Key；请填入新地址对应的密钥。"
          >
            <Input
              type="password"
              autoComplete="new-password"
              placeholder="在 Jellyfin 控制台 → API 密钥 中新建并粘贴"
              value={pendingSecrets.media_server_api_key ?? ''}
              onChange={(e) => setPendingSecret('media_server_api_key', e.target.value)}
            />
          </Field>
        ) : (
          <SecretField
            name="media_server_api_key"
            secrets={secrets}
            onSaved={onSecrets}
            placeholder="在 Jellyfin 控制台 → API 密钥 中新建并粘贴"
            hint="在 Jellyfin 控制台 → 高级 → API 密钥 中新建；单独保存立即生效。"
          />
        )}

        <div className="flex flex-wrap items-center gap-2">
          <Button type="button" variant="outline" size="sm" disabled={testing || !baseUrl.trim()} onClick={() => void runTest()}>
            {testing ? <Loader2 className="animate-spin" /> : <Check />}
            测试连接并读取用户
          </Button>
          {enabled && secrets.media_server_api_key?.set && baseUrl.trim() ? (
            <Button type="button" variant="outline" size="sm" disabled={syncing} onClick={() => void runSyncNow()}>
              {syncing ? <Loader2 className="animate-spin" /> : <RefreshCw />}
              立即检测一次
            </Button>
          ) : null}
          {testInfo ? (
            <span className="text-xs text-success-ink">
              已连通 {testInfo.server_name || testInfo.product} ({testInfo.version})
            </span>
          ) : null}
        </div>

        <Field
          label="检测哪个账号的观看记录"
          hint="点上方「测试连接并读取用户」可直接点选；留空默认取首个管理员账号。"
        >
          <div className="space-y-2">
            {testInfo?.users?.length ? (
              <div className="flex flex-wrap gap-1.5">
                {testInfo.users.map((u) => {
                  const active = userId === u.id;
                  return (
                    <button
                      key={u.id}
                      type="button"
                      onClick={() => setField('media_server', 'user_id', active ? '' : u.id)}
                      className={cn(
                        'press rounded-full px-3 py-1 text-xs font-medium transition-colors',
                        active
                          ? 'bg-primary text-primary-foreground shadow-sm'
                          : 'border border-border/80 bg-secondary/60 text-muted-foreground hover:text-foreground',
                      )}
                    >
                      {u.name}{u.is_admin ? '（管理员）' : ''}
                    </button>
                  );
                })}
              </div>
            ) : null}
            <MaskedInput
              value={userId}
              placeholder="留空自动识别，或点上方用户胶囊选择"
              onChange={(e) => setField('media_server', 'user_id', e.target.value)}
            />
          </div>
        </Field>

        <div className="rounded-xl border border-border/75 bg-secondary/35 p-3.5">
          <div className="mb-2.5 text-xs font-semibold text-foreground">片尾容错判定（满足任一条即判「已看完」）</div>
          <div className="grid gap-3 sm:grid-cols-3">
            <Field label="播放进度 ≥（%）" hint="默认 85%，播到片尾前即达标">
              <Input
                type="number"
                min={50}
                max={100}
                value={watchedPct}
                onChange={(e) => setField('media_server', 'watched_percent', Math.max(50, Math.min(100, Number(e.target.value) || 85)))}
              />
            </Field>
            <Field label="或剩余时长 ≤（分钟）" hint="默认 5 分钟，照顾长剧片尾（0 关闭）">
              <Input
                type="number"
                min={0}
                max={30}
                value={remainingMin}
                onChange={(e) => setField('media_server', 'remaining_minutes', Math.max(0, Math.min(30, Number(e.target.value) || 0)))}
              />
            </Field>
            <Field label="后台检测间隔（分钟）" hint="默认每 30 分钟自动巡检一次">
              <Input
                type="number"
                min={5}
                max={1440}
                value={pollMin}
                onChange={(e) => setField('media_server', 'poll_interval_min', Math.max(5, Math.min(1440, Number(e.target.value) || 30)))}
              />
            </Field>
          </div>
        </div>
      </div>
    </Panel>
  );
}
