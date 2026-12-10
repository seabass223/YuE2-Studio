import { useEffect, useRef, useState } from "react"
import { MoreVerticalIcon, PauseIcon, PlayIcon, StarIcon } from "lucide-react"

import { MiniWave } from "@/components/mini-wave"
import { DROPDOWN } from "@/components/menu-kit"
import { TrackMenuItems, type TrackActions } from "@/components/track-menu"
import { DropdownMenu, DropdownMenuContent, DropdownMenuTrigger } from "@/components/ui/dropdown-menu"
import { formatTime, type Track } from "@/lib/api"
import { cn } from "@/lib/utils"

const RECENT = 4

/** A song's envelope (from the library listing), painted once its row or card is on screen. */
export function TrackWave({ track, active, progress, className }: { track: Track; active: boolean; progress?: number; className?: string }) {
  const box = useRef<HTMLDivElement>(null)
  const [seen, setSeen] = useState(false)
  useEffect(() => {
    if (seen || !box.current) return
    const observer = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting) {
        setSeen(true)
        observer.disconnect()
      }
    })
    observer.observe(box.current)
    return () => observer.disconnect()
  }, [seen])
  return (
    <div ref={box} className={className}>
      {seen && <MiniWave peaks={track.peaks ?? []} active={active} progress={progress} className="size-full" />}
    </div>
  )
}

export function PlayGlyph({ on, className }: { on: boolean; className: string }) {
  return on ? <PauseIcon className={cn(className, "fill-current")} /> : <PlayIcon className={cn(className, "ml-0.5 fill-current")} />
}

export function DraftBadge({ className }: { className?: string }) {
  return (
    <span className={cn("shrink-0 rounded-sm bg-warning/15 px-1.5 text-[10px] font-semibold tracking-wider text-warning", className)} title="A draft: render it at full quality when you keep it">
      DRAFT
    </span>
  )
}

export function RecentSongs({ tracks, actions, generating, onShowLibrary }: { tracks: Track[]; actions: TrackActions; generating: boolean; onShowLibrary: () => void }) {
  return (
    <div className="panel flex shrink-0 flex-col gap-2 px-4 pt-2.5 pb-3">
      <div className="flex items-baseline gap-3">
        <span className="label-caps">Recent songs</span>
        {tracks.length > RECENT && (
          <button className="text-xs text-muted-foreground hover:text-foreground" onClick={onShowLibrary}>
            All {tracks.length} in the Library →
          </button>
        )}
      </div>
      {tracks.length === 0 ? (
        <div className="flex h-[60px] items-center justify-center rounded-md border border-dashed border-border text-sm text-muted-foreground">
          {generating ? "Generating…" : "New songs appear here, and stay in the Library."}
        </div>
      ) : (
        <div className="grid grid-cols-[repeat(auto-fill,minmax(250px,1fr))] gap-3">
          {tracks.slice(0, RECENT).map((t) => {
            const current = t.id === actions.currentId
            return (
              <div key={t.id} className={cn("take-card relative flex items-center gap-3 px-3 py-2.5", current && "take-card-on")}>
                <button className="flex min-w-0 flex-1 items-center gap-3 text-left" onClick={() => actions.play(t)} title={t.params.style}>
                  <span className="take-play flex size-12 shrink-0 items-center justify-center rounded-full">
                    <PlayGlyph on={current && actions.playing} className="size-5" />
                  </span>
                  <span className="flex min-w-0 flex-1 flex-col gap-1">
                    <span className="flex min-w-0 items-center gap-1.5 pr-5 text-sm font-medium">
                      {t.starred && <StarIcon className="size-3.5 shrink-0 fill-amber text-amber" />}
                      <span className="truncate">{t.name}</span>
                      {t.params.draft && <DraftBadge />}
                    </span>
                    <span className="flex items-center gap-2">
                      <span className="font-mono text-xs text-muted-foreground">{formatTime(t.duration)}</span>
                      <TrackWave track={t} active={current} className="h-7 min-w-0 flex-1" />
                    </span>
                  </span>
                </button>
                <div className="absolute top-1.5 right-1.5">
                  <DropdownMenu>
                    <DropdownMenuTrigger aria-label="Song actions" className="shrink-0 rounded p-1 text-muted-foreground hover:text-foreground">
                      <MoreVerticalIcon className="size-4" />
                    </DropdownMenuTrigger>
                    <DropdownMenuContent align="end" className="w-64">
                      <TrackMenuItems kit={DROPDOWN} tracks={[t]} actions={actions} />
                    </DropdownMenuContent>
                  </DropdownMenu>
                </div>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
