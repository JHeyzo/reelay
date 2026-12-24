import {
  ArrowRight, Check, ChevronDown, ChevronRight, CircleAlert, Copy, File, FileVideo, Folder, FolderOpen, Hash, House, Loader2, Pencil, RefreshCw, Trash2,
} from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { toast } from 'sonner';
import { storageApi } from '@/api/storage';
import { EmptyState } from '@/components/app/EmptyState';
import { MediaHubTabs } from '@/components/app/MediaHubTabs';
import { Page } from '@/components/app/Page';
import { Panel } from '@/components/app/Panel';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { Skeleton } from '@/components/ui/skeleton';
import { useDirListing } from '@/hooks/useDirListing';
import { confirmDialog } from '@/lib/confirm';
import { cn, copyText, errorMessage } from '@/lib/utils';

const VIDEO_EXT_RE = /\.(mkv|mp4|avi|ts|m2ts|mov|wmv|flv|webm|iso|rmvb)$/i;

function formatFileSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '—';
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(2)} GB`;
  if (bytes >= 1024 ** 2) return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${bytes} B`;
}

function useCopy() {
  const [copied, setCopied] = useState<string | null>(null);
  const timer = useRef(0);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  const copy = (id: string) => {
    copyText(id).then(() => {
      setCopied(id);
      toast.success(`编号 ${id} 已复制`);
      window.clearTimeout(timer.current);
      timer.current = window.setTimeout(() => setCopied(null), 1600);
    }).catch(() => toast.error('无法访问剪贴板，请手动复制'));
  };
  return { copied, copy };
}

