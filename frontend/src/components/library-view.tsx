import { useEffect, useMemo, useRef, useState } from "react"
import {
  ChevronDownIcon,
  CopyPlusIcon,
  ExternalLinkIcon,
  FileAudioIcon,
  FolderIcon,
  FolderOpenIcon,
  FolderPlusIcon,
  InboxIcon,
  LibraryIcon,
  MoreHorizontalIcon,
  MoreVerticalIcon,
  PencilIcon,
  SearchIcon,
  ShareIcon,
  SlidersHorizontalIcon,
  SparklesIcon,
  StarIcon,
  Trash2Icon,
  XIcon,
} from "lucide-react"

import { DraftBadge, PlayGlyph, TrackWave } from "@/components/library"
import { CONTEXT, DROPDOWN, type MenuKit } from "@/components/menu-kit"
import { TrackMenuItems, type TrackActions } from "@/components/track-menu"
import { Button } from "@/components/ui/button"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import { ContextMenu, ContextMenuContent, ContextMenuTrigger } from "@/components/ui/context-menu"
import { DropdownMenu, DropdownMenuContent, DropdownMenuTrigger } from "@/components/ui/dropdown-menu"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { api, formatLength, formatTime, safeFileName, type Track, type VocalCheck } from "@/lib/api"
import { cn } from "@/lib/utils"

const MIME = "application/x-yue2-songs"
const FOLDER_MIME = "application/x-yue2-folder"
const VIEW_KEY = "yue2-library-view"
const UNFILED = "__unfiled__"
/** What a song dragged out of the window becomes: a 24-bit WAV, which every DAW and Unity open. */
const DRAG_OUT = { format: "wav", bits: 24, bitrate: 320, rate: null, normalize: null } as const

type Scope = "all" | "starred" | "drafts" | "unfiled" | `folder:${string}`
type Sort = "newest" | "oldest" | "name" | "length"
type Kind = "all" | "instrumental" | "vocal"
interface ViewState {
  scope: Scope
  sort: Sort
  kind: Kind
}

function loadView(): ViewState {
  const fallback: ViewState = { scope: "all", sort: "newest", kind: "all" }
  try {
    return { ...fallback, ...JSON.parse(localStorage.getItem(VIEW_KEY) ?? "{}") }
  } catch {
    return fallback
  }
}

const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" })
const dateFormat = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })
const fullDate = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" })

const ancestors = (folder: string) => (folder ? folder.split("/").map((_, i, parts) => parts.slice(0, i + 1).join("/")) : [])
const inFolder = (folder: string, parent: string) => folder === parent || folder.startsWith(parent + "/")
const leaf = (path: string) => path.split("/").pop() ?? path

function haystack(t: Track) {
  const p = t.params
  return [
    t.name,
    p.style,
    p.lyrics,
    t.folder,
    t.tags.join(" "),
    p.key ?? p.timeline?.key ?? "",
    `seed ${p.seed}`,
    p.instrumental ? "instrumental" : "vocal",
    p.draft ? "draft" : "",
    t.starred ? "starred" : "",
    p.timeline ? `${p.timeline.bpm} bpm` : "",
  ]
    .join(" ")
    .toLowerCase()
}

function inScope(t: Track, scope: Scope) {
  if (scope === "starred") return t.starred
  if (scope === "drafts") return Boolean(t.params.draft)
  if (scope === "unfiled") return !t.folder
  if (scope.startsWith("folder:")) return inFolder(t.folder, scope.slice(7))
  return true
}

function scopeTitle(scope: Scope) {
  if (scope === "starred") return "Starred"
  if (scope === "drafts") return "Drafts"
  if (scope === "unfiled") return "Unfiled"
  if (scope.startsWith("folder:")) return scope.slice(7).split("/").join(" / ")
  return "All songs"
}

interface FolderNode {
  path: string
  children: FolderNode[]
}

function buildTree(folders: string[]): FolderNode[] {
  const root: FolderNode = { path: "", children: [] }
  const nodes = new Map<string, FolderNode>([["", root]])
  for (const path of [...folders].sort(collator.compare)) {
    const node = { path, children: [] }
    nodes.set(path, node)
    ;(nodes.get(path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : "") ?? root).children.push(node)
  }
  return root.children
}

export interface FolderActions {
  create(parent: string): void
  /** onRenamed gets the new path, so a view showing the folder can follow it. */
  rename(path: string, onRenamed?: (path: string) => void): void
  /** Moves a folder, with its songs and subfolders, into `parent` ("" is the library itself). */
  move(path: string, parent: string, onRenamed?: (path: string) => void): void
  reveal(path: string): void
  remove(path: string, songs: number): void
}

