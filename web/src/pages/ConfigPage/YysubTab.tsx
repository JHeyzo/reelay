/** YYSUB（www.yysub.cc）设置：Cookie 托管、登录态测试、自动巡检、清晰度偏好与一键关联来源规则。 */
import { useEffect, useState } from 'react';
import { CircleAlert, CircleCheck, Film, Info, Loader2, PlugZap, Radio, RefreshCw, Search, Tv } from 'lucide-react';
import { toast } from 'sonner';
import { yysubApi, type IYysubStatus, type IYysubTestResult } from '@/api/yysub';
import { Field } from '@/components/app/Field';
import { Notice } from '@/components/app/Notice';
import { Panel } from '@/components/app/Panel';
import { ToneBadge } from '@/components/app/StatusBadge';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { openSubmitDialog } from '@/lib/submitDialog';
import type { ISecretStatus } from '@/lib/types';
import { errorMessage } from '@/lib/utils';
import { numberOrBlank, obj, rows, text, type Obj } from '@/lib/values';
import { SwitchRow } from './fields';
import { SecretField } from './SecretField';
import { normalizeUrl, sourceBots } from './shared';

const FORMAT_PRESETS = ['WEB-2160P', 'WEB-1080P', 'HR-HDTV', 'WEB-720P', 'MP4', 'BD-1080P'];

