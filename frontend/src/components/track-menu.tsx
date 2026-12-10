import {
  CopyPlusIcon,
  DownloadIcon,
  ExternalLinkIcon,
  FileMusicIcon,
  FolderInputIcon,
  FolderPlusIcon,
  PauseIcon,
  PencilIcon,
  PlayIcon,
  ShareIcon,
  SlidersHorizontalIcon,
  SparklesIcon,
  StarIcon,
  StarOffIcon,
  TagIcon,
  Trash2Icon,
} from "lucide-react"

import type { MenuKit } from "@/components/menu-kit"
import { api, type Track, type TrackPatch } from "@/lib/api"

/** What a song's menus can do; App provides it. */
export interface TrackActions {
  currentId: string | null
  playing: boolean
  folders: string[]
  /** Drafts already queued for their full-quality render. */
  finalizing: ReadonlySet<string>
  play(t: Track): void
  /** keepSeed: reproduce the song exactly; otherwise the seed goes back to Random. */
  useSettings(t: Track, keepSeed?: boolean): void
  anotherTake(t: Track): void
  finalize(t: Track): void
  rename(t: Track): void
  editTags(t: Track): void
  update(ids: string[], patch: TrackPatch): void
  /** Asks for a folder name, then moves the songs into it. */
  newFolderFor(ids: string[]): void
  /** To the Recycle Bin, with a few seconds to undo. */
  remove(ids: string[]): void
  reveal(t: Track): void
  exportTracks(tracks: Track[]): void
}

function MoveItems({ kit: K, ids, actions, here }: { kit: MenuKit; ids: string[]; actions: TrackActions; here?: string }) {
  return (
    <K.Sub>
      <K.SubTrigger>
        <FolderInputIcon /> Move to
      </K.SubTrigger>
      <K.SubContent className="max-h-80 overflow-y-auto">
        <K.Item disabled={here === ""} onSelect={() => actions.update(ids, { folder: "" })}>
          Unfiled
        </K.Item>
        {actions.folders.map((f) => (
          <K.Item key={f} disabled={here === f} onSelect={() => actions.update(ids, { folder: f })}>
            <span style={{ paddingLeft: (f.split("/").length - 1) * 12 }} className="truncate">
              {f.split("/").pop()}
            </span>
          </K.Item>
        ))}
        <K.Separator />
        <K.Item onSelect={() => actions.newFolderFor(ids)}>
          <FolderPlusIcon /> New folder…
        </K.Item>
      </K.SubContent>
    </K.Sub>
  )
}

export function TrackMenuItems({ kit: K, tracks, actions }: { kit: MenuKit; tracks: Track[]; actions: TrackActions }) {
  const ids = tracks.map((t) => t.id)
  if (tracks.length > 1) {
    const allStarred = tracks.every((t) => t.starred)
    return (
      <>
        <K.Item onSelect={() => actions.update(ids, { starred: !allStarred })}>
          {allStarred ? <StarOffIcon /> : <StarIcon />} {allStarred ? "Unstar" : "Star"} {tracks.length} songs
        </K.Item>
        <MoveItems kit={K} ids={ids} actions={actions} />
        <K.Item onSelect={() => actions.exportTracks(tracks)}>
          <ShareIcon /> Export {tracks.length} songs…
        </K.Item>
        <K.Separator />
        <K.Item variant="destructive" onSelect={() => actions.remove(ids)}>
          <Trash2Icon /> Delete {tracks.length} songs
        </K.Item>
      </>
    )
  }
  const t = tracks[0]
  if (!t) return null
  const playing = actions.currentId === t.id && actions.playing
  const queued = actions.finalizing.has(t.id)
  return (
    <>
      <K.Item onSelect={() => actions.play(t)}>
        {playing ? <PauseIcon /> : <PlayIcon />} {playing ? "Pause" : "Play"}
      </K.Item>
      <K.Item onSelect={() => actions.useSettings(t)} title="Load the style, lyrics and settings into Generate, with a random seed">
        <SlidersHorizontalIcon /> Use these settings
      </K.Item>
      <K.Item onSelect={() => actions.useSettings(t, true)} title="The same settings and seed reproduce this song">
        <SlidersHorizontalIcon /> Use settings + seed
        <span className="ml-auto pl-3 text-xs text-muted-foreground tabular-nums">{t.params.seed}</span>
      </K.Item>
      <K.Item onSelect={() => actions.anotherTake(t)} title="Queue a song with these settings and a new seed; the form is left alone">
        <CopyPlusIcon /> Another take
      </K.Item>
      {t.params.draft && (
        <K.Item disabled={queued} onSelect={() => actions.finalize(t)}>
          <SparklesIcon /> {queued ? "Full quality is queued" : "Render full quality"}
        </K.Item>
      )}
      <K.Separator />
      <K.Item onSelect={() => actions.rename(t)}>
        <PencilIcon /> Rename…
      </K.Item>
      <K.Item onSelect={() => actions.editTags(t)}>
        <TagIcon /> Tags…
      </K.Item>
      <K.Item onSelect={() => actions.update([t.id], { starred: !t.starred })}>
        {t.starred ? <StarOffIcon /> : <StarIcon />} {t.starred ? "Unstar" : "Star"}
      </K.Item>
      <MoveItems kit={K} ids={[t.id]} actions={actions} here={t.folder} />
      <K.Separator />
      <K.Sub>
        <K.SubTrigger>
          <DownloadIcon /> Download
        </K.SubTrigger>
        <K.SubContent>
          <K.Item asChild>
            <a href={api.mp3Url(t)} download>
              MP3 <span className="ml-auto pl-4 text-xs text-muted-foreground">320 kbps</span>
            </a>
          </K.Item>
          <K.Item asChild>
            <a href={api.downloadUrl(t)} download>
              FLAC <span className="ml-auto pl-4 text-xs text-muted-foreground">lossless</span>
            </a>
          </K.Item>
          {t.has_score && (
            <K.Item asChild>
              <a href={api.scoreUrl(t)} download>
                <FileMusicIcon /> Score (ABC)
              </a>
            </K.Item>
          )}
        </K.SubContent>
      </K.Sub>
      <K.Item onSelect={() => actions.exportTracks([t])}>
        <ShareIcon /> Export…
      </K.Item>
      <K.Item onSelect={() => actions.reveal(t)}>
        <ExternalLinkIcon /> Show in Explorer
      </K.Item>
      <K.Separator />
      <K.Item variant="destructive" onSelect={() => actions.remove([t.id])}>
        <Trash2Icon /> Delete
      </K.Item>
    </>
  )
}