/** Where songs (and folders) can be dropped: a folder ("" is the library itself), or Starred. */
type DropTarget = { folder: string } | { starred: true }

export function LibraryView({
  tracks,
  folders,
  loaded,
  actions,
  folderActions,
  selected,
  onSelect,
}: {
  tracks: Track[]
  folders: string[]
  loaded: boolean
  actions: TrackActions
  folderActions: FolderActions
  selected: string[]
  onSelect: (ids: string[]) => void
}) {
  const [view, setView] = useState(loadView)
  const [query, setQuery] = useState("")
  const [focus, setFocus] = useState<string | null>(selected[0] ?? null)
  const [anchor, setAnchor] = useState<string | null>(selected[0] ?? null)
  const [menuIds, setMenuIds] = useState<string[]>([])
  const list = useRef<HTMLDivElement>(null)
  const search = useRef<HTMLInputElement>(null)

  useEffect(() => localStorage.setItem(VIEW_KEY, JSON.stringify(view)), [view])
  // A folder deleted or renamed elsewhere: show everything rather than an empty view.
  const scope: Scope = loaded && view.scope.startsWith("folder:") && !folders.includes(view.scope.slice(7)) ? "all" : view.scope

  const visible = useMemo(() => {
    const words = query.toLowerCase().split(/\s+/).filter(Boolean)
    const shown = tracks.filter(
      (t) =>
        inScope(t, scope) &&
        (view.kind === "all" || (view.kind === "instrumental") === Boolean(t.params.instrumental)) &&
        (!words.length || words.every((w) => haystack(t).includes(w))),
    )
    const order: Record<Sort, (a: Track, b: Track) => number> = {
      newest: (a, b) => b.created.localeCompare(a.created),
      oldest: (a, b) => a.created.localeCompare(b.created),
      name: (a, b) => collator.compare(a.name, b.name),
      length: (a, b) => b.duration - a.duration,
    }
    return shown.sort(order[view.sort])
  }, [tracks, view, scope, query])

  const chosen = useMemo(() => new Set(selected), [selected])
  const selection = useMemo(() => tracks.filter((t) => chosen.has(t.id)), [tracks, chosen])
  const focused = tracks.find((t) => t.id === focus && chosen.has(t.id)) ?? selection[0] ?? null
  const menuTracks = useMemo(() => tracks.filter((t) => menuIds.includes(t.id)), [tracks, menuIds])

  const counts = useMemo(() => {
    const c = new Map<string, number>()
    for (const t of tracks) for (const f of ancestors(t.folder)) c.set(f, (c.get(f) ?? 0) + 1)
    return c
  }, [tracks])

  const pick = (t: Track, e: { shiftKey: boolean; ctrlKey: boolean; metaKey: boolean }) => {
    if (e.shiftKey && anchor) {
      const a = visible.findIndex((x) => x.id === anchor)
      const b = visible.findIndex((x) => x.id === t.id)
      if (a >= 0 && b >= 0) {
        const range = visible.slice(Math.min(a, b), Math.max(a, b) + 1).map((x) => x.id)
        onSelect(e.ctrlKey || e.metaKey ? [...new Set([...selected, ...range])] : range)
        setFocus(t.id)
        return
      }
    }
    if (e.ctrlKey || e.metaKey) onSelect(chosen.has(t.id) ? selected.filter((id) => id !== t.id) : [...selected, t.id])
    else onSelect([t.id])
    setAnchor(t.id)
    setFocus(t.id)
  }

  // Keys work anywhere in the view except in fields, menus and dialogs. Capture phase, so Space plays
  // the selected song here instead of the player's own Space handler toggling the loaded one.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement
      if (target.closest("input, textarea, select, [contenteditable], [role=dialog], [role=menu], [role=listbox]")) return
      const mod = e.ctrlKey || e.metaKey
      if ((e.key === "ArrowDown" || e.key === "ArrowUp") && visible.length) {
        e.preventDefault()
        const at = visible.findIndex((t) => t.id === focused?.id)
        const next = visible[Math.min(visible.length - 1, Math.max(0, at < 0 ? 0 : at + (e.key === "ArrowDown" ? 1 : -1)))]
        pick(next, { shiftKey: e.shiftKey, ctrlKey: false, metaKey: false })
        list.current?.querySelector(`[data-id="${CSS.escape(next.id)}"]`)?.scrollIntoView({ block: "nearest" })
      } else if (e.code === "Space" && focused) {
        e.preventDefault()
        e.stopImmediatePropagation()
        actions.play(focused)
      } else if (e.key === "Delete" && selection.length) {
        e.preventDefault()
        actions.remove(selection.map((t) => t.id))
      } else if (e.key === "F2" && focused) {
        e.preventDefault()
        actions.rename(focused)
      } else if (mod && e.key.toLowerCase() === "a") {
        e.preventDefault()
        onSelect(visible.map((t) => t.id))
      } else if ((mod && e.key.toLowerCase() === "f") || e.key === "/") {
        e.preventDefault()
        search.current?.focus()
      } else if (e.key === "Escape" && selected.length) {
        onSelect([])
      }
    }
    window.addEventListener("keydown", onKey, true)
    return () => window.removeEventListener("keydown", onKey, true)
  })

  const drop = (e: React.DragEvent, target: DropTarget) => {
    const ids = e.dataTransfer.getData(MIME)
    const folder = e.dataTransfer.getData(FOLDER_MIME)
    if (ids) {
      e.preventDefault()
      actions.update(JSON.parse(ids), target)
    } else if (folder && "folder" in target) {
      e.preventDefault()
      folderActions.move(folder, target.folder, follow(folder))
    }
  }
  // When the folder being shown (or one it's in) is renamed or moved, keep showing it.
  const follow = (old: string) => (next: string) =>
    setView((v) => (v.scope.startsWith("folder:") && inFolder(v.scope.slice(7), old) ? { ...v, scope: `folder:${next}${v.scope.slice(7 + old.length)}` } : v))

  const total = visible.reduce((sum, t) => sum + t.duration, 0)
  return (
    <div className="flex min-h-0 flex-1 gap-2.5">
      <FolderPanel
        tree={buildTree(folders)}
        counts={counts}
        totals={{
          all: tracks.length,
          starred: tracks.filter((t) => t.starred).length,
          drafts: tracks.filter((t) => t.params.draft).length,
          unfiled: tracks.filter((t) => !t.folder).length,
        }}
        scope={scope}
        onScope={(scope) => setView((v) => ({ ...v, scope }))}
        onDrop={drop}
        folderActions={{ ...folderActions, rename: (path) => folderActions.rename(path, follow(path)) }}
      />

      <div className="panel flex min-w-0 flex-1 flex-col">
        <div className="flex flex-wrap items-center gap-2.5 border-b border-border/70 p-3">
          <div className="relative min-w-[200px] flex-1">
            <SearchIcon className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              ref={search}
              className="h-10 bg-panel pr-8 pl-9"
              placeholder="Search names, styles, lyrics, tags, keys…"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Escape") {
                  setQuery("")
                  ;(e.target as HTMLInputElement).blur()
                }
                if (e.key === "ArrowDown") (e.target as HTMLInputElement).blur()
              }}
            />
            {query && (
              <button className="absolute top-1/2 right-2.5 -translate-y-1/2 text-muted-foreground hover:text-foreground" onClick={() => setQuery("")} aria-label="Clear search">
                <XIcon className="size-4" />
              </button>
            )}
          </div>
          <div role="radiogroup" aria-label="Type" className="key key-well flex h-10 items-center gap-1 p-0.5">
            {(["all", "instrumental", "vocal"] as const).map((kind) => (
              <button
                key={kind}
                role="radio"
                aria-checked={view.kind === kind}
                onClick={() => setView((v) => ({ ...v, kind }))}
                className={cn("h-8 rounded-md px-3 text-xs font-medium capitalize", view.kind === kind ? "key key-on" : "hover:bg-white/5")}
              >
                {kind}
              </button>
            ))}
          </div>
          <Select value={view.sort} onValueChange={(sort) => setView((v) => ({ ...v, sort: sort as Sort }))}>
            <SelectTrigger className="h-10 w-[130px] bg-panel" aria-label="Sort">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="newest">Newest</SelectItem>
              <SelectItem value="oldest">Oldest</SelectItem>
              <SelectItem value="name">Name</SelectItem>
              <SelectItem value="length">Length</SelectItem>
            </SelectContent>
          </Select>
        </div>
        <div className="flex items-center gap-2 px-4 py-2 text-xs text-muted-foreground">
          <span className="truncate text-foreground/85">{scopeTitle(scope)}</span>
          <span>·</span>
          <span className="shrink-0">
            {visible.length} {visible.length === 1 ? "song" : "songs"} · {formatTime(total)}
          </span>
          {selected.length > 1 && <span className="shrink-0 text-primary">· {selected.length} selected</span>}
          <span className="ml-auto truncate max-xl:hidden">Space plays · drag onto a folder to move · drag out for a WAV · right-click for more</span>
        </div>

        <ContextMenu onOpenChange={(open) => !open && setMenuIds([])}>
          <ContextMenuTrigger asChild>
            <div
              ref={list}
              className="flex min-h-0 flex-1 flex-col gap-0.5 overflow-y-auto px-2 pb-2"
              onContextMenu={(e) => {
                if (!(e.target as HTMLElement).closest("[data-id]")) e.preventDefault()
              }}
              onClick={(e) => {
                if (e.target === e.currentTarget) onSelect([])
              }}
            >
              {visible.map((t) => (
                <SongRow
                  key={t.id}
                  track={t}
                  selected={chosen.has(t.id)}
                  current={t.id === actions.currentId}
                  playing={t.id === actions.currentId && actions.playing}
                  showFolder={!scope.startsWith("folder:")}
                  actions={actions}
                  onPick={(e) => pick(t, e)}
                  onMenu={() => {
                    const ids = chosen.has(t.id) ? selected : [t.id]
                    if (!chosen.has(t.id)) {
                      onSelect([t.id])
                      setAnchor(t.id)
                    }
                    setFocus(t.id)
                    setMenuIds(ids)
                  }}
                  dragIds={() => (chosen.has(t.id) ? selected : [t.id])}
                />
              ))}
              {visible.length === 0 && (
                <div className="flex flex-1 flex-col items-center justify-center gap-3 py-16 text-sm text-muted-foreground">
                  <LibraryIcon className="size-8 opacity-50" />
                  {!loaded ? (
                    "Loading…"
                  ) : query ? (
                    <>
                      Nothing matches “{query}”.
                      <Button variant="outline" size="sm" onClick={() => setQuery("")}>
                        Clear search
                      </Button>
                    </>
                  ) : tracks.length ? (
                    "No songs here yet. Drag songs onto a folder to file them."
                  ) : (
                    "No songs yet. Generate one and it appears here."
                  )}
                </div>
              )}
            </div>
          </ContextMenuTrigger>
          <ContextMenuContent className="w-64">
            <TrackMenuItems kit={CONTEXT} tracks={menuTracks} actions={actions} />
          </ContextMenuContent>
        </ContextMenu>
      </div>

      {selection.length > 1 ? (
        <SelectionPanel tracks={selection} actions={actions} />
      ) : focused ? (
        <DetailPanel key={focused.id} track={focused} actions={actions} folders={folders} />
      ) : null}
    </div>
  )
}