export function YysubTab({ config, saved, setField, update, onSwitchTab, secrets, onSecrets, pendingSecrets, setPendingSecret }: {
  config: Obj; saved: Obj;
  setField: (key: string, name: string, value: unknown) => void;
  update: (fn: (draft: Obj) => void) => void;
  onSwitchTab: (tab: string) => void;
  secrets: ISecretStatus; onSecrets: (status: ISecretStatus) => void;
  pendingSecrets: Record<string, string>; setPendingSecret: (name: string, value: string) => void;
}) {
  const yysub = obj(config.yysub);
  const baseUrl = normalizeUrl(yysub.base_url) || 'https://www.yysub.cc';
  const savedUrl = normalizeUrl(obj(saved.yysub).base_url) || 'https://www.yysub.cc';
  const moved = baseUrl !== savedUrl;
  const cookieSet = Boolean(secrets.yysub_cookie?.set);
  const newCookie = pendingSecrets.yysub_cookie ?? '';
  const sourceName = text(yysub.source_name || 'yysub').trim() || 'yysub';
  const formats: string[] = Array.isArray(yysub.preferred_formats)
    ? yysub.preferred_formats.map((v) => text(v).trim().toUpperCase()).filter(Boolean)
    : [];

  const hasSourceRule = rows(config.sources).some((src) =>
    sourceBots(src).some((b) => b.toLowerCase() === sourceName.toLowerCase()),
  );

  const [testing, setTesting] = useState(false);
  const [polling, setPolling] = useState(false);
  const [testResult, setTestResult] = useState<{ ok: boolean; text: string } | null>(null);
  const [status, setStatus] = useState<IYysubStatus | null>(null);

  const loadStatus = () => {
    yysubApi.status().then(setStatus).catch(() => undefined);
  };
  useEffect(() => { loadStatus(); }, [cookieSet]);

  const toggleFormat = (fmt: string) => {
    const next = formats.includes(fmt) ? formats.filter((item) => item !== fmt) : [...formats, fmt];
    setField('yysub', 'preferred_formats', next);
  };

  const handleTest = async () => {
    setTesting(true);
    setTestResult(null);
    try {
      const res: IYysubTestResult = await yysubApi.test({
        cookie: moved ? newCookie : undefined,
        base_url: baseUrl,
        use_proxy: yysub.use_proxy === true,
      });
      const who = [res.nickname, res.uid ? `uid=${res.uid}` : '', res.group_name].filter(Boolean).join(' · ');
      setTestResult({ ok: true, text: `登录有效：${who}` });
      toast.success(`YYSUB 登录态有效（${who}）`);
    } catch (e) {
      const msg = errorMessage(e, '测试失败');
      setTestResult({ ok: false, text: msg });
      toast.error(msg);
    } finally {
      setTesting(false);
    }
  };

  const handlePollNow = async () => {
    setPolling(true);
    try {
      const res = await yysubApi.pollNow();
      toast.success(`巡检完成：检查了 ${res.checked} 部作品，新推送 ${res.emitted} 条资源`);
      loadStatus();
    } catch (e) {
      toast.error(errorMessage(e, '巡检失败'));
    } finally {
      setPolling(false);
    }
  };

  const createSourceRule = () => {
    if (!hasSourceRule) {
      update((draft) => {
        const list = rows(draft.sources);
        draft.sources = [...list, { bot: sourceName }];
      });
      toast.success(`已为「${sourceName}」新建来源规则卡片，请调整后点击底部保存`);
    }
    onSwitchTab('sources');
  };

  const healthStatus = text(status?.health?.status);
  const healthError = text(status?.health?.error);
  const canTest = moved ? Boolean(newCookie.trim()) : cookieSet;

  return (
    <div className="space-y-5">
      <Notice tone="info" icon={Info}>
        YYSUB 数据源与 Telegram 监听并行运行：开启后自动盯首页「最后更新 / 今日播出」与播出表，并按「追剧订阅」自动站内搜剧绑定，无需手动找 list 编号；随时可点顶栏「+ 添加 → YYSUB 搜剧」按片名搜剧入库。
      </Notice>

      <div className="grid gap-5 xl:grid-cols-2 xl:items-start">
        <Panel icon={Tv} title="账号 Cookie 与状态"
          description="Cookie 加密保存在本地 secrets.json，不会写入 config.yaml；可用仓库内置的 Chrome / chromix 助手脚本一键抓取（需含 PHPSESSID 与 GINFO/GKEY）。"
          bodyClassName="p-4 sm:p-5">
          <div className="space-y-4">
            {moved ? (
              <Field label="新地址的 YYSUB Cookie"
                hint="站点地址已更改，保存设置时会清除旧地址的 Cookie；请在此填入新地址对应的完整 Cookie。">
                <Input type="password" autoComplete="new-password" className="bg-card"
                  placeholder="PHPSESSID=...; GINFO=...; GKEY=..."
                  value={newCookie} onChange={(e) => setPendingSecret('yysub_cookie', e.target.value)} />
              </Field>
            ) : (
              <SecretField name="yysub_cookie" secrets={secrets} onSaved={onSecrets}
                placeholder="PHPSESSID=...; GINFO=...; GKEY=..."
                hint="粘贴完整的请求头 Cookie 字符串（含 HttpOnly 的 PHPSESSID 与 GKEY），单独保存立即生效。" />
            )}

            <div className="flex flex-wrap items-center gap-2">
              <Button type="button" variant="outline" size="sm" disabled={!canTest || testing}
                title={canTest ? undefined : '请先保存 YYSUB Cookie'}
                onClick={() => void handleTest()}>
                {testing ? <Loader2 className="animate-spin" /> : <PlugZap />}测试登录态
              </Button>
              <Button type="button" variant="outline" size="sm" disabled={!cookieSet || polling}
                title={cookieSet ? undefined : '请先保存 YYSUB Cookie'}
                onClick={() => void handlePollNow()}>
                {polling ? <Loader2 className="animate-spin" /> : <RefreshCw />}立即检查更新
              </Button>
              <Button type="button" variant="outline" size="sm" disabled={!cookieSet}
                title={cookieSet ? '直接打开搜剧弹窗试一下换链入库' : '请先保存 YYSUB Cookie'}
                onClick={() => openSubmitDialog({ tab: 'yysub' })}>
                <Search />搜剧试一下
              </Button>
            </div>

            {testResult ? (
              <div className={`flex items-start gap-1.5 text-xs leading-5 ${testResult.ok ? 'text-success-ink' : 'text-destructive-ink'}`}>
                {testResult.ok ? <CircleCheck className="mt-0.5 size-3.5 shrink-0" /> : <CircleAlert className="mt-0.5 size-3.5 shrink-0" />}
                <span className="break-all">{testResult.text}</span>
              </div>
            ) : null}

            {status ? (
              <div className="rounded-lg border border-border/70 bg-muted/30 p-3 text-xs leading-5 text-muted-foreground space-y-1.5">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium text-foreground">运行状态：</span>
                  <ToneBadge tone={healthStatus === 'connected' ? 'success' : healthStatus === 'auth_failed' || healthStatus === 'blocked' || healthStatus === 'error' ? 'danger' : 'neutral'}>
                    {healthStatus === 'connected' ? '正常' : healthStatus === 'auth_failed' ? 'Cookie 已失效' : healthStatus === 'blocked' ? '触发安全验证' : healthStatus === 'disabled' ? '未启用' : healthStatus || '待巡检'}
                  </ToneBadge>
                  <span>已自动绑定订阅 {status.mapped_subscriptions} 部 · 已记录条目 {status.seen_count} 条</span>
                </div>
                {healthError ? <p className="text-destructive-ink break-all">{healthError}</p> : null}
              </div>
            ) : null}
          </div>
        </Panel>

        <Panel icon={Film} title="自动巡检与清晰度偏好"
          description="自动巡检抓到的新资源会进入 Reelay 主流水线，默认沿用「基础 → 默认处理方式」，也可以一键创建独立来源规则单独控制目录、自动放行或仅处理订阅。"
          bodyClassName="p-4 sm:p-5">
          <div className="space-y-4">
            <div className="grid gap-2">
              <SwitchRow title="启用 YYSUB 自动巡检"
                description="后台定时检查新集并换取磁力送进 Reelay 流水线（无需重启主进程）。"
                checked={yysub.enabled === true}
                onCheckedChange={(v) => setField('yysub', 'enabled', v)} />
              <SwitchRow title="巡检首页「最后更新 / 今日播出」与播出表"
                description="像监听 TG 频道一样自动发现全站最新更新的热门剧集与电影。"
                checked={yysub.watch_home !== false}
                onCheckedChange={(v) => setField('yysub', 'watch_home', v)} />
              <SwitchRow title="按追剧订阅自动搜剧追更"
                description="自动为 Reelay 里未完结的「追剧订阅」反查 YYSUB 编号并定时查新集。"
                checked={yysub.watch_subscriptions !== false}
                onCheckedChange={(v) => setField('yysub', 'watch_subscriptions', v)} />
              <SwitchRow title="经网络代理访问 YYSUB"
                description="复用「设置 → 网络代理」中填写的代理服务器；直连正常时保持关闭即可。"
                checked={yysub.use_proxy === true}
                onCheckedChange={(v) => setField('yysub', 'use_proxy', v)} />
            </div>

            <Field label="优先清晰度（按点击先后排序，不选表示全部接收）"
              hint="同一集同时有多个画质时，只取命中顺序最靠前的清晰度，避免多版本打架；同画质优先选内嵌中文字幕版。">
              <div className="flex flex-wrap gap-1.5 pt-0.5">
                {FORMAT_PRESETS.map((fmt) => {
                  const idx = formats.indexOf(fmt);
                  const active = idx >= 0;
                  return (
                    <button
                      key={fmt}
                      type="button"
                      onClick={() => toggleFormat(fmt)}
                      className={`inline-flex items-center gap-1 rounded-md border px-2.5 py-1 text-xs font-medium transition-colors ${
                        active
                          ? 'border-primary bg-primary/15 text-primary-ink'
                          : 'border-border bg-card text-muted-foreground hover:text-foreground'
                      }`}
                    >
                      {active ? <span className="font-mono text-[11px]">{idx + 1}.</span> : null}
                      {fmt}
                    </button>
                  );
                })}
              </div>
            </Field>

            <div className="grid gap-4 sm:grid-cols-2">
              <Field label="巡检间隔" hint="建议 15～60 分钟，温和低频防触发风控。">
                <div className="relative">
                  <Input type="number" min={10} max={1440} step={5} className="bg-card pr-12 tabular-nums"
                    value={text(yysub.poll_interval_min ?? 30)}
                    onChange={(e) => setField('yysub', 'poll_interval_min', numberOrBlank(e.target.value))} />
                  <span className="pointer-events-none absolute right-3 top-1/2 -translate-y-1/2 text-xs text-muted-foreground">分钟</span>
                </div>
              </Field>
              <Field label="来源名称" hint="任务列表中显示的来源名，默认 yysub。">
                <Input className="bg-card" placeholder="yysub" value={text(yysub.source_name ?? 'yysub')}
                  onChange={(e) => setField('yysub', 'source_name', e.target.value)} />
              </Field>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border/70 bg-muted/30 px-3 py-2.5 text-xs">
              <span className="text-muted-foreground">
                {hasSourceRule
                  ? `已在「监听来源」为「${sourceName}」配置独立规则。`
                  : `当前沿用默认规则；如需单独设置目录、自动放行或仅处理订阅：`}
              </span>
              <Button type="button" size="sm" variant="outline" className="h-7 bg-card" onClick={createSourceRule}>
                <Radio className="size-3.5" />
                {hasSourceRule ? '查看来源规则' : '一键创建来源规则'}
              </Button>
            </div>

            <Field label="站点地址" hint="默认 https://www.yysub.cc，一般无需修改。">
              <Input className="bg-card" placeholder="https://www.yysub.cc" value={text(yysub.base_url ?? 'https://www.yysub.cc')}
                onChange={(e) => setField('yysub', 'base_url', e.target.value)} />
            </Field>
          </div>
        </Panel>
      </div>
    </div>
  );
}