export default function StoragePage() {
  const dir = useDirListing(undefined, { includeFiles: true });
  const [manualCid, setManualCid] = useState('');
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [renaming, setRenaming] = useState<{ id: string; name: string; isDir: boolean } | null>(null);
  const [renameInput, setRenameInput] = useState('');
  const [mutatingId, setMutatingId] = useState<string | null>(null);
  const { copied, copy } = useCopy();
  const { cid: current, path, items, files, next } = dir;
  const busy = dir.loading || dir.loadingMore || mutatingId !== null;
  const error = dir.loading ? '' : dir.error;

  const jump = () => {
    const cid = manualCid.trim();
    if (!/^[0-9]+$/.test(cid)) {
      toast.error('目录编号必须是纯数字');
      return;
    }
    dir.open(cid, cid === '0' ? [] : [{ id: cid, name: `目录 ${cid}` }]);
  };

  const openRename = (id: string, name: string, isDir: boolean) => {
    setRenaming({ id, name, isDir });
    setRenameInput(name);
  };

  const submitRename = async () => {
    if (!renaming) return;
    const nextName = renameInput.trim();
    if (!nextName || nextName === renaming.name) {
      setRenaming(null);
      return;
    }
    setMutatingId(renaming.id);
    try {
      await storageApi.rename(renaming.id, nextName);
      toast.success(`已重命名为「${nextName}」`);
      setRenaming(null);
      dir.reload();
    } catch (err) {
      toast.error(errorMessage(err, '重命名失败'));
    } finally {
      setMutatingId(null);
    }
  };

  const trashItem = async (id: string, name: string, isDir: boolean) => {
    const ok = await confirmDialog({
      title: `将${isDir ? '文件夹' : '文件'}移入 115 回收站？`,
      description: `「${name}」将被移入 115 回收站（可在 115 客户端回收站恢复，不做永久删除）。${isDir ? '文件夹内的子文件也会一并移入回收站。' : ''}`,
      confirmText: '移入回收站',
      destructive: true,
    });
    if (!ok) return;
    setMutatingId(id);
    try {
      await storageApi.trash([id]);
      toast.success(`已移入 115 回收站：「${name}」`);
      dir.reload();
    } catch (err) {
      toast.error(errorMessage(err, '移入回收站失败'));
    } finally {
      setMutatingId(null);
    }
  };

  const firstLoad = !dir.ready && items.length === 0 && files.length === 0 && !error;
  const isEmpty = items.length === 0 && files.length === 0;

  return (
    <Page
      title="影库"
      actions={(
        <Button variant="outline" size="sm" className="bg-card" disabled={busy} onClick={dir.reload}>
          <RefreshCw className={cn(busy && 'animate-spin')} />刷新
        </Button>
      )}
    >
      <MediaHubTabs />
      <Panel bodyClassName="p-0 overflow-hidden">
        <div className="flex items-center gap-3 border-b border-border/70 px-4 py-2.5 sm:px-5">
          <nav aria-label="当前位置" className="min-w-0 flex-1 overflow-x-auto">
            <ol className="flex items-center gap-0.5 whitespace-nowrap text-sm">
              <li>
                <button
                  type="button"
                  disabled={busy || path.length === 0}
                  onClick={() => dir.open('0', [])}
                  className={cn(
                    'inline-flex min-h-9 items-center gap-1.5 rounded-md px-2 font-medium transition-colors sm:min-h-8',
                    path.length ? 'text-muted-foreground hover:bg-muted hover:text-foreground' : 'text-foreground',
                  )}
                >
                  <House className="size-4" />全部文件
                </button>
              </li>
              {path.map((crumb, i) => {
                const last = i === path.length - 1;
                return (
                  <li key={crumb.id} className="flex items-center gap-0.5">
                    <ChevronRight className="size-3.5 shrink-0 text-muted-foreground/60" />
                    <button
                      type="button"
                      disabled={busy || last}
                      aria-current={last ? 'page' : undefined}
                      onClick={() => dir.open(crumb.id, path.slice(0, i + 1))}
                      className={cn(
                        'inline-flex min-h-9 max-w-56 items-center rounded-md px-2 font-medium transition-colors sm:min-h-8',
                        last ? 'text-foreground' : 'text-muted-foreground hover:bg-muted hover:text-foreground',
                      )}
                    >
                      <span className="truncate">{crumb.name}</span>
                    </button>
                  </li>
                );
              })}
            </ol>
          </nav>
          {current !== '0' ? (
            <button
              type="button"
              onClick={() => copy(current)}
              title="复制当前目录编号"
              className="hidden min-h-8 shrink-0 items-center gap-1.5 rounded-md px-2 text-xs text-muted-foreground transition-colors hover:bg-muted hover:text-foreground sm:inline-flex"
            >
              <Hash className="size-3.5" />
              <span className="font-mono tabular-nums">{current}</span>
              {copied === current ? <Check className="size-3.5 text-success-ink" /> : <Copy className="size-3.5" />}
            </button>
          ) : null}
        </div>

        {error ? (
          <div role="alert" className="flex flex-col items-center px-6 py-14 text-center">
            <span className="grid size-11 place-items-center rounded-full bg-destructive/10 text-destructive-ink">
              <CircleAlert className="size-5" />
            </span>
            <p className="mt-4 text-sm font-medium">无法读取这个目录</p>
            <p className="mt-1 max-w-sm text-xs leading-5 text-muted-foreground">{error}</p>
            <div className="mt-5 flex flex-wrap justify-center gap-2">
              <Button variant="outline" onClick={dir.reload}><RefreshCw />重新查询</Button>
              <Button asChild variant="ghost" className="text-primary-ink">
                <Link to="/config?tab=connections">检查 115 连接<ArrowRight /></Link>
              </Button>
            </div>
          </div>
        ) : firstLoad ? (
          <div className="space-y-1 p-2" role="status" aria-label="正在读取目录">
            {[0, 1, 2, 3, 4].map((i) => <Skeleton key={i} className="h-11 rounded-lg" />)}
          </div>
        ) : isEmpty ? (
          <EmptyState
            icon={FolderOpen}
            title="这个目录是空的"
            description={next !== null ? '可以继续加载后面的内容。' : '当前目录下没有子文件夹或文件。'}
            className="m-4 border-none py-12"
          />
        ) : (
          <ul className={cn('divide-y divide-border/60 transition-opacity', busy && 'opacity-60')}>
            {items.map((item) => (
              <li key={`dir:${item.id}`} className="group flex items-center gap-1 px-2 py-1 transition-colors hover:bg-muted/60 sm:px-3">
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => dir.open(item.id, [...path, { id: item.id, name: item.name }])}
                  className="flex min-h-11 min-w-0 flex-1 items-center gap-3 rounded-lg px-2 text-left"
                >
                  <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-primary/10 text-primary-ink">
                    <Folder className="size-4" />
                  </span>
                  <span className="min-w-0 flex-1 truncate text-sm font-medium">{item.name}</span>
                </button>
                <button
                  type="button"
                  aria-label={`复制「${item.name}」的目录编号 ${item.id}`}
                  title={`复制目录编号 ${item.id}`}
                  onClick={() => copy(item.id)}
                  className="hidden h-8 shrink-0 items-center gap-1.5 rounded-md px-2 text-xs text-muted-foreground transition hover:bg-card hover:text-foreground focus-visible:opacity-100 sm:inline-flex sm:opacity-0 sm:group-hover:opacity-100"
                >
                  <span className="font-mono text-[11px] tabular-nums">{item.id}</span>
                  {copied === item.id ? <Check className="size-3.5 text-success-ink" /> : <Copy className="size-3.5" />}
                </button>
                <button
                  type="button"
                  disabled={busy}
                  aria-label={`重命名文件夹「${item.name}」`}
                  title="重命名"
                  onClick={() => openRename(item.id, item.name, true)}
                  className="grid size-9 shrink-0 place-items-center rounded-md text-muted-foreground transition hover:bg-card hover:text-foreground sm:size-8 sm:opacity-0 sm:group-hover:opacity-100 focus-visible:opacity-100"
                >
                  <Pencil className="size-3.5" />
                </button>
                <button
                  type="button"
                  disabled={busy}
                  aria-label={`将文件夹「${item.name}」移入 115 回收站`}
                  title="移入 115 回收站"
                  onClick={() => void trashItem(item.id, item.name, true)}
                  className="grid size-9 shrink-0 place-items-center rounded-md text-destructive-ink/80 transition hover:bg-destructive/12 hover:text-destructive-ink sm:size-8 sm:opacity-0 sm:group-hover:opacity-100 focus-visible:opacity-100"
                >
                  {mutatingId === item.id ? <Loader2 className="size-3.5 animate-spin" /> : <Trash2 className="size-3.5" />}
                </button>
                <button
                  type="button"
                  disabled={busy}
                  aria-label={`打开「${item.name}」`}
                  onClick={() => dir.open(item.id, [...path, { id: item.id, name: item.name }])}
                  className="grid size-9 shrink-0 place-items-center rounded-md text-muted-foreground/70 transition-colors group-hover:text-foreground sm:size-8"
                >
                  <ChevronRight className="size-4" />
                </button>
              </li>
            ))}
            {files.map((file) => {
              const isVideo = VIDEO_EXT_RE.test(file.name);
              return (
                <li key={`file:${file.id}`} className="group flex items-center gap-1 px-2 py-1 transition-colors hover:bg-muted/40 sm:px-3">
                  <div className="flex min-h-11 min-w-0 flex-1 items-center gap-3 px-2">
                    <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-secondary text-muted-foreground">
                      {isVideo ? <FileVideo className="size-4 text-primary-ink" /> : <File className="size-4" />}
                    </span>
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-sm text-foreground">{file.name}</p>
                      <p className="font-mono text-[11px] tabular-nums text-muted-foreground">{formatFileSize(file.size)}</p>
                    </div>
                  </div>
                  <button
                    type="button"
                    disabled={busy}
                    aria-label={`重命名文件「${file.name}」`}
                    title="重命名"
                    onClick={() => openRename(file.id, file.name, false)}
                    className="grid size-9 shrink-0 place-items-center rounded-md text-muted-foreground transition hover:bg-card hover:text-foreground sm:size-8 sm:opacity-0 sm:group-hover:opacity-100 focus-visible:opacity-100"
                  >
                    <Pencil className="size-3.5" />
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    aria-label={`将文件「${file.name}」移入 115 回收站`}
                    title="移入 115 回收站"
                    onClick={() => void trashItem(file.id, file.name, false)}
                    className="grid size-9 shrink-0 place-items-center rounded-md text-destructive-ink/80 transition hover:bg-destructive/12 hover:text-destructive-ink sm:size-8 sm:opacity-0 sm:group-hover:opacity-100 focus-visible:opacity-100"
                  >
                    {mutatingId === file.id ? <Loader2 className="size-3.5 animate-spin" /> : <Trash2 className="size-3.5" />}
                  </button>
                </li>
              );
            })}
          </ul>
        )}

        {next !== null && !error ? (
          <div className="border-t border-border/70 p-3 text-center">
            <Button variant="outline" disabled={busy} onClick={() => void dir.loadMore()}>加载更多</Button>
          </div>
        ) : null}
      </Panel>

      <div className="mt-4 overflow-hidden rounded-xl border border-border bg-card/60">
        <button
          type="button"
          onClick={() => setShowAdvanced((v) => !v)}
          aria-expanded={showAdvanced}
          className="flex min-h-11 w-full items-center justify-between gap-3 px-4 py-2.5 text-left text-[13px] font-medium text-foreground transition-colors hover:bg-muted/40"
        >
          <span className="flex items-center gap-2">
            <Hash className="size-4 text-muted-foreground" />知道目录编号？直接定位
          </span>
          <ChevronDown className={cn('size-4 shrink-0 text-muted-foreground transition-transform', showAdvanced && 'rotate-180')} />
        </button>
        {showAdvanced ? (
          <div className="space-y-2.5 border-t border-border/70 px-4 py-3">
            <form className="flex max-w-md gap-2" onSubmit={(e) => { e.preventDefault(); jump(); }}>
              <Input
                aria-label="目录编号"
                inputMode="numeric"
                value={manualCid}
                onChange={(e) => setManualCid(e.target.value)}
                className="bg-card font-mono"
                placeholder="输入目录编号"
              />
              <Button type="submit" variant="outline" className="bg-card" disabled={busy || !manualCid.trim()}>定位</Button>
            </form>
            <p className="text-xs leading-5 text-muted-foreground">
              一般使用不需要关心目录编号，只在对接外部工具时才用得到。保存目录在
              <Link to="/config" className="mx-0.5 font-medium text-primary-ink hover:underline">设置</Link>中修改。
            </p>
          </div>
        ) : null}
      </div>

      <Dialog open={renaming !== null} onOpenChange={(open) => { if (!open && mutatingId === null) setRenaming(null); }}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>重命名{renaming?.isDir ? '文件夹' : '文件'}</DialogTitle>
            <DialogDescription>将同步修改 115 网盘中的实际名称，不包含斜杠。</DialogDescription>
          </DialogHeader>
          <form
            className="space-y-4"
            onSubmit={(e) => {
              e.preventDefault();
              void submitRename();
            }}
          >
            <Input
              value={renameInput}
              onChange={(e) => setRenameInput(e.target.value)}
              placeholder="输入新名称"
              autoFocus
              disabled={mutatingId !== null}
            />
            <DialogFooter>
              <Button type="button" variant="outline" disabled={mutatingId !== null} onClick={() => setRenaming(null)}>取消</Button>
              <Button type="submit" disabled={mutatingId !== null || !renameInput.trim() || renameInput.trim() === renaming?.name}>
                {mutatingId !== null ? <Loader2 className="animate-spin" /> : null}
                确认重命名
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </Page>
  );
}
