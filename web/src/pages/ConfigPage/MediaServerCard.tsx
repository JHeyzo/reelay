import { Check, Loader2, RefreshCw, ShieldCheck, Tv, Workflow } from 'lucide-react';
import { useState } from 'react';
import { toast } from 'sonner';
import { subscriptionApi, type IMediaServerTestResp } from '@/api/subscriptions';
import { Field } from '@/components/app/Field';
import { Panel } from '@/components/app/Panel';
import { Select } from '@/components/app/Select';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Switch } from '@/components/ui/switch';
import { refreshDashboard } from '@/hooks/useDashboard';
import type { ISecretStatus } from '@/lib/types';
import { cn, errorMessage } from '@/lib/utils';
import { obj, text, type Obj } from '@/lib/values';
import { MaskedInput, SecretField } from './SecretField';

/** Jellyfin / Emby 观看记录检测 + 入库后下游联动（MoviePilot P115StrmHelper + Jellyfin 扫库 + 落地核验）设置卡。 */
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

  const ds = obj(config.downstream);
  const savedDs = obj(saved.downstream);
  const mpEnabled = ds.moviepilot_enabled === true;
  const mpBaseUrl = text(ds.moviepilot_base_url);
  const mpSyncMode = text(ds.moviepilot_sync_mode) || 'by_path';
  const mpByPathEndpoint = text(ds.moviepilot_by_path_endpoint) || '/api/v1/plugin/P115StrmHelper/api_strm_sync_create_by_path';
  const mpSyncPath = text(ds.moviepilot_sync_path) || '/api/v1/plugin/P115StrmHelper/full_sync';
  const mpFallbackFull = ds.moviepilot_fallback_full_sync !== false;
  const mpFullCooldownMin = Number(ds.moviepilot_full_sync_cooldown_min ?? 15);
  const mpUseProxy = ds.moviepilot_use_proxy === true;
  const mpUrlMoved = mpBaseUrl.trim().replace(/\/+$/, '') !== text(savedDs.moviepilot_base_url).trim().replace(/\/+$/, '');
  const debounceSec = Number(ds.debounce_sec ?? 30);
  const jfRefreshAfterSave = ds.jellyfin_refresh_after_save !== false;
  const jfRefreshDelaySec = Number(ds.jellyfin_refresh_delay_sec ?? 60);
  const verifyLandingEnabled = ds.verify_landing_enabled !== false;
  const verifyGraceMin = Number(ds.verify_grace_min ?? 30);

  const [testing, setTesting] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [testInfo, setTestInfo] = useState<IMediaServerTestResp | null>(null);
  const [testingMp, setTestingMp] = useState(false);
  const [triggeringDs, setTriggeringDs] = useState(false);
  const [verifyingLanding, setVerifyingLanding] = useState(false);

  const runTest = async () => {
    setTesting(true);
    try {
      const res = await subscriptionApi.testMediaServer({
        base_url: baseUrl.trim(),
        api_key: pendingSecrets.media_server_api_key?.trim() || undefined,
        use_proxy: useProxy,
        type: serverType,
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

  const runTestMp = async () => {
    setTestingMp(true);
    try {
      const res = await subscriptionApi.testMoviePilot({
        base_url: mpBaseUrl.trim(),
        sync_path: mpSyncPath.trim(),
        api_token: pendingSecrets.moviepilot_api_token?.trim() || undefined,
        use_proxy: mpUseProxy,
      });
      toast.success(`MoviePilot 触发成功（HTTP ${res.status_code ?? 200}，${res.elapsed_ms ?? 0}ms）`);
    } catch (e) {
      toast.error(errorMessage(e, 'MoviePilot 触发失败'));
    } finally {
      setTestingMp(false);
    }
  };

  const runTriggerDownstream = async () => {
    setTriggeringDs(true);
    try {
      const res = await subscriptionApi.triggerDownstream({ moviepilot: true, jellyfin: true });
      const parts: string[] = [];
      if (res.moviepilot) {
        parts.push(res.moviepilot.ok ? `MoviePilot 已触发（HTTP ${res.moviepilot.status_code ?? 200}）` : `MoviePilot 失败：${res.moviepilot.error}`);
      }
      if (res.jellyfin) {
        parts.push(res.jellyfin.ok ? 'Jellyfin 扫库已触发' : `Jellyfin 失败：${res.jellyfin.error}`);
      } else if (res.jellyfin_scheduled_sec) {
        parts.push(`将在 ${res.jellyfin_scheduled_sec} 秒后自动触发 Jellyfin 扫库`);
      }
      if (res.ok) {
        toast.success(parts.join('；') || '已触发下游同步');
      } else {
        toast.error(parts.join('；') || '下游同步触发部分失败');
      }
      void refreshDashboard();
    } catch (e) {
      toast.error(errorMessage(e, '触发下游同步失败'));
    } finally {
      setTriggeringDs(false);
    }
  };

  const runVerifyLanding = async () => {
    setVerifyingLanding(true);
    try {
      const res = await subscriptionApi.verifyLanding();
      if (res.missing.length > 0) {
        toast.warning(`核验完成：仍有 ${res.missing.length} 条已入库任务未在媒体服务器中出现`);
      } else {
        toast.success(`核验完成：近期入库任务均已在媒体服务器中可见（本次新确认 ${res.verified} 条）`);
      }
      void refreshDashboard();
    } catch (e) {
      toast.error(errorMessage(e, '落地核验失败'));
    } finally {
      setVerifyingLanding(false);
    }
  };

  return (
    <div className="space-y-4">
      <Panel
        icon={Tv}
        title="媒体服务器（Jellyfin / Emby）"
        description="接入后支持：完结剧「已看完」检测（含片尾容错）、入库后自动触发 /Library/Refresh 扫库，以及按 TMDB ID 精准核验是否已出现在媒体库。"
        actions={(
          <Switch
            checked={enabled}
            aria-label="开启媒体服务器接入"
            onCheckedChange={(v) => setField('media_server', 'enabled', v)}
          />
        )}
      >
        <div className="space-y-4">
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="媒体服务器类型" hint="Jellyfin 使用 Authorization: MediaBrowser Token 请求头（兼容 12.x）；Emby 保留 X-Emby-Token。">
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
              <>
                <Button type="button" variant="outline" size="sm" disabled={syncing} onClick={() => void runSyncNow()}>
                  {syncing ? <Loader2 className="animate-spin" /> : <RefreshCw />}
                  立即检测观看记录
                </Button>
                <Button type="button" variant="outline" size="sm" disabled={verifyingLanding} onClick={() => void runVerifyLanding()}>
                  {verifyingLanding ? <Loader2 className="animate-spin" /> : <ShieldCheck />}
                  立即核验落地状态
                </Button>
              </>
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

      <Panel
        icon={Workflow}
        title="入库后下游联动（可选 · STRM / 媒体库扫库）"
        description="完全可选：不接入也能正常整理进 115。开启后在整理完成时自动防抖合并通知下游（内置 MoviePilot P115StrmHelper 路径，也支持自定义接口）并延迟触发媒体服务器扫库；推荐按入库目录精准同步，库再大也不刷爆网盘。"
        actions={(
          <Switch
            checked={mpEnabled}
            aria-label="开启下游 STRM 入库联动"
            onCheckedChange={(v) => setField('downstream', 'moviepilot_enabled', v)}
          />
        )}
      >
        <div className="space-y-4">
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="下游服务地址（如 MoviePilot）" hint="填写容器可访问的地址，如 http://192.168.1.10:3000">
              <MaskedInput
                value={mpBaseUrl}
                placeholder="http://192.168.1.10:3000"
                onChange={(e) => setField('downstream', 'moviepilot_base_url', e.target.value)}
              />
            </Field>

            <Field label="触发同步方式" hint="精准模式只扫本次入库的 115 文件夹（需在 P115StrmHelper「API 生成 STRM」配好路径映射）；未命中时可自动回退全量。">
              <Select
                value={mpSyncMode}
                onValueChange={(v) => setField('downstream', 'moviepilot_sync_mode', v)}
                options={[
                  { value: 'by_path', label: '按入库目录精准同步（推荐 · 低频秒出）' },
                  { value: 'full_sync', label: '全量同步（扫描全部 115 媒体目录）' },
                ]}
              />
            </Field>
          </div>

          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="精准按目录接口路径" hint="默认对接 P115StrmHelper 按路径生成 STRM 接口（支持修改为其他兼容接口）">
              <Input
                value={mpByPathEndpoint}
                placeholder="/api/v1/plugin/P115StrmHelper/api_strm_sync_create_by_path"
                onChange={(e) => setField('downstream', 'moviepilot_by_path_endpoint', e.target.value)}
              />
            </Field>

            <Field label="全量同步接口路径（回退 / 手动全量）" hint="精准模式缺路径或未命中映射时的兜底接口">
              <Input
                value={mpSyncPath}
                placeholder="/api/v1/plugin/P115StrmHelper/full_sync"
                onChange={(e) => setField('downstream', 'moviepilot_sync_path', e.target.value)}
              />
            </Field>
          </div>

          {mpUrlMoved ? (
            <Field
              label="新地址的 MoviePilot API Token"
              hint="地址已修改，保存设置时会清除旧地址的 Token；请填入新的 API_TOKEN。"
            >
              <Input
                type="password"
                autoComplete="new-password"
                placeholder="MoviePilot 环境变量中的 API_TOKEN"
                value={pendingSecrets.moviepilot_api_token ?? ''}
                onChange={(e) => setPendingSecret('moviepilot_api_token', e.target.value)}
              />
            </Field>
          ) : (
            <SecretField
              name="moviepilot_api_token"
              secrets={secrets}
              onSaved={onSecrets}
              placeholder="MoviePilot 环境变量中的 API_TOKEN"
              hint="存在独立密钥文件中（不写明文进配置、日志自动脱敏）；精准按目录接口走 X-API-KEY 请求头，全量接口附带 ?token=。"
            />
          )}

          <div className="flex flex-wrap items-center gap-2">
            <Button type="button" variant="outline" size="sm" disabled={testingMp || !mpBaseUrl.trim()} onClick={() => void runTestMp()}>
              {testingMp ? <Loader2 className="animate-spin" /> : <Check />}
              测试触发 MoviePilot（全量接口）
            </Button>
            {(mpEnabled && secrets.moviepilot_api_token?.set && mpBaseUrl.trim()) || (enabled && secrets.media_server_api_key?.set && baseUrl.trim()) ? (
              <Button type="button" variant="outline" size="sm" disabled={triggeringDs} onClick={() => void runTriggerDownstream()}>
                {triggeringDs ? <Loader2 className="animate-spin" /> : <RefreshCw />}
                立即触发 MP + Jellyfin 同步
              </Button>
            ) : null}
          </div>

          <div className="rounded-xl border border-border/75 bg-secondary/35 p-3.5 space-y-3">
            <div className="text-xs font-semibold text-foreground">合并防抖、全量冷却保护与落地核验</div>
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
              <Field label="入库防抖合并（秒）" hint="默认 30 秒，连入多集自动合并">
                <Input
                  type="number"
                  min={0}
                  max={600}
                  value={debounceSec}
                  onChange={(e) => setField('downstream', 'debounce_sec', Math.max(0, Math.min(600, Number(e.target.value) || 0)))}
                />
              </Field>
              <Field label="全量冷却保护（分钟）" hint="默认 15 分钟，防止频繁扫全盘（0 关闭）">
                <Input
                  type="number"
                  min={0}
                  max={1440}
                  value={mpFullCooldownMin}
                  onChange={(e) => setField('downstream', 'moviepilot_full_sync_cooldown_min', Math.max(0, Math.min(1440, Number(e.target.value) || 0)))}
                />
              </Field>
              <Field label="全量后扫库延迟（秒）" hint="精准模式自动缩至 ≤15 秒，全量按此延迟">
                <Input
                  type="number"
                  min={0}
                  max={600}
                  value={jfRefreshDelaySec}
                  onChange={(e) => setField('downstream', 'jellyfin_refresh_delay_sec', Math.max(0, Math.min(600, Number(e.target.value) || 0)))}
                />
              </Field>
              <Field label="Jellyfin 未见标红（分钟）" hint="默认 30 分钟，超时未见即顶栏标红">
                <Input
                  type="number"
                  min={5}
                  max={1440}
                  value={verifyGraceMin}
                  onChange={(e) => setField('downstream', 'verify_grace_min', Math.max(5, Math.min(1440, Number(e.target.value) || 30)))}
                />
              </Field>
            </div>

            <div className="flex flex-wrap items-center gap-x-6 gap-y-2 pt-1">
              <label className="inline-flex items-center gap-2 text-xs text-foreground">
                <Switch
                  checked={mpFallbackFull}
                  aria-label="精准失败时自动回退全量同步"
                  onCheckedChange={(v) => setField('downstream', 'moviepilot_fallback_full_sync', v)}
                />
                <span>精准目录失败或未映射时自动回退全量（受冷却保护）</span>
              </label>
              <label className="inline-flex items-center gap-2 text-xs text-foreground">
                <Switch
                  checked={jfRefreshAfterSave}
                  aria-label="入库后顺手触发 Jellyfin 扫库"
                  onCheckedChange={(v) => setField('downstream', 'jellyfin_refresh_after_save', v)}
                />
                <span>入库后顺手触发 Jellyfin 扫库（POST /Library/Refresh）</span>
              </label>
              <label className="inline-flex items-center gap-2 text-xs text-foreground">
                <Switch
                  checked={verifyLandingEnabled}
                  aria-label="开启 Jellyfin 落地核验"
                  onCheckedChange={(v) => setField('downstream', 'verify_landing_enabled', v)}
                />
                <span>开启 Jellyfin 落地核验（按 TMDB ID + 季集精准比对）</span>
              </label>
            </div>
          </div>
        </div>
      </Panel>
    </div>
  );
}
