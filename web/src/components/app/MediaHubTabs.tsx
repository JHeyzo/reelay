import { NavLink, useLocation } from 'react-router-dom';
import { useDashboard } from '@/hooks/useDashboard';
import { cn } from '@/lib/utils';

const HUB_TABS = [
  { path: '/library', label: '已入库' },
  { path: '/subscriptions', label: '追剧' },
  { path: '/tasks', label: '记录', badge: 'failed' as const },
  { path: '/storage', label: '115目录' },
] as const;

/** 「影库」4 合 1 统一分段导航：手机端下划线直达切换，桌面端同步一致。 */
export function MediaHubTabs({ className }: { className?: string }) {
  const { pathname } = useLocation();
  const { dashboard } = useDashboard();
  const failed = dashboard?.counts?.failed ?? 0;

  return (
    <nav
      aria-label="影库分类"
      className={cn(
        'mb-4 flex items-center gap-1 border-b border-border/80',
        className,
      )}
    >
      {HUB_TABS.map((tab) => {
        const active = pathname.startsWith(tab.path);
        const showFailed = 'badge' in tab && tab.badge === 'failed' && failed > 0;
        return (
          <NavLink
            key={tab.path}
            to={tab.path}
            className={cn(
              'press relative inline-flex flex-1 items-center justify-center gap-1.5 pb-2.5 pt-1 text-[13.5px] transition-colors sm:flex-none sm:px-4',
              active
                ? 'font-semibold text-foreground after:absolute after:inset-x-3 after:bottom-0 after:h-[2px] after:rounded-full after:bg-primary'
                : 'text-muted-foreground hover:text-foreground',
            )}
          >
            <span>{tab.label}</span>
            {showFailed ? (
              <span className="rounded-full bg-destructive/20 px-1.5 font-mono text-[10.5px] font-semibold leading-4 text-destructive-ink tabular-nums">
                {failed > 99 ? '99+' : failed}
              </span>
            ) : null}
          </NavLink>
        );
      })}
    </nav>
  );
}
