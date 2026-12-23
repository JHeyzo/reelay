import { Link2, LoaderCircle, Plus } from 'lucide-react';
import { useState } from 'react';
import { toast } from 'sonner';
import { taskApi } from '@/api/tasks';
import { Field } from '@/components/app/Field';
import { Select } from '@/components/app/Select';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Textarea } from '@/components/ui/textarea';
import { refreshDashboard } from '@/hooks/useDashboard';
import type { ITaskDetail } from '@/lib/types';
import { errorMessage } from '@/lib/utils';

interface SubmitLinkDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  saveDirs?: string[];
  onSubmitted?: (task: ITaskDetail) => void;
}

/** 网页端手动提交链接弹窗：粘贴磁力、电驴、115 分享或完整资源帖，自动识别后直接进入「待确认」列表。 */
export function SubmitLinkDialog({ open, onOpenChange, saveDirs = [], onSubmitted }: SubmitLinkDialogProps) {
  const [text, setText] = useState('');
  const [dir, setDir] = useState('');
  const [busy, setBusy] = useState(false);

  const handleSubmit = async () => {
    const content = text.trim();
    if (!content || busy) return;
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

  return (
    <Dialog open={open} onOpenChange={(next) => { if (!busy) onOpenChange(next); }}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Link2 className="size-4 text-primary-ink" />
            添加链接到待确认
          </DialogTitle>
          <DialogDescription>
            粘贴磁力链接（magnet）、电驴（ed2k）、115 分享链接或完整资源消息，系统会自动识别片名与元数据并放入待确认列表。
          </DialogDescription>
        </DialogHeader>
        <form
          className="space-y-4 pt-1"
          onSubmit={(e) => {
            e.preventDefault();
            void handleSubmit();
          }}
        >
          <Field label="链接或资源消息" hint="支持直接粘贴单条磁力链接，或带片名/季集说明的完整消息。">
            <Textarea
              className="min-h-36 bg-card text-[13px] leading-6"
              value={text}
              onChange={(e) => setText(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
                  e.preventDefault();
                  void handleSubmit();
                }
              }}
              placeholder="magnet:?xt=urn:btih:... 或 https://115cdn.com/s/... 或 ed2k://|file|..."
              autoFocus
            />
          </Field>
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
              {busy ? '正在识别…' : '识别并加入待确认'}
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
