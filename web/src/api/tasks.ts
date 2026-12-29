import type {
  ILinkPreviewResult,
  ILinkSubmitOverrides,
  IParsedResource,
  ISplitCollectionItemInput,
  ISplitCollectionResult,
  ISplitPreviewJobResponse,
  ISplitPreviewResponse,
  ITaskDetail,
  ITaskSummary,
} from '@/lib/types';
import { get, patch, post, query } from './request';

/** 任务操作的接口（POST /api/tasks/<id>/<endpoint>）。accept-partial：转存只到一部分时按已到的文件继续；
 *  abandon：放弃这次转存，删除暂存目录后忽略。 */
export type TaskEndpoint = 'approve' | 'reject' | 'retry' | 'reparse' | 'reorganize' | 'reconcile'
  | 'accept-partial' | 'abandon';

export interface ITaskFilters {
  /** 可传逗号分隔的多个状态。 */
  state?: string;
  source?: string;
  query?: string;
  limit?: number;
  offset?: number;
}

export interface IBatchResult {
  done: number;
  failed: Array<{ task_id: string; error: string }>;
}

export const taskApi = {
  list: (filters: ITaskFilters = {}) => get<{ items: ITaskSummary[] }>(`tasks${query({ ...filters })}`),
  get: (taskId: string) => get<ITaskDetail>(`tasks/${taskId}`),
  act: (taskId: string, endpoint: TaskEndpoint, body?: unknown) =>
    post<{ ok: boolean }>(`tasks/${taskId}/${endpoint}`, body),
  /** 修正识别结果，返回更新后的详情。 */
  correct: (taskId: string, values: Partial<IParsedResource>) =>
    patch<ITaskDetail>(`tasks/${taskId}/parsed`, { values }),
  /** saveDirAlias 只对 approve 生效：统一改存到该目录。reject 对失败或待人工的任务是「忽略」，abandon 是「取消任务并清理暂存目录」。 */
  batch: (taskIds: string[], action: 'approve' | 'reject' | 'retry' | 'reparse' | 'abandon', saveDirAlias?: string) =>
    post<IBatchResult>('tasks/batch', { task_ids: taskIds, action, save_dir_alias: saveDirAlias || null }),
  /** 粘贴链接即时预识别（自动区分是否配置 AI，并经 TMDB 补全元数据与目标目录）。 */
  previewLink: (
    text: string,
    options?: {
      useAi?: boolean;
      overrides?: ILinkSubmitOverrides;
    },
  ) => post<ILinkPreviewResult>('tasks/preview-link', {
    text,
    ...(options?.useAi !== undefined ? { use_ai: options.useAi } : {}),
    ...(options?.overrides ? { overrides: options.overrides } : {}),
  }, 60_000),
  /** 手动提交包含 115 分享 / 电驴 / 磁力链接的消息，支持直存 115 或送审片，并携带预览确认的覆盖字段。 */
  submit: (
    text: string,
    saveDirAlias?: string,
    replaceTaskId?: string,
    options?: {
      autoApprove?: boolean;
      overrides?: ILinkSubmitOverrides;
      useAi?: boolean;
    },
  ) =>
    post<ITaskDetail>('tasks/submit', {
      text,
      save_dir_alias: saveDirAlias || null,
      replace_task_id: replaceTaskId || null,
      auto_approve: Boolean(options?.autoApprove),
      ...(options?.overrides ? { overrides: options.overrides } : {}),
      ...(options?.useAi !== undefined ? { use_ai: options.useAi } : {}),
    }, 60_000),
  /** 在电影多正片候选中选定保留的文件并立即触发核验整理入库。 */
  selectFile: (taskId: string, movieFile: string) =>
    post<{ ok: boolean }>(`tasks/${taskId}/select-file`, { movie_file: movieFile }),
  /** 在剧集多文件候选中选定要保留入库的多个文件并立即触发核验整理入库。 */
  selectFiles: (taskId: string, keepFiles: string[]) =>
    post<{ ok: boolean }>(`tasks/${taskId}/select-file`, { keep_files: keepFiles }),
  /** 扫描合集暂存目录/115分享并支持两段式分批匹配 TMDB 电影信息（兼容单文件重查）。 */
  splitPreview: (
    taskId: string,
    payload?: {
      overrides?: Record<string, { title?: string; year?: number | null; tmdbid?: number | null }>;
      only_files?: string[];
      scan_only?: boolean;
      force_refresh?: boolean;
    },
  ) => post<ISplitPreviewResponse>(`tasks/${taskId}/split-preview`, payload ?? {}, 120_000),
  /** 启动或复用服务端后台拆包预览任务（手机切后台不断线、进度不丢）。 */
  startSplitPreviewJob: (taskId: string, payload?: { force_refresh?: boolean }) =>
    post<ISplitPreviewJobResponse>(`tasks/${taskId}/split-preview/job`, payload ?? {}, 20_000),
  /** 短轮询获取服务端后台拆包预览任务最新进度与结果。 */
  getSplitPreviewJob: (taskId: string) =>
    get<ISplitPreviewJobResponse>(`tasks/${taskId}/split-preview/job`, 15_000),
  /** 将勾选的合集电影文件拆分为独立子任务（暂存原地整理 / 分享独立转存）。 */
  splitCollection: (taskId: string, items: ISplitCollectionItemInput[]) =>
    post<ISplitCollectionResult>(`tasks/${taskId}/split-collection`, { items }, 120_000),
};
