import { at, text } from '@/lib/values';
import type { PluginEditorProps } from '../types';
import { Branch, FolderInputNode, GraphCanvas, RootNode, RuleNode } from './FlowGraph';

const CHIP = 'rounded bg-muted px-1.5 py-px text-[11px] text-foreground/85';
const LABEL = 'mr-1 text-muted-foreground';

/** 按媒体类型（plugins.organizer.type_dirs）的流程图：与后端 type_dir 的判断顺序一致——
 *  先按有无季集区分动漫剧集 / 动漫电影（类型为动漫或题材含动画），再按 TMDB 类型分到电影 / 剧集；文件夹名在图上直接改。 */
export function TypeDirsFlow({ section, setSection }: PluginEditorProps) {
  const dirs = at(section, 'type_dirs');
  const set = (key: string) => (value: string) =>
    setSection(s => ({ ...s, type_dirs: { ...at(s, 'type_dirs'), [key]: value } }));
  const animeTv = text(dirs.anime_tv).trim();
  const animeMovie = text(dirs.anime_movie).trim();
  return (
    <div className="space-y-3">
      <p className="max-w-3xl text-xs leading-5 text-muted-foreground">
        从左往右：按编号依次判断，归入第一个满足的文件夹；文件夹名直接在右侧修改，只放一层。动漫按有无季集分别放进「动漫剧集 / 动漫电影」，避免在 Jellyfin 同一个库里剧集与电影混扫；留空时按剧集 / 电影归入。
      </p>
      <GraphCanvas>
        <Branch
          node={<RootNode />}
          children={[
            <Branch
              key="anime_tv"
              node={(
                <RuleNode order={1} hint="动漫 + 有季/集" dashed={!animeTv}>
                  {animeTv ? (
                    <>
                      <span className={CHIP}><span className={LABEL}>类型</span>动漫 / 动画</span>
                      <span className="py-px text-[11px] text-muted-foreground">且</span>
                      <span className={CHIP}><span className={LABEL}>形态</span>有季集</span>
                    </>
                  ) : <span className="py-px text-xs text-muted-foreground">动漫剧集不单独分，按剧集归入</span>}
                </RuleNode>
              )}
              children={[
                <FolderInputNode key="dir" label="动漫剧集文件夹" value={text(dirs.anime_tv)} placeholder="留空归入剧集" onChange={set('anime_tv')} />,
              ]}
            />,
            <Branch
              key="anime_movie"
              node={(
                <RuleNode order={2} hint="动漫 + 无季集" dashed={!animeMovie}>
                  {animeMovie ? (
                    <>
                      <span className={CHIP}><span className={LABEL}>类型</span>动漫 / 动画</span>
                      <span className="py-px text-[11px] text-muted-foreground">且</span>
                      <span className={CHIP}><span className={LABEL}>形态</span>电影</span>
                    </>
                  ) : <span className="py-px text-xs text-muted-foreground">动漫电影不单独分，按电影归入</span>}
                </RuleNode>
              )}
              children={[
                <FolderInputNode key="dir" label="动漫电影文件夹" value={text(dirs.anime_movie)} placeholder="留空归入电影" onChange={set('anime_movie')} />,
              ]}
            />,
            <Branch
              key="movie"
              node={<RuleNode order={3} hint="再按 TMDB 类型"><span className={CHIP}><span className={LABEL}>TMDB 类型</span>电影</span></RuleNode>}
              children={[<FolderInputNode key="dir" label="电影放进的文件夹" value={text(dirs.movie)} placeholder="文件夹名" onChange={set('movie')} />]}
            />,
            <Branch
              key="tv"
              node={<RuleNode order={4} hint="再按 TMDB 类型"><span className={CHIP}><span className={LABEL}>TMDB 类型</span>剧集</span></RuleNode>}
              children={[<FolderInputNode key="dir" label="剧集放进的文件夹" value={text(dirs.tv)} placeholder="文件夹名" onChange={set('tv')} />]}
            />,
          ]}
        />
      </GraphCanvas>
    </div>
  );
}
