import { describe, expect, it } from 'vitest';
import { buildWantedPayload, defaultWantedEpisodes } from '@/lib/wantedEpisodes';
import { resolveSplitChild } from '@/lib/splitChild';

describe('defaultWantedEpisodes', () => {
  it('缺集默认勾、已入库默认不勾', () => {
    expect(defaultWantedEpisodes([21, 22, 23, 24], [21, 22, 23])).toEqual([24]);
    expect(defaultWantedEpisodes([1, 2], [])).toEqual([1, 2]);
    expect(defaultWantedEpisodes([1, 2], [1, 2])).toEqual([]);
  });
});

describe('buildWantedPayload', () => {
  it('整包勾选不传 wanted', () => {
    expect(buildWantedPayload([{ season: 1, episodes: [21, 22, 23, 24], selected: [21, 22, 23, 24] }])).toBeNull();
    expect(buildWantedPayload([{ season: null, episodes: [], selected: [] }])).toBeNull();
    expect(buildWantedPayload([])).toBeNull();
  });

  it('多集包只补缺集时带 wanted_pairs', () => {
    expect(buildWantedPayload([{ season: 1, episodes: [21, 22, 23, 24], selected: [24] }])).toEqual({
      wantedEpisodes: [24],
      wantedPairs: [[1, 24]],
    });
  });

  it('子集选集时单集条目一并并入，避免被 wanted 误过滤', () => {
    expect(buildWantedPayload([
      { season: 1, episodes: [21, 22, 23, 24], selected: [24] },
      { season: 1, episodes: [25], selected: [25] },
    ])).toEqual({ wantedEpisodes: [24, 25], wantedPairs: [[1, 24], [1, 25]] });
  });

  it('已入库集手动勾选洗版也进 wanted；季号未知只给集号', () => {
    expect(buildWantedPayload([{ season: null, episodes: [1, 2, 3], selected: [2, 3] }])).toEqual({
      wantedEpisodes: [2, 3],
      wantedPairs: [],
    });
  });
});

describe('resolveSplitChild', () => {
  it('普通任务返回 null', () => {
    expect(resolveSplitChild(null, null)).toBeNull();
    expect(resolveSplitChild(undefined, { partial: { landed: 1 } })).toBeNull();
    expect(resolveSplitChild(null, { selection_hints: { wanted_pairs: [[1, 24]] } })).toBeNull();
  });

  it('split_context 命中', () => {
    expect(resolveSplitChild(
      { split_file_id: '42', selection_hints: { movie_file: 'Movie.mkv' } },
      null,
    )).toEqual({ fileName: 'Movie.mkv', fileId: '42' });
  });

  it('存量 meta.storage 兜底且防御式读类型', () => {
    expect(resolveSplitChild(null, { split_file_id: 7, selection_hints: { movie_file: ' A.mkv ' } }))
      .toEqual({ fileName: 'A.mkv', fileId: '7' });
    expect(resolveSplitChild(null, { split_file_id: { bad: true }, selection_hints: 'nope' })).toBeNull();
    expect(resolveSplitChild('nope', [])).toBeNull();
  });
});
