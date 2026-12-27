import { MoreHorizontal } from 'lucide-react';
import type { ReactNode } from 'react';
import { useEffect, useRef, useState } from 'react';
import { Button } from '@/components/ui/button';
import { cn } from '@/lib/utils';

export interface ActionMenuItem {
  key: string;
  label: string;
  hint?: string;
  icon?: ReactNode;
  destructive?: boolean;
  disabled?: boolean;
  dividerBefore?: boolean;
  onSelect: () => void;
}

/** 轻量「更多 ···」弹出菜单：用于把低频/危险操作收拢到单按钮，保持卡片与抽屉底栏简洁。 */
export function ActionMenu({
  items,
  label = '更多操作',
  side = 'bottom',
  align = 'right',
  disabled = false,
  buttonClassName,
}: {
  items: ActionMenuItem[];
  label?: string;
  side?: 'top' | 'bottom';
  align?: 'left' | 'right';
  disabled?: boolean;
  buttonClassName?: string;
}) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return undefined;
    const onMouseDown = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false);
    };
    document.addEventListener('mousedown', onMouseDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onMouseDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [open]);

  if (!items.length) return null;

  return (
    <div ref={rootRef} className="relative inline-flex shrink-0">
      <Button
        type="button"
        variant="ghost"
        size="icon"
        disabled={disabled}
        aria-label={label}
        aria-haspopup="menu"
        aria-expanded={open}
        title={label}
        onClick={() => setOpen((v) => !v)}
        className={cn('size-8 text-muted-foreground hover:text-foreground', buttonClassName)}
      >
        <MoreHorizontal className="size-4" />
      </Button>
      {open ? (
        <div
          role="menu"
          className={cn(
            'absolute z-50 min-w-[184px] rounded-xl border border-border bg-popover/98 p-1 text-xs shadow-overlay backdrop-blur-md',
            side === 'top' ? 'bottom-full mb-1.5' : 'top-full mt-1.5',
            align === 'right' ? 'right-0' : 'left-0',
          )}
        >
          {items.map((item) => (
            <div key={item.key}>
              {item.dividerBefore ? <div className="my-1 border-t border-border/70" /> : null}
              <button
                type="button"
                role="menuitem"
                disabled={item.disabled}
                onClick={() => {
                  setOpen(false);
                  item.onSelect();
                }}
                className={cn(
                  'flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left transition-colors disabled:pointer-events-none disabled:opacity-45',
                  item.destructive
                    ? 'text-destructive-ink hover:bg-destructive/12'
                    : 'text-foreground hover:bg-accent',
                )}
              >
                {item.icon ? <span className="shrink-0 [&>svg]:size-3.5">{item.icon}</span> : null}
                <span className="min-w-0 flex-1">
                  <span className="block font-medium leading-4">{item.label}</span>
                  {item.hint ? (
                    <span className="mt-0.5 block text-[11px] leading-3.5 text-muted-foreground">{item.hint}</span>
                  ) : null}
                </span>
              </button>
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}
