import { Link2, Search } from 'lucide-react';
import { useState, type ReactNode } from 'react';
import type { ConcreteMediaSource, MediaSearchSource } from '@/api/search';
import { Sheet } from '@/components/app/Sheet';
import { PasteLinkWorkspace } from '@/components/media-search/PasteLinkWorkspace';
import { SearchWorkspace } from '@/components/media-search/SearchWorkspace';
import type { SubmitDialogOwnedEpisodes, SubmitDialogReplaceTask } from '@/lib/submitDialog';
import type { ITaskDetail } from '@/lib/types';
import { cn } from '@/lib/utils';

interface SubmitLinkDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  saveDirs?: string[];
  initialTab?: 'search' | 'paste' | 'yysub';
  initialSource?: MediaSearchSource;
  initialQuery?: string;
  originalTitle?: string;
  ownedEpisodes?: SubmitDialogOwnedEpisodes;
  replaceTask?: SubmitDialogReplaceTask;
  onSubmitted?: (task: ITaskDetail) => void;
}

/** 统一「搜片 / 粘贴链接」全高工作台抽屉：手机近似全屏顺滑滚动，桌面宽面板，自动识别裸链与多源聚合检索。 */
export function SubmitLinkDialog({
  open,
  onOpenChange,
  saveDirs = [],
  initialTab = 'search',
  initialSource,
  initialQuery = '',
  originalTitle = '',
  ownedEpisodes,
  replaceTask,
  onSubmitted,
}: SubmitLinkDialogProps) {
  const resolvedInitialTab: 'search' | 'paste' = initialTab === 'paste' ? 'paste' : 'search';
  const resolvedInitialSource: MediaSearchSource = initialSource ?? (initialTab === 'yysub' ? 'yysub' : 'all');

  const [tab, setTab] = useState<'search' | 'paste'>(resolvedInitialTab);
  const [pasteText, setPasteText] = useState('');
  const [dir, setDir] = useState('');
  const [busy, setBusy] = useState(false);
  const [footer, setFooter] = useState<ReactNode>(null);
  const [pendingRes, setPendingRes] = useState<{ source: ConcreteMediaSource; id: string; seq: number } | null>(null);
  const [lastOpenKey, setLastOpenKey] = useState('');

  // 每次重新打开工作台时按入口意图重置默认 Tab（在渲染期同步轻量对齐，不触发额外 effect 级联）
  const openKey = open ? `${resolvedInitialTab}|${resolvedInitialSource}|${initialQuery}|${replaceTask?.taskId ?? ''}` : '';
  if (open && openKey !== lastOpenKey) {
    setLastOpenKey(openKey);
    setTab(resolvedInitialTab);
    setDir('');
    setFooter(null);
  }

  const handleOpenChange = (next: boolean) => {
    if (!next && busy) return;
    onOpenChange(next);
  };

  const title = tab === 'search'
    ? (replaceTask ? '换源重搜 · 直存 115' : '搜片与入库工作台')
    : '粘贴链接 · 智能识别入库';

  const description = replaceTask
    ? '选定新源提交后将自动关闭原任务并清理旧暂存'
    : tab === 'search'
      ? '跨站聚合搜片或直接粘贴链接，选好版本一键入队'
      : '支持 115 分享 / 电驴 / 磁力裸链自动识别，可先确认再直存 115';

  return (
    <Sheet
      open={open}
      onOpenChange={handleOpenChange}
      title={title}
      description={description}
      footer={footer}
      className="sm:max-w-2xl"
    >
      <div className="space-y-3.5">
        {/* 顶部极简分段切换 */}
        <div className="grid grid-cols-2 gap-1 rounded-xl border border-border/80 bg-secondary/45 p-1">
          <button
            type="button"
            onClick={() => setTab('search')}
            className={cn(
              'press flex items-center justify-center gap-1.5 rounded-lg py-1.5 text-xs font-semibold transition-colors',
              tab === 'search'
                ? 'bg-card text-foreground shadow-xs'
                : 'text-muted-foreground hover:text-foreground',
            )}
          >
            <Search className="size-3.5" />
            聚合搜片
          </button>
          <button
            type="button"
            onClick={() => setTab('paste')}
            className={cn(
              'press flex items-center justify-center gap-1.5 rounded-lg py-1.5 text-xs font-semibold transition-colors',
              tab === 'paste'
                ? 'bg-card text-foreground shadow-xs'
                : 'text-muted-foreground hover:text-foreground',
            )}
          >
            <Link2 className="size-3.5" />
            粘贴链接
          </button>
        </div>

        <SearchWorkspace
          active={tab === 'search'}
          open={open}
          initialSource={resolvedInitialSource}
          initialQuery={initialQuery}
          originalTitle={originalTitle}
          saveDirs={saveDirs}
          dir={dir}
          onDirChange={setDir}
          ownedEpisodes={ownedEpisodes}
          replaceTask={replaceTask}
          busy={busy}
          onBusyChange={setBusy}
          pendingOpenResource={pendingRes}
          onSwitchToPaste={(pasted) => {
            setPasteText(pasted);
            setTab('paste');
          }}
          onSubmitted={onSubmitted}
          onClose={() => onOpenChange(false)}
          onFooterChange={setFooter}
        />

        <PasteLinkWorkspace
          active={tab === 'paste'}
          text={pasteText}
          onTextChange={setPasteText}
          saveDirs={saveDirs}
          dir={dir}
          onDirChange={setDir}
          replaceTask={replaceTask}
          busy={busy}
          onBusyChange={setBusy}
          onOpenWebResource={(src, rid) => {
            setTab('search');
            setPendingRes({ source: src, id: rid, seq: Date.now() });
          }}
          onSubmitted={onSubmitted}
          onClose={() => onOpenChange(false)}
          onFooterChange={setFooter}
        />
      </div>
    </Sheet>
  );
}
