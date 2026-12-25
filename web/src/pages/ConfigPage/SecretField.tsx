import { useState, type ComponentProps } from 'react';
import { Eye, EyeOff, Loader2, Lock } from 'lucide-react';
import { toast } from 'sonner';
import { configApi } from '@/api/config';
import { ToneBadge } from '@/components/app/StatusBadge';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { confirmDialog } from '@/lib/confirm';
import type { ISecretStatus } from '@/lib/types';
import { cn, errorMessage } from '@/lib/utils';
import { maskSensitiveValue } from './shared';

/** 32 字节随机数的 base64url，用作访问令牌。 */
function randomToken() {
  const bytes = crypto.getRandomValues(new Uint8Array(32));
  return btoa(String.fromCharCode(...bytes)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

/**
 * 敏感明文配置输入框（如代理地址、反代地址、机主 ID、媒体服务器地址/用户 ID）：
 * 非空且未聚焦时自动脱敏打码；点右侧眼睛按钮可临时查看明文，点进输入框即可正常编辑，
 * 全程保持 text 类型，避免浏览器密码管理器误弹「保存密码」。
 */
export function MaskedInput({
  value,
  onChange,
  className,
  onFocus,
  onBlur,
  ...rest
}: Omit<ComponentProps<typeof Input>, 'value' | 'type'> & { value: string }) {
  const [revealed, setRevealed] = useState(false);
  const [focused, setFocused] = useState(false);
  const hasValue = value.trim().length > 0;
  const masked = hasValue && !revealed && !focused;

  return (
    <div className="relative flex-1 min-w-0">
      <Input
        {...rest}
        type="text"
        value={masked ? maskSensitiveValue(value) : value}
        onChange={onChange}
        onFocus={(e) => {
          setFocused(true);
          onFocus?.(e);
        }}
        onBlur={(e) => {
          setFocused(false);
          onBlur?.(e);
        }}
        className={cn(
          'bg-card',
          hasValue && 'pr-9',
          masked && 'font-mono text-muted-foreground tracking-wider',
          className,
        )}
      />
      {hasValue ? (
        <button
          type="button"
          tabIndex={-1}
          aria-label={revealed ? '隐藏敏感内容' : '显示明文'}
          title={revealed ? '隐藏敏感内容' : '显示明文'}
          onMouseDown={(e) => e.preventDefault()}
          onClick={() => setRevealed((r) => !r)}
          className="absolute right-2 top-1/2 grid size-7 -translate-y-1/2 place-items-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
        >
          {revealed ? <EyeOff className="size-3.5" /> : <Eye className="size-3.5" />}
        </button>
      ) : null}
    </div>
  );
}

/**
 * 密钥：只显示是否已设置，可以替换或清除，读不回原值。
 * 已设置时收起为锁图标 + 打码占位条 +「更换 / 清除」，不再显示尴尬的空输入框；
 * 单独保存、立即生效，不经过页面底部的「保存并生效」。
 * generate：可随机生成一个令牌，生成后明文显示，便于保存前复制。
 */
export function SecretField({ name, secrets, onSaved, hint, placeholder, generate }: {
  name: string; secrets: ISecretStatus; onSaved: (status: ISecretStatus) => void;
  hint?: string; placeholder?: string; generate?: boolean;
}) {
  const item = secrets[name];
  const label = item?.label ?? name;
  const isSet = Boolean(item?.set);
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState('');
  const [revealed, setRevealed] = useState(false);
  const [busy, setBusy] = useState(false);

  const save = async (next: string | null) => {
    if (next === null && !(await confirmDialog({
      title: `清除「${label}」？`, description: '清除后相关功能会停用。', confirmText: '清除', destructive: true,
    }))) return;
    setBusy(true);
    try {
      onSaved(await configApi.saveSecrets({ [name]: next }));
      setValue('');
      setRevealed(false);
      setEditing(false);
      toast.success(next === null ? `已清除「${label}」` : `「${label}」已保存并生效`);
    } catch (e) {
      toast.error(errorMessage(e, '保存失败'));
    } finally {
      setBusy(false);
    }
  };

  const cancelEdit = () => {
    setEditing(false);
    setValue('');
    setRevealed(false);
  };

  return (
    <div className="min-w-0 space-y-1.5">
      <div className="flex items-center gap-2">
        <span className="text-[13px] font-medium leading-5">{label}</span>
        <ToneBadge tone={isSet ? 'success' : 'neutral'}>{isSet ? '已设置' : '未设置'}</ToneBadge>
      </div>

      {isSet && !editing ? (
        <div className="flex items-center gap-2">
          <div className="flex h-9 min-w-0 flex-1 items-center gap-2 rounded-md border border-border/80 bg-secondary/45 px-3 text-xs text-muted-foreground select-none">
            <Lock className="size-3.5 shrink-0 text-success-ink/85" />
            <span className="truncate font-mono tracking-[0.2em] text-foreground/75">••••••••••••</span>
          </div>
          <Button type="button" variant="outline" disabled={busy} onClick={() => setEditing(true)}>
            更换
          </Button>
          <Button
            type="button"
            variant="outline"
            disabled={busy}
            onClick={() => void save(null)}
            className="border-destructive/30 text-destructive-ink not-disabled:hover:border-destructive/50 not-disabled:hover:bg-destructive/10 not-disabled:hover:text-destructive-ink"
          >
            清除
          </Button>
        </div>
      ) : (
        <div className="flex flex-wrap items-center gap-2 sm:flex-nowrap">
          <div className="relative min-w-0 flex-1">
            <Input
              type={revealed ? 'text' : 'password'}
              autoComplete="new-password"
              className="bg-card pr-9"
              aria-label={label}
              value={value}
              placeholder={isSet ? '粘贴新密钥以替换原值' : placeholder}
              onChange={e => setValue(e.target.value)}
              onKeyDown={e => {
                if (e.key === 'Enter' && value.trim()) void save(value.trim());
                if (e.key === 'Escape' && isSet) cancelEdit();
              }}
            />
            {value ? (
              <button
                type="button"
                tabIndex={-1}
                aria-label={revealed ? '隐藏密钥' : '显示密钥'}
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => setRevealed((r) => !r)}
                className="absolute right-2 top-1/2 grid size-7 -translate-y-1/2 place-items-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground"
              >
                {revealed ? <EyeOff className="size-3.5" /> : <Eye className="size-3.5" />}
              </button>
            ) : null}
          </div>
          {generate && !value ? (
            <Button type="button" variant="outline" disabled={busy} onClick={() => { setValue(randomToken()); setRevealed(true); }}>
              生成
            </Button>
          ) : null}
          <Button type="button" variant="outline" disabled={busy || !value.trim()} onClick={() => void save(value.trim())}>
            {busy ? <Loader2 className="animate-spin" /> : null}保存
          </Button>
          {isSet ? (
            <Button type="button" variant="ghost" disabled={busy} onClick={cancelEdit}>
              取消
            </Button>
          ) : null}
        </div>
      )}

      {hint ? <p className="text-xs leading-5 text-muted-foreground">{hint}</p> : null}
    </div>
  );
}

/** Web 登录密码：已设置时默认收起为加密打码条，点「修改密码」再展开输入框。 */
export function PasswordField({ secrets, onSaved }: { secrets: ISecretStatus; onSaved: (status: ISecretStatus) => void }) {
  const isSet = Boolean(secrets.web_password?.set);
  const [editing, setEditing] = useState(false);
  const [current, setCurrent] = useState('');
  const [next, setNext] = useState('');
  const [confirm, setConfirm] = useState('');
  const [busy, setBusy] = useState(false);
  const mismatch = Boolean(confirm) && next !== confirm;

  const save = async (value: string | null) => {
    if (value === null && !(await confirmDialog({
      title: '清除管理台密码？',
      description: '清除后访问管理台不再需要登录，只在本机使用时才建议清除。',
      confirmText: '清除密码', destructive: true,
    }))) return;
    setBusy(true);
    try {
      onSaved(await configApi.saveSecrets({ web_password: value }, current));
      setCurrent(''); setNext(''); setConfirm(''); setEditing(false);
      toast.success(value === null ? '已清除 Web 登录密码' : '密码已更新，其他已登录的页面需要重新登录');
    } catch (e) {
      toast.error(errorMessage(e, '保存失败'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-3">
      <div className="flex items-center gap-2">
        <span className="text-[13px] font-medium leading-5">Web 登录密码</span>
        <ToneBadge tone={isSet ? 'success' : 'warning'}>{isSet ? '已设置' : '未设置，访问无需登录'}</ToneBadge>
      </div>

      {isSet && !editing ? (
        <div className="flex items-center gap-2">
          <div className="flex h-9 min-w-0 flex-1 items-center gap-2 rounded-md border border-border/80 bg-secondary/45 px-3 text-xs text-muted-foreground select-none">
            <Lock className="size-3.5 shrink-0 text-success-ink/85" />
            <span className="truncate font-mono tracking-[0.2em] text-foreground/75">••••••••••••</span>
          </div>
          <Button type="button" variant="outline" disabled={busy} onClick={() => setEditing(true)}>
            修改密码
          </Button>
        </div>
      ) : (
        <>
          <div className="grid gap-3 sm:grid-cols-3">
            {isSet ? (
              <Input type="password" autoComplete="current-password" className="bg-card" aria-label="当前密码"
                placeholder="当前密码" value={current} onChange={e => setCurrent(e.target.value)} />
            ) : null}
            <Input type="password" autoComplete="new-password" className="bg-card" aria-label="新密码"
              placeholder="新密码" value={next} onChange={e => setNext(e.target.value)} />
            <Input type="password" autoComplete="new-password" className="bg-card" aria-label="再次输入新密码"
              placeholder="再次输入新密码" value={confirm} onChange={e => setConfirm(e.target.value)}
              aria-invalid={mismatch || undefined} />
          </div>
          {mismatch ? <p className="text-xs text-destructive-ink">两次输入的新密码不一致</p> : null}
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" disabled={busy || !next || next !== confirm || (isSet && !current)}
              onClick={() => void save(next)}>
              {busy ? <Loader2 className="animate-spin" /> : null}{isSet ? '保存新密码' : '设置密码'}
            </Button>
            {isSet ? (
              <>
                <Button variant="outline" disabled={busy || !current} onClick={() => void save(null)}
                  className="border-destructive/30 text-destructive-ink not-disabled:hover:border-destructive/50 not-disabled:hover:bg-destructive/10 not-disabled:hover:text-destructive-ink">
                  清除密码
                </Button>
                <Button type="button" variant="ghost" disabled={busy}
                  onClick={() => { setEditing(false); setCurrent(''); setNext(''); setConfirm(''); }}>
                  取消
                </Button>
              </>
            ) : null}
          </div>
        </>
      )}

      <p className="text-xs leading-5 text-muted-foreground">
        至少 8 个字符；修改或清除要先输入当前密码。清除后再打开管理台会要求重新设置；忘记密码时删掉 data/secrets.json 里的 web_password 一项，再打开管理台重新设置。
      </p>
    </div>
  );
}