function SongRow({
  track: t,
  selected,
  current,
  playing,
  showFolder,
  actions,
  onPick,
  onMenu,
  dragIds,
}: {
  track: Track
  selected: boolean
  current: boolean
  playing: boolean
  showFolder: boolean
  actions: TrackActions
  onPick: (e: React.MouseEvent) => void
  onMenu: () => void
  dragIds: () => string[]
}) {
  const p = t.params
  return (
    <div
      data-id={t.id}
      draggable
      onDragStart={(e) => {
        const ids = dragIds()
        e.dataTransfer.setData(MIME, JSON.stringify(ids))
        e.dataTransfer.effectAllowed = "copyMove"
        // Dropped outside the window (Explorer, a DAW, Unity), one song becomes a WAV file.
        if (ids.length === 1) {
          const url = new URL(api.exportUrl(t, DRAG_OUT), location.origin).href
          e.dataTransfer.setData("DownloadURL", `audio/wav:${safeFileName(t.name)}.wav:${url}`)
        }
      }}
      onClick={onPick}
      onDoubleClick={() => actions.play(t)}
      onContextMenu={onMenu}
      className={cn(
        "group grid cursor-default grid-cols-[36px_minmax(0,1fr)_auto_52px_28px] items-center gap-3 rounded-md border px-2 py-1.5 xl:grid-cols-[36px_150px_minmax(0,1fr)_auto_52px_28px]",
        selected ? "border-primary/50 bg-primary/[0.07]" : "border-transparent hover:bg-white/[0.03]",
      )}
    >
      <button
        className="take-play flex size-9 items-center justify-center rounded-full"
        aria-label={playing ? "Pause" : "Play"}
        onClick={(e) => {
          e.stopPropagation()
          actions.play(t)
        }}
        onDoubleClick={(e) => e.stopPropagation()}
      >
        <PlayGlyph on={playing} className="size-4" />
      </button>
      <TrackWave track={t} active={current || selected} className="h-9 max-xl:hidden" />
      <div className="flex min-w-0 flex-col">
        <span className="flex min-w-0 items-center gap-1.5">
          {t.starred && <StarIcon className="size-3.5 shrink-0 fill-amber text-amber" />}
          <span className={cn("truncate text-[15px] font-medium", current && "text-accent-foreground")}>{t.name}</span>
          {p.draft && <DraftBadge />}
          {showFolder && t.folder && (
            <span className="flex min-w-0 shrink items-center gap-1 truncate text-xs text-muted-foreground">
              <FolderIcon className="size-3 shrink-0" />
              <span className="truncate">{t.folder}</span>
            </span>
          )}
        </span>
        <span className="truncate text-xs text-muted-foreground" title={p.style}>
          {p.style} · {dateFormat.format(new Date(t.created))}
        </span>
      </div>
      <div className="flex max-w-[220px] items-center justify-end gap-1 overflow-hidden">
        {t.tags.slice(0, 3).map((tag) => (
          <span key={tag} className="truncate rounded-full bg-secondary px-2 py-0.5 text-[11px] text-secondary-foreground max-2xl:hidden">
            {tag}
          </span>
        ))}
        <span className="shrink-0 rounded-full bg-accent px-2 py-0.5 text-[11px] font-medium text-accent-foreground max-lg:hidden">
          {p.instrumental ? "instrumental" : "vocal"}
        </span>
      </div>
      <span className="text-right font-mono text-xs text-muted-foreground tabular-nums">{formatTime(t.duration)}</span>
      <DropdownMenu>
        <DropdownMenuTrigger
          aria-label="Song actions"
          className="rounded p-1 text-muted-foreground opacity-60 group-hover:opacity-100 hover:text-foreground"
          onClick={(e) => e.stopPropagation()}
        >
          <MoreVerticalIcon className="size-4" />
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-64" onClick={(e) => e.stopPropagation()}>
          <TrackMenuItems kit={DROPDOWN} tracks={[t]} actions={actions} />
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  )
}

