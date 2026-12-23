import { AlertTriangle, ArrowLeft, CheckSquare, Link2, LoaderCircle, Plus, Search, Square, Tv } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';
import { toast } from 'sonner';
import { taskApi } from '@/api/tasks';
import { yysubApi, type IYysubResource, type IYysubSummary } from '@/api/yysub';
import { Field } from '@/components/app/Field';
import { Select } from '@/components/app/Select';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Textarea } from '@/components/ui/textarea';
import { refreshDashboard } from '@/hooks/useDashboard';
import type { ITaskDetail } from '@/lib/types';
import { errorMessage } from '@/lib/utils';

const YYSUB_URL_RE = /yysub\.(?:cc|net)\/resource\/(?:list\/)?(\d+)/i;

interface SubmitLinkDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  saveDirs?: string[];
  initialTab?: 'paste' | 'yysub';
  initialQuery?: string;
  onSubmitted?: (task: ITaskDetail) => void;
}

/** 网页端全局添加资源弹窗：支持粘贴磁力/电驴/115 分享链接（自动识别 YYSUB 链接跳转），也支持直接搜剧选季/画质一键入库。 */
export function SubmitLinkDialog({
  open,
  onOpenChange,
  saveDirs = [],
  initialTab = 'paste',
  initialQuery = '',
  onSubmitted,
}: SubmitLinkDialogProps) {
  const [tab, setTab] = useState<'paste' | 'yysub'>(initialTab);
  const [text, setText] = useState('');
  const [dir, setDir] = useState('');
  const [busy, setBusy] = useState(false);

  // YYSUB 搜剧状态
  const [query, setQuery] = useState('');
  const [searching, setSearching] = useState(false);
  const [results, setResults] = useState<IYysubSummary[] | null>(null);
  const [loadingRes, setLoadingRes] = useState(false);
  const [resource, setResource] = useState<IYysubResource | null>(null);
  const [season, setSeason] = useState<number | null>(null);
  const [formatFilter, setFormatFilter] = useState<string>('');
  const [picked, setPicked] = useState<Set<string>>(new Set());

  const openResource = async (rid: string) => {
    setLoadingRes(true);
    setPicked(new Set());
    try {
      const res = await yysubApi.resource(rid);
      setResource(res);
      const defaultSeason = res.seasons.length > 0 ? res.seasons[0] : null;
      setSeason(defaultSeason);
      // 默认聚焦到单个常用高清画质，减少把 720P / 1080P / 2160P 同一集混选的误操作
      const preferredDefault =
        res.formats.find((f) => f.toUpperCase() === 'WEB-1080P')
        ?? res.formats.find((f) => f.toUpperCase() === 'WEB-2160P')
        ?? (res.formats.length === 1 ? res.formats[0] : '');
      setFormatFilter(preferredDefault);
    } catch (err) {
      toast.error(errorMessage(err, '读取 YYSUB 资源列表失败'));
    } finally {
      setLoadingRes(false);
    }
  };

  const runSearch = async (rawQuery: string) => {
    const q = rawQuery.trim();
    if (!q || searching) return;
    setSearching(true);
    setResource(null);
    setPicked(new Set());
    try {
      const res = await yysubApi.search(q);
      setResults(res.items);
      if (res.items.length === 1 && (/^\d+$/.test(q) || YYSUB_URL_RE.test(q))) {
        void openResource(res.items[0].rid);
      }
    } catch (err) {
      toast.error(errorMessage(err, '搜索 YYSUB 失败'));
    } finally {
      setSearching(false);
    }
  };

  const [syncKey, setSyncKey] = useState('');
  const currentSyncKey = open ? `${initialTab}:${initialQuery.trim()}` : '';
  if (open && currentSyncKey !== syncKey) {
    setSyncKey(currentSyncKey);
    setTab(initialTab);
    setPicked(new Set());
    if (initialTab === 'yysub' && initialQuery.trim()) {
      setQuery(initialQuery.trim());
    }
  } else if (!open && syncKey !== '') {
    setSyncKey('');
  }

  useEffect(() => {
    const q = initialQuery.trim();
    if (!open || initialTab !== 'yysub' || !q) return;
    let active = true;
    yysubApi.search(q)
      .then((res) => {
        if (!active) return;
        setResults(res.items);
        if (res.items.length === 1 && (/^\d+$/.test(q) || YYSUB_URL_RE.test(q))) {
          void openResource(res.items[0].rid);
        }
      })
      .catch((err: unknown) => {
        if (active) toast.error(errorMessage(err, '搜索 YYSUB 失败'));
      });
    return () => { active = false; };
  }, [open, initialTab, initialQuery]);

  const pastedYysubRid = useMemo(() => YYSUB_URL_RE.exec(text)?.[1] ?? null, [text]);

  const switchToPastedYysub = (rid: string) => {
    setTab('yysub');
    setQuery(rid);
    setText('');
    setResults(null);
    void openResource(rid);
  };

  const handleSubmitPaste = async () => {
    const content = text.trim();
    if (!content || busy) return;
    // 用户把 yysub.cc/resource/43319 粘在「粘贴链接」里直接点提交时，自动无缝切换到 YYSUB 选集页
    const ridMatch = YYSUB_URL_RE.exec(content);
    if (ridMatch && !/(?:magnet:\?|ed2k:\/\/|115(?:cdn)?\.com|anxia\.com)/i.test(content)) {
      switchToPastedYysub(ridMatch[1]);
      return;
    }
    setBusy(true);
    try {
      const task = await taskApi.submit(content, dir || undefined);
      const title = task.title || task.context?.parsed?.title || '新资源';
      toast.success(`已识别并加入待确认列表「${title}」`);
      setText('');
      setDir('');
      onOpenChange(false);
      void refreshDashboard();
      onSubmitted?.(task);
    } catch (err) {
      toast.error(errorMessage(err, '识别提交失败'));
    } finally {
      setBusy(false);
    }
  };

  const visibleItems = useMemo(() => {
    if (!resource) return [];
    return resource.items.filter((item) => {
      if (season !== null && item.season !== season) return false;
      if (formatFilter && item.format !== formatFilter) return false;
      return true;
    });
  }, [resource, season, formatFilter]);

  const groupedByFormat = useMemo(() => {
    const map = new Map<string, typeof visibleItems>();
    for (const item of visibleItems) {
      const list = map.get(item.format) ?? [];
      list.push(item);
      map.set(item.format, list);
    }
    return Array.from(map.entries());
  }, [visibleItems]);

  // 检测是否跨画质/多版本勾选了同一集，提前提醒避免 115 选集冲突
  const duplicateEpisodeCount = useMemo(() => {
    if (!resource || picked.size < 2) return 0;
    const seen = new Set<string>();
    let dups = 0;
    for (const item of resource.items) {
      if (!picked.has(item.item_id) || item.episode === null) continue;
      const key = `${item.season ?? 0}:${item.episode}`;
      if (seen.has(key)) dups += 1;
      else seen.add(key);
    }
    return dups;
  }, [resource, picked]);

  const toggleItem = (id: string) => {
    setPicked((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const toggleGroup = (ids: string[]) => {
    setPicked((prev) => {
      const next = new Set(prev);
      const allIn = ids.every((id) => next.has(id));
      for (const id of ids) {
        if (allIn) next.delete(id);
        else next.add(id);
      }
      return next;
    });
  };

  const handleSubmitYysub = async () => {
    if (!resource || picked.size === 0 || busy) return;
    setBusy(true);
    try {
      const task = await yysubApi.submit(resource.rid, Array.from(picked), {
        saveDirAlias: dir || undefined,
        season,
      });
      const title = task.title || resource.title || '新资源';
      toast.success(`已获取磁力并加入待确认列表「${title}」`);
      setPicked(new Set());
      setDir('');
      onOpenChange(false);
      void refreshDashboard();
      onSubmitted?.(task);
    } catch (err) {
      toast.error(errorMessage(err, '换取链接或提交失败'));
    } finally {
      setBusy(false);
    }
  };

  const anyBusy = busy || searching || loadingRes;

  return (
    <Dialog open={open} onOpenChange={(next) => { if (!busy) onOpenChange(next); }}>
      <DialogContent className="max-w-2xl max-h-[88vh] flex flex-col">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Link2 className="size-4 text-primary-ink" />
            添加资源到待确认
          </DialogTitle>
          <DialogDescription>
            支持粘贴磁力 / 电驴 / 115 分享 / BT影视 / YYSUB 链接，或直接搜索 YYSUB 剧名选季与清晰度一键入库。
          </DialogDescription>
        </DialogHeader>

        <Tabs value={tab} onValueChange={(v) => setTab(v as 'paste' | 'yysub')} className="flex min-h-0 flex-1 flex-col gap-3">
          <TabsList className="grid w-full grid-cols-2">
            <TabsTrigger value="paste" className="gap-1.5">
              <Link2 className="size-3.5" /> 粘贴链接
            </TabsTrigger>
            <TabsTrigger value="yysub" className="gap-1.5">
              <Tv className="size-3.5" /> YYSUB 搜剧
            </TabsTrigger>
          </TabsList>

          <TabsContent value="paste" className="mt-0">
            <form
              className="space-y-4 pt-1"
              onSubmit={(e) => {
                e.preventDefault();
                void handleSubmitPaste();
              }}
            >
              <Field label="链接或资源消息" hint="支持单条磁力、电驴、115 分享、完整资源帖，或直接粘贴 yysub.cc/resource/xxxx 链接。">
                <Textarea
                  className="min-h-36 bg-card text-[13px] leading-6"
                  value={text}
                  onChange={(e) => setText(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
                      e.preventDefault();
                      void handleSubmitPaste();
                    }
                  }}
                  placeholder="magnet:?xt=urn:btih:... 或 https://115cdn.com/s/... 或 https://www.yysub.cc/resource/43319"
                  autoFocus
                />
              </Field>
              {pastedYysubRid ? (
                <div className="flex items-center justify-between gap-2 rounded-md border border-primary/40 bg-primary/10 px-3 py-2 text-xs">
                  <span className="text-foreground">检测到 YYSUB 资源链接（#{pastedYysubRid}），可直接拉取季集与磁力列表。</span>
                  <Button type="button" size="sm" variant="outline" className="h-7 shrink-0 bg-card"
                    onClick={() => switchToPastedYysub(pastedYysubRid)}>
                    立即解析
                  </Button>
                </div>
              ) : null}
              {saveDirs.length > 1 ? (
                <Field label="默认保存目录（可选）">
                  <Select
                    value={dir}
                    onValueChange={setDir}
                    placeholder="按分类自动存放"
                    aria-label="保存目录"
                    options={saveDirs.map((d) => ({ value: d, label: d }))}
                  />
                </Field>
              ) : null}
              <div className="flex items-center justify-end gap-2 pt-1">
                <Button type="button" variant="outline" onClick={() => onOpenChange(false)} disabled={busy}>
                  取消
                </Button>
                <Button type="submit" disabled={busy || !text.trim()}>
                  {busy ? <LoaderCircle className="size-4 animate-spin" /> : <Plus className="size-4" />}
                  {busy ? '正在识别…' : pastedYysubRid ? '解析 YYSUB 资源' : '识别并加入待确认'}
                </Button>
              </div>
            </form>
          </TabsContent>

          <TabsContent value="yysub" className="mt-0 flex min-h-0 flex-1 flex-col gap-3 overflow-hidden">
            <form
              className="flex gap-2"
              onSubmit={(e) => {
                e.preventDefault();
                void runSearch(query);
              }}
            >
              <Input
                className="bg-card"
                placeholder="输入剧名 / 英文名（如 一杆入魂、Stick），或直接粘贴 yysub.cc/resource/43319"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
              <Button type="submit" variant="outline" disabled={anyBusy || !query.trim()}>
                {searching ? <LoaderCircle className="size-4 animate-spin" /> : <Search className="size-4" />}
                搜索
              </Button>
            </form>

            <div className="min-h-0 flex-1 overflow-y-auto rounded-lg border border-border/70 bg-card/50 p-3">
              {loadingRes ? (
                <div className="flex items-center justify-center gap-2 py-10 text-sm text-muted-foreground">
                  <LoaderCircle className="size-4 animate-spin" /> 正在拉取 YYSUB 资源列表…
                </div>
              ) : resource ? (
                <div className="space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border/60 pb-2">
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        {results && results.length > 1 ? (
                          <Button type="button" size="sm" variant="ghost" className="h-7 px-1.5"
                            onClick={() => { setResource(null); setPicked(new Set()); }}>
                            <ArrowLeft className="size-3.5" /> 返回
                          </Button>
                        ) : null}
                        <span className="font-medium text-sm truncate">
                          {resource.title}
                          {resource.detail?.original_title ? ` (${resource.detail.original_title})` : ''}
                        </span>
                        {resource.status_text ? (
                          <span className="text-xs text-muted-foreground">{resource.status_text}</span>
                        ) : null}
                      </div>
                    </div>
                    <span className="text-xs text-muted-foreground">共 {resource.items.length} 条 · 已选 {picked.size} 条</span>
                  </div>

                  {resource.seasons.length > 1 ? (
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="text-xs text-muted-foreground mr-1">季：</span>
                      {resource.seasons.map((s) => (
                        <button
                          key={s}
                          type="button"
                          onClick={() => { setSeason(s); setPicked(new Set()); }}
                          className={`rounded-md border px-2.5 py-0.5 text-xs font-medium ${
                            season === s
                              ? 'border-primary bg-primary/15 text-primary-ink'
                              : 'border-border bg-card text-muted-foreground hover:text-foreground'
                          }`}
                        >
                          第 {s} 季
                        </button>
                      ))}
                    </div>
                  ) : null}

                  {resource.formats.length > 1 ? (
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="text-xs text-muted-foreground mr-1">画质：</span>
                      {resource.formats.map((fmt) => (
                        <button
                          key={fmt}
                          type="button"
                          onClick={() => setFormatFilter(fmt)}
                          className={`rounded-md border px-2 py-0.5 text-xs ${
                            formatFilter === fmt
                              ? 'border-primary bg-primary/15 text-primary-ink'
                              : 'border-border bg-card text-muted-foreground hover:text-foreground'
                          }`}
                        >
                          {fmt}
                        </button>
                      ))}
                      <button
                        type="button"
                        onClick={() => setFormatFilter('')}
                        className={`rounded-md border px-2 py-0.5 text-xs ${
                          formatFilter === ''
                            ? 'border-primary bg-primary/15 text-primary-ink'
                            : 'border-border bg-card text-muted-foreground hover:text-foreground'
                        }`}
                      >
                        全部
                      </button>
                    </div>
                  ) : null}

                  {resource.restricted ? (
                    <p className="py-6 text-center text-xs text-destructive-ink">
                      未能读取到下载列表（可能本片暂无资源，或 Cookie 等级不足 / 已失效，请先在「设置 → YYSUB」测试登录态）。
                    </p>
                  ) : groupedByFormat.length === 0 ? (
                    <p className="py-6 text-center text-xs text-muted-foreground">当前筛选条件下没有可下载条目，可切换其他画质查看。</p>
                  ) : (
                    <div className="space-y-3">
                      {groupedByFormat.map(([fmt, items]) => {
                        const groupIds = items.map((i) => i.item_id);
                        const allChecked = groupIds.every((id) => picked.has(id));
                        return (
                          <div key={fmt} className="space-y-1.5">
                            <div className="flex items-center justify-between">
                              <span className="text-xs font-semibold text-foreground">{fmt}（{items.length}）</span>
                              <button
                                type="button"
                                onClick={() => toggleGroup(groupIds)}
                                className="text-xs text-primary-ink hover:underline"
                              >
                                {allChecked ? '取消全选本组' : '全选本组'}
                              </button>
                            </div>
                            <ul className="space-y-1">
                              {items.map((item) => {
                                const checked = picked.has(item.item_id);
                                return (
                                  <li key={item.item_id}>
                                    <button
                                      type="button"
                                      onClick={() => toggleItem(item.item_id)}
                                      className={`flex w-full items-start gap-2 rounded-md border px-2.5 py-1.5 text-left text-xs transition-colors ${
                                        checked
                                          ? 'border-primary/60 bg-primary/10 text-foreground'
                                          : 'border-border/60 bg-card/80 text-muted-foreground hover:text-foreground'
                                      }`}
                                    >
                                      {checked
                                        ? <CheckSquare className="mt-0.5 size-3.5 shrink-0 text-primary-ink" />
                                        : <Square className="mt-0.5 size-3.5 shrink-0" />}
                                      <span className="min-w-0 flex-1 break-all leading-5">{item.name}</span>
                                      {item.size ? <span className="shrink-0 tabular-nums text-[11px] opacity-80">{item.size}</span> : null}
                                    </button>
                                  </li>
                                );
                              })}
                            </ul>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              ) : results === null ? (
                <p className="py-10 text-center text-xs text-muted-foreground">
                  先在「设置 → YYSUB」保存登录 Cookie，然后在此输入片名搜索即可直接选季、选画质一键换取磁力入库。
                </p>
              ) : results.length === 0 ? (
                <p className="py-10 text-center text-xs text-muted-foreground">没有找到匹配的影视资源，换个关键词或英文原名试试。</p>
              ) : (
                <ul className="divide-y divide-border/60">
                  {results.map((item) => (
                    <li key={item.rid} className="flex items-center justify-between gap-3 py-2.5 first:pt-0 last:pb-0">
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-1.5 text-sm font-medium text-foreground">
                          <span className="truncate">{item.title}</span>
                          {item.original_title ? <span className="text-xs font-normal text-muted-foreground">({item.original_title})</span> : null}
                          {item.year ? <span className="text-xs font-normal text-muted-foreground tabular-nums">{item.year}</span> : null}
                          {item.category ? <span className="rounded bg-muted px-1.5 py-0.5 text-[11px] font-normal text-muted-foreground">{item.category}</span> : null}
                        </div>
                        <div className="text-[11px] text-muted-foreground">编号 #{item.rid}</div>
                      </div>
                      <Button type="button" size="sm" variant="outline" disabled={loadingRes}
                        onClick={() => void openResource(item.rid)}>
                        查看资源
                      </Button>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            {duplicateEpisodeCount > 0 ? (
              <div className="flex items-start gap-1.5 rounded-md border border-warning/40 bg-warning/10 px-2.5 py-1.5 text-xs text-warning-ink">
                <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
                <span>当前有 {duplicateEpisodeCount} 处同一集勾选了多个版本，建议同集只保留一个清晰度/版本，避免 115 转存时冲突。</span>
              </div>
            ) : null}

            {resource && saveDirs.length > 1 ? (
              <Field label="默认保存目录（可选）">
                <Select
                  value={dir}
                  onValueChange={setDir}
                  placeholder="按分类自动存放"
                  aria-label="保存目录"
                  options={saveDirs.map((d) => ({ value: d, label: d }))}
                />
              </Field>
            ) : null}

            <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
              <span className="text-xs text-muted-foreground">
                {resource && picked.size > 0 ? `将依次换取 ${picked.size} 条链接并自动补全文件名` : '勾选单集或点「全选本组」后提交'}
              </span>
              <div className="flex items-center gap-2 ml-auto">
                <Button type="button" variant="outline" onClick={() => onOpenChange(false)} disabled={busy}>
                  取消
                </Button>
                <Button type="button" disabled={busy || !resource || picked.size === 0}
                  onClick={() => void handleSubmitYysub()}>
                  {busy ? <LoaderCircle className="size-4 animate-spin" /> : <Plus className="size-4" />}
                  {busy ? '正在换链并识别…' : `获取磁力并加入待确认${picked.size > 0 ? ` (${picked.size})` : ''}`}
                </Button>
              </div>
            </div>
          </TabsContent>
        </Tabs>
      </DialogContent>
    </Dialog>
  );
}
