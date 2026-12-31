/**
 * 多集包「展开选集」的纯逻辑：缺集默认勾、已入库默认不勾（可手动勾选洗版），
 * 提交时把只要的集数汇总成 wanted_episodes / wanted_pairs 传给后端，
 * 后端持久化到任务 storage.selection_hints，执行端只转存这些集。
 *
 * 注意：搜片资源没有「未播集」数据（无 aired 信息），因此不做未播集禁用；
 * 未播集若被勾选，包里没有该集时任务会自然失败/待人工，不会误入库。
 */

export interface WantedPickItem {
  /** 条目所属季；未知为 null（此时只贡献集号，不贡献 (季,集) 对）。 */
  season: number | null;
  /** 条目覆盖的全部集号（单集条目长度为 1，无集号条目为空）。 */
  episodes: number[];
  /** 用户当前勾选的集号（已按缺集默认/手动调整解析后的有效选择）。 */
  selected: number[];
}

/** 多集条目的默认勾选：只勾缺集，已入库集默认不勾。 */
export function defaultWantedEpisodes(episodes: number[], ownedEpisodes: number[]): number[] {
  const owned = new Set(ownedEpisodes);
  return episodes.filter((ep) => !owned.has(ep));
}

export interface WantedPayload {
  wantedEpisodes: number[];
  wantedPairs: Array<[number, number]>;
}

/**
 * 汇总已选条目的 wanted 载荷。
 *
 * 全部条目都整包勾选（或没有任何带集号的条目）时返回 null —— 不传 wanted，
 * 按整包转存，避免把包内未标注的特典/额外集误排除。
 * 只要有任一条目是子集选择，就把所有带集号条目的勾选集并集传出：
 * wanted 在后端作用于整个任务，单集条目不并入会被误过滤掉。
 */
export function buildWantedPayload(items: WantedPickItem[]): WantedPayload | null {
  const keyed = items.filter((it) => it.episodes.length > 0);
  if (keyed.length === 0) return null;
  const hasSubset = keyed.some((it) => {
    const selected = new Set(it.selected);
    return it.episodes.some((ep) => !selected.has(ep));
  });
  if (!hasSubset) return null;

  const episodeSet = new Set<number>();
  const pairKeys = new Set<string>();
  const wantedPairs: Array<[number, number]> = [];
  for (const it of keyed) {
    for (const ep of it.selected) {
      if (!Number.isInteger(ep) || ep <= 0) continue;
      episodeSet.add(ep);
      if (it.season !== null && Number.isInteger(it.season) && it.season >= 0) {
        const key = `${it.season}:${ep}`;
        if (!pairKeys.has(key)) {
          pairKeys.add(key);
          wantedPairs.push([it.season, ep]);
        }
      }
    }
  }
  if (episodeSet.size === 0) return null;
  wantedPairs.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  return {
    wantedEpisodes: [...episodeSet].sort((a, b) => a - b),
    wantedPairs,
  };
}