// Folders -------------------------------------------------------------------------------------

/** The folder being dragged, if it's one of the panel's: a drop target can only see its type. */
let draggedFolder: string | null = null

function FolderPanel({
  tree,
  counts,
  totals,
  scope,
  onScope,
  onDrop,
  folderActions,
}: {
  tree: FolderNode[]
  counts: Map<string, number>
  totals: { all: number; starred: number; drafts: number; unfiled: number }
  scope: Scope
  onScope: (scope: Scope) => void
  onDrop: (e: React.DragEvent, target: DropTarget) => void
  folderActions: FolderActions
}) {
  const [over, setOver] = useState<string | null>(null)
  const accepts = (e: React.DragEvent, target: DropTarget) => {
    if (e.dataTransfer.types.includes(MIME)) return true
    if (!e.dataTransfer.types.includes(FOLDER_MIME) || !("folder" in target) || draggedFolder === null) return false
    // A folder can go into the library or another folder, but not into itself or where it already is.
    const parent = draggedFolder.includes("/") ? draggedFolder.slice(0, draggedFolder.lastIndexOf("/")) : ""
    return !inFolder(target.folder, draggedFolder) && target.folder !== parent
  }
  const dropProps = (key: string, target: DropTarget) => ({
    onDragOver: (e: React.DragEvent) => {
      if (!accepts(e, target)) return
      e.preventDefault()
      e.dataTransfer.dropEffect = "move"
      setOver(key)
    },
    onDragLeave: (e: React.DragEvent) => {
      if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setOver(null)
    },
    onDrop: (e: React.DragEvent) => {
      setOver(null)
      onDrop(e, target)
    },
  })

  const row = (key: Scope, label: React.ReactNode, icon: React.ReactNode, count: number, target: DropTarget | null, options: { depth?: number; menu?: React.ReactNode; drag?: string; title?: string } = {}) => (
    <div
      key={key}
      className={cn(
        "group flex h-8 items-center gap-2 rounded-md pr-1 text-sm",
        scope === key ? "nav-on font-medium" : "text-foreground/85 hover:bg-white/5",
        over === key && "ring-1 ring-primary",
      )}
      style={{ paddingLeft: 8 + (options.depth ?? 0) * 14 }}
      title={options.title}
      draggable={options.drag !== undefined}
      onDragStart={
        options.drag === undefined
          ? undefined
          : (e) => {
              draggedFolder = options.drag!
              e.dataTransfer.setData(FOLDER_MIME, options.drag!)
              e.dataTransfer.effectAllowed = "move"
            }
      }
      onDragEnd={() => {
        draggedFolder = null
        setOver(null)
      }}
      {...(target ? dropProps(key, target) : {})}
    >
      <button className="flex min-w-0 flex-1 items-center gap-2 text-left" onClick={() => onScope(key)}>
        {icon}
        <span className="flex-1 truncate">{label}</span>
        <span className="text-xs text-muted-foreground tabular-nums">{count}</span>
      </button>
      {options.menu}
    </div>
  )

  const folderRow = (node: FolderNode, depth: number): React.ReactNode => {
    const key: Scope = `folder:${node.path}`
    const count = counts.get(node.path) ?? 0
    const items = (K: MenuKit) => (
      <>
        <K.Item onSelect={() => folderActions.create(node.path)}>
          <FolderPlusIcon /> New folder inside…
        </K.Item>
        <K.Item onSelect={() => folderActions.rename(node.path)}>
          <PencilIcon /> Rename…
        </K.Item>
        <K.Item onSelect={() => folderActions.reveal(node.path)}>
          <ExternalLinkIcon /> Show in Explorer
        </K.Item>
        <K.Separator />
        <K.Item variant="destructive" onSelect={() => folderActions.remove(node.path, count)}>
          <Trash2Icon /> Delete folder…
        </K.Item>
      </>
    )
    return (
      <div key={node.path}>
        <ContextMenu>
          <ContextMenuTrigger asChild>
            <div>
              {row(
                key,
                leaf(node.path),
                scope === key ? <FolderOpenIcon className="size-4 shrink-0" /> : <FolderIcon className="size-4 shrink-0 opacity-70" />,
                count,
                { folder: node.path },
                {
                  depth,
                  drag: node.path,
                  title: "Drop songs here to move them in. Drag the folder onto another to move it there.",
                  menu: (
                    <DropdownMenu>
                      <DropdownMenuTrigger aria-label="Folder actions" className="rounded p-0.5 text-muted-foreground opacity-0 group-hover:opacity-100 hover:text-foreground data-[state=open]:opacity-100">
                        <MoreHorizontalIcon className="size-4" />
                      </DropdownMenuTrigger>
                      <DropdownMenuContent align="start" className="w-52">
                        {items(DROPDOWN)}
                      </DropdownMenuContent>
                    </DropdownMenu>
                  ),
                },
              )}
            </div>
          </ContextMenuTrigger>
          <ContextMenuContent className="w-52">{items(CONTEXT)}</ContextMenuContent>
        </ContextMenu>
        {node.children.map((child) => folderRow(child, depth + 1))}
      </div>
    )
  }

  return (
    <div className="panel flex w-[220px] shrink-0 flex-col p-2.5 max-md:hidden">
      <div className="mb-1 flex items-center justify-between px-2">
        <span className="label-caps">Folders</span>
        <button className="text-muted-foreground hover:text-foreground" title="New folder" aria-label="New folder" onClick={() => folderActions.create("")}>
          <FolderPlusIcon className="size-4" />
        </button>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto">
        {row("all", "Library", <LibraryIcon className="size-4 shrink-0 opacity-70" />, totals.all, { folder: "" }, {
          title: "Every song. Drop songs or a folder here to take them out of their folder.",
        })}
        {tree.map((node) => folderRow(node, 1))}
        {!tree.length && <p className="py-1 pr-2 pl-[30px] text-xs leading-relaxed text-muted-foreground">Make a folder with +, then drag songs onto it.</p>}
        <div className="my-2 h-px bg-border" />
        {row("starred", "Starred", <StarIcon className="size-4 shrink-0 text-amber" />, totals.starred, { starred: true }, { title: "Drop songs here to star them." })}
        {totals.drafts > 0 && row("drafts", "Drafts", <FileAudioIcon className="size-4 shrink-0 text-warning" />, totals.drafts, null)}
        {row("unfiled", "Unfiled", <InboxIcon className="size-4 shrink-0 opacity-70" />, totals.unfiled, { folder: "" })}
      </div>
      <button
        className="mt-2 flex h-8 items-center gap-2 rounded-md border-t border-border px-2 pt-2 text-sm text-muted-foreground hover:text-foreground"
        onClick={() => folderActions.reveal("")}
        title="The library on disk (outputs): your folders, and one folder per song with its audio and YuE2's files"
      >
        <ExternalLinkIcon className="size-4" /> Open in Explorer
      </button>
    </div>
  )
}

