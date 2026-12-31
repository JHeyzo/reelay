/**
 * 拆包子任务（或用户已单选文件）的防御式识别。
 *
 * 身份来源（任一命中即视为已选定单文件，详情页不应再渲染父包拆分 UI）：
 * - 后端 get_task 扩展的 `split_context`（含 split_file / split_file_id / selection_hints.movie_file）；
 * - 存量任务 context.meta.storage.split_file_id；
 * - 存量任务 context.meta.storage.selection_hints.movie_file / storage.split_file。
 *
 * 字段一律防御式读取：类型不对就当没有，绝不抛错。
 */

export interface SplitChildInfo {
  /** 已选文件名；只有文件 ID 时为 null。 */
  fileName: string | null;
  /** 已选文件 ID；只有文件名时为 null。 */
  fileId: string | null;
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function asNonEmptyString(value: unknown): string | null {
  if (typeof value === 'string') {
    const trimmed = value.trim();
    return trimmed ? trimmed : null;
  }
  if (typeof value === 'number' && Number.isFinite(value)) return String(value);
  return null;
}

/**
 * @param splitContext 任务详情顶层 split_context（后端扩展，可能缺省）
 * @param metaStorage  context.meta.storage（存量任务兜底）
 * @returns 命中拆包子任务时返回已选文件信息，否则 null（普通任务）
 */
export function resolveSplitChild(
  splitContext: unknown,
  metaStorage: unknown,
): SplitChildInfo | null {
  const ctx = asRecord(splitContext);
  const storage = asRecord(metaStorage);

  const ctxFile = asRecord(ctx?.split_file);
  const ctxHints = asRecord(ctx?.selection_hints);
  const storageFile = asRecord(storage?.split_file);
  const storageHints = asRecord(storage?.selection_hints);

  const fileId =
    asNonEmptyString(ctx?.split_file_id)
    ?? asNonEmptyString(ctxFile?.id)
    ?? asNonEmptyString(storage?.split_file_id)
    ?? asNonEmptyString(storageFile?.id);
  const fileName =
    asNonEmptyString(ctxHints?.movie_file)
    ?? asNonEmptyString(ctxFile?.name)
    ?? asNonEmptyString(storageHints?.movie_file)
    ?? asNonEmptyString(storageFile?.name);

  if (!fileId && !fileName && !ctx) return null;
  // split_context 存在但字段全空也算拆包子任务（后端只在有身份时才输出它），
  // 此时 fileName/fileId 均为 null，UI 显示通用文案。
  return { fileName, fileId };
}
