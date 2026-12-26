import type {
  IParsedResource,
  ISplitCollectionItemInput,
  ISplitCollectionResult,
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
  /** 手动提交包含 115 分享 / 电驴 / 磁力链接的消息，自动识别并进入待确认列表。 */
  submit: (text: string, saveDirAlias?: string, replaceTaskId?: string) =>
    post<ITaskDetail>('tasks/submit', {
      text,
      save_dir_alias: saveDirAlias || null,
      replace_task_id: replaceTaskId || null,
    }, 60_000),
  /** 在电影多正片候选中选定保留的文件并立即触发核验整理入库。 */
  selectFile: (taskId: string, movieFile: string) =>
    post<{ ok: boolean }>(`tasks/${taskId}/select-file`, { movie_file: movieFile }),
  /** 扫描合集暂存目录并批量匹配 TMDB 电影信息，返回拆分预览列表。 */
  splitPreview: (
    taskId: string,
    payload?: {
      overrides?: Record<string, { title?: string; year?: number | null; tmdbid?: number | null }>;
      only_files?: string[];
    },
  ) => post<ISplitPreviewResponse>(`tasks/${taskId}/split-preview`, payload ?? {}, 60_000),
  /** 将勾选的合集电影文件拆分为独立子任务，零重下原地整理入库。 */
  splitCollection: (taskId: string, items: ISplitCollectionItemInput[]) =>
    post<ISplitCollectionResult>(`tasks/${taskId}/split-collection`, { items }, 60_000),
};