// Details -------------------------------------------------------------------------------------

function vocalSummary(v: VocalCheck | null | undefined) {
  if (!v) return null
  if (v.skipped) return `not checked: ${v.skipped}`
  const attempts = v.attempts ?? []
  const retries = Math.max(0, attempts.length - 1)
  const again = retries ? ` after ${retries} ${retries === 1 ? "retry" : "retries"}` : ""
  if (v.clean) return `no singing${again}`
  const kept = attempts[v.kept ?? 0]
  const worst = kept?.sections.reduce((a, b) => (b.singing > a.singing ? b : a), { label: "", singing: 0 })
  return worst ? `some singing in the ${worst.label} (${worst.singing.toFixed(2)})${again}` : null
}

const PLANNING = { full: "Full score (melody + chords)", melody: "Melody only", off: "Off (direct)" }

function DetailPanel({ track: t, actions, folders }: { track: Track; actions: TrackActions; folders: string[] }) {
  const p = t.params
  const current = actions.currentId === t.id
  const queued = actions.finalizing.has(t.id)
  const vocal = vocalSummary(t.vocal_check)
  const row = (label: string, value: React.ReactNode) =>
    value === null || value === undefined || value === "" ? null : (
      <div className="flex justify-between gap-3 text-xs">
        <span className="shrink-0 text-muted-foreground">{label}</span>
        <span className="min-w-0 text-right font-mono break-words">{value}</span>
      </div>
    )
  const commitTags = (text: string) => {
    const list = text.split(",").map((s) => s.trim()).filter(Boolean)
    if (list.join(",") !== t.tags.join(",")) actions.update([t.id], { tags: list })
  }
  return (
    <div className="panel flex w-[320px] shrink-0 flex-col gap-3 overflow-y-auto p-4 max-xl:hidden">
      <div className="flex items-start gap-2">
        <button className="group min-w-0 flex-1 text-left" onClick={() => actions.rename(t)} title="Rename (F2)">
          <h3 className="text-lg leading-snug font-semibold break-words select-text">
            {t.name}
            <PencilIcon className="ml-2 inline size-3.5 text-muted-foreground opacity-0 group-hover:opacity-100" />
          </h3>
        </button>
        <button onClick={() => actions.update([t.id], { starred: !t.starred })} title={t.starred ? "Unstar" : "Star"} aria-label={t.starred ? "Unstar" : "Star"}>
          <StarIcon className={cn("size-5", t.starred ? "fill-amber text-amber" : "text-muted-foreground hover:text-foreground")} />
        </button>
      </div>

      <Select value={t.folder || UNFILED} onValueChange={(v) => (v === "__new__" ? actions.newFolderFor([t.id]) : actions.update([t.id], { folder: v === UNFILED ? "" : v }))}>
        <SelectTrigger className="h-9 w-full bg-panel" aria-label="Folder">
          <span className="flex min-w-0 items-center gap-2">
            <FolderIcon className="size-4 shrink-0" />
            <SelectValue />
          </span>
        </SelectTrigger>
        <SelectContent position="popper">
          <SelectItem value={UNFILED}>Unfiled</SelectItem>
          {folders.map((f) => (
            <SelectItem key={f} value={f}>
              <span style={{ paddingLeft: (f.split("/").length - 1) * 12 }}>{leaf(f)}</span>
            </SelectItem>
          ))}
          <SelectItem value="__new__">New folder…</SelectItem>
        </SelectContent>
      </Select>

      <TrackWave track={t} active progress={undefined} className="h-14" />

      <div className="grid grid-cols-2 gap-2">
        <Button className="col-span-2 h-10" onClick={() => actions.play(t)}>
          <PlayGlyph on={current && actions.playing} className="size-4" /> {current && actions.playing ? "Pause" : "Play"}
        </Button>
        {p.draft && (
          <Button
            variant="secondary"
            className="col-span-2 text-warning"
            disabled={queued}
            onClick={() => actions.finalize(t)}
            title={`Synthesize this draft's song tokens again with ${p.final_steps ?? 32} flow steps (about half the time of a new song). The melody stays the same.`}
          >
            <SparklesIcon /> {queued ? "Full quality is queued" : "Render full quality"}
          </Button>
        )}
        <Button variant="secondary" onClick={() => actions.useSettings(t)} title="Load the style, lyrics and settings into Generate, with a random seed">
          <SlidersHorizontalIcon /> Use settings
        </Button>
        <Button variant="secondary" onClick={() => actions.anotherTake(t)} title="Queue a song with these settings and a new seed">
          <CopyPlusIcon /> Another take
        </Button>
        <Button variant="secondary" onClick={() => actions.exportTracks([t])}>
          <ShareIcon /> Export…
        </Button>
        <Button variant="secondary" onClick={() => actions.reveal(t)}>
          <ExternalLinkIcon /> Explorer
        </Button>
        <div
          draggable
          onDragStart={(e) => {
            const url = new URL(api.exportUrl(t, DRAG_OUT), location.origin).href
            e.dataTransfer.setData("DownloadURL", `audio/wav:${safeFileName(t.name)}.wav:${url}`)
            e.dataTransfer.effectAllowed = "copy"
          }}
          className="col-span-2 flex h-9 cursor-grab items-center justify-center gap-2 rounded-md border border-dashed border-[#38545c] text-sm text-muted-foreground hover:border-primary/60 hover:text-foreground"
          title="Drag into Explorer, your DAW or Unity: a 24-bit WAV of the song"
        >
          Drag out as WAV
        </div>
      </div>

      <p className="rounded-md border border-border bg-panel p-2.5 text-sm leading-relaxed select-text">{p.style}</p>

      {!p.instrumental && p.lyrics.trim() && (
        <Collapsible>
          <CollapsibleTrigger className="group flex items-center gap-1.5 text-xs font-semibold tracking-[0.12em] text-muted-foreground uppercase hover:text-foreground">
            <ChevronDownIcon className="size-4 transition-transform group-data-[state=open]:rotate-180" /> Lyrics
          </CollapsibleTrigger>
          <CollapsibleContent>
            <pre className="mt-2 max-h-64 overflow-y-auto rounded-md border border-border bg-panel p-2.5 font-mono text-xs leading-relaxed whitespace-pre-wrap select-text">{p.lyrics.trim()}</pre>
          </CollapsibleContent>
        </Collapsible>
      )}

      {p.timeline && (
        <div className="flex flex-col gap-1.5">
          <div className="flex h-5 overflow-hidden rounded-sm">
            {p.timeline.sections.map((s, i) => (
              <div
                key={i}
                className={cn("border-r border-black/40 last:border-r-0", s.label === "silence" ? "section-silence" : `section-${s.label} section-block`)}
                style={{ flex: s.bars }}
                title={`${s.label} · ${s.bars} bars${s.description ? ` · ${s.description}` : ""}`}
              />
            ))}
          </div>
          <span className="text-xs text-muted-foreground">
            {p.timeline.sections.map((s) => s.label).join(" · ")}
          </span>
        </div>
      )}

      <div className="flex flex-col gap-1.5">
        <span className="label-caps">Tags</span>
        <Input
          key={t.tags.join(",")}
          className="h-8 bg-panel text-xs"
          defaultValue={t.tags.join(", ")}
          placeholder="comma separated"
          onBlur={(e) => commitTags(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && (e.target as HTMLInputElement).blur()}
        />
      </div>

      <div className="flex flex-col gap-1.5 border-t border-border/60 pt-3">
        {row("Length", formatLength(t.duration))}
        {row("Type", p.instrumental ? "Instrumental" : "Vocal")}
        {row("Key", p.key ?? p.timeline?.key ?? (p.abc ? "from the score" : "Auto"))}
        {p.timeline && row("Tempo", `${p.timeline.bpm} BPM · ${p.timeline.meter}`)}
        {row("Seed", p.seed)}
        {row("Planning", PLANNING[p.cot])}
        {row("Flow steps", p.draft ? `${p.ode_steps} (draft; full: ${p.final_steps ?? 32})` : p.ode_steps)}
        {row("Guidance", p.cfg_scale ?? "Auto")}
        {row("Sampling", `T ${p.temperature} · p ${p.top_p} · k ${p.top_k} · rep ${p.repetition_penalty}`)}
        {p.instrumental && row("Vocal check", p.vocal_check ? vocal : "off")}
        {row("Loudness", t.lufs != null ? `${t.lufs} LUFS · peak ${t.peak_db} dB` : null)}
        {row("Generated in", formatTime(t.seconds_taken) + (t.finalize ? ` + ${formatTime(t.finalize.seconds)} full quality` : ""))}
        {row("Made", fullDate.format(new Date(t.created)))}
        {t.source === "mcp" && row("For", "another app (MCP)")}
      </div>
    </div>
  )
}

function SelectionPanel({ tracks, actions }: { tracks: Track[]; actions: TrackActions }) {
  const ids = tracks.map((t) => t.id)
  const allStarred = tracks.every((t) => t.starred)
  const drafts = tracks.filter((t) => t.params.draft && !actions.finalizing.has(t.id))
  return (
    <div className="panel flex w-[320px] shrink-0 flex-col gap-3 p-4 max-xl:hidden">
      <h3 className="text-lg font-semibold">{tracks.length} songs</h3>
      <p className="text-sm text-muted-foreground">{formatTime(tracks.reduce((s, t) => s + t.duration, 0))} in all</p>
      <div className="grid grid-cols-2 gap-2">
        <Button variant="secondary" onClick={() => actions.update(ids, { starred: !allStarred })}>
          <StarIcon /> {allStarred ? "Unstar" : "Star"}
        </Button>
        <Button variant="secondary" onClick={() => actions.newFolderFor(ids)}>
          <FolderPlusIcon /> New folder
        </Button>
        <Button variant="secondary" onClick={() => actions.exportTracks(tracks)}>
          <ShareIcon /> Export…
        </Button>
        <Button variant="secondary" className="text-destructive" onClick={() => actions.remove(ids)}>
          <Trash2Icon /> Delete
        </Button>
        {drafts.length > 0 && (
          <Button variant="secondary" className="col-span-2 text-warning" onClick={() => drafts.forEach((t) => actions.finalize(t))}>
            <SparklesIcon /> Render {drafts.length} {drafts.length === 1 ? "draft" : "drafts"} at full quality
          </Button>
        )}
      </div>
      <p className="text-xs leading-relaxed text-muted-foreground">Drag the selection onto a folder to move it, or onto Starred to star it. Shift-click selects a range, Ctrl-click adds or removes one.</p>
    </div>
  )
}
