import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { Loader2Icon } from "lucide-react"
import { toast } from "sonner"

import { ExportDialog } from "@/components/export-dialog"
import { GenerateButton } from "@/components/generate-button"
import { DEFAULT_PARAMS, GenerateForm } from "@/components/generate-form"
import { RecentSongs } from "@/components/library"
import { DeleteFolderDialog, PromptDialog, type FolderDeletion, type PromptRequest } from "@/components/library-dialogs"
import { LibraryView, type FolderActions } from "@/components/library-view"
import { Player } from "@/components/player"
import { QueuePanel } from "@/components/queue-panel"
import { Sidebar, StatusBar, TitleBar, type View } from "@/components/shell"
import type { TrackActions } from "@/components/track-menu"
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { useBackend } from "@/hooks/use-backend"
import { useLibrary } from "@/hooks/use-library"
import { api, effectiveKey, formatTime, newSectionId, type GenerateParams, type JobBrief, type Track, type TrackPatch } from "@/lib/api"
import { announce, askPermission, inFront, loadNotifySettings } from "@/lib/notify"
import { cn } from "@/lib/utils"

const FORM_KEY = "yue2-form"
const TAKES_KEY = "yue2-takes"
const TITLE = "YuE2 Studio"
const UNDO_MS = 6000

function loadForm(): GenerateParams {
  try {
    const saved = JSON.parse(localStorage.getItem(FORM_KEY) ?? "{}")
    if (saved.timeline && "key" in saved.timeline) {
      saved.key ??= saved.timeline.key // older forms kept the key on the timeline
      delete saved.timeline.key
    }
    return { ...DEFAULT_PARAMS, ...saved }
  } catch {
    return DEFAULT_PARAMS
  }
}

const viewFromHash = (): View => (location.hash === "#library" ? "library" : "generate")

/** The form for a saved song: its settings, with the seed back to Random unless keepSeed. */
function formFor(t: Track, keepSeed: boolean, fallback: GenerateParams): GenerateParams {
  const p = t.params
  return {
    ...DEFAULT_PARAMS,
    style: p.style,
    lyrics: p.lyrics,
    instrumental: p.instrumental ?? !p.lyrics.trim(),
    cot: p.cot,
    seed: keepSeed ? p.seed : null,
    max_seconds: p.max_seconds,
    cfg_scale: p.cfg_scale,
    temperature: p.temperature,
    top_p: p.top_p,
    top_k: p.top_k,
    repetition_penalty: p.repetition_penalty,
    // A draft's settings are its full-quality ones; the Draft switch says how it was rendered.
    ode_steps: p.draft ? (p.final_steps ?? DEFAULT_PARAMS.ode_steps) : p.ode_steps,
    draft: Boolean(p.draft),
    abc: p.abc ?? "",
    vocal_check: p.vocal_check ?? true,
    key: p.key ?? p.timeline?.key ?? null,
    timeline: p.timeline
      ? {
          bpm: p.timeline.bpm,
          meter: p.timeline.meter,
          strict: p.timeline.strict,
          sections: p.timeline.sections.map((s) => ({ ...s, id: newSectionId() })),
        }
      : fallback.timeline,
  }
}

export default function App() {
  const { snapshot, connected } = useBackend()
  const library = useLibrary(snapshot?.library_version, connected)
  const [params, setParams] = useState<GenerateParams>(loadForm)
  const [takes, setTakes] = useState(() => Math.min(8, Math.max(1, Number(localStorage.getItem(TAKES_KEY)) || 1)))
  const [currentId, setCurrentId] = useState<string | null>(null)
  const [autoPlay, setAutoPlay] = useState(false)
  const [playing, setPlaying] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [view, setViewState] = useState<View>(viewFromHash)
  const [selected, setSelected] = useState<string[]>([])
  // Deleted songs stay hidden for a few seconds before they go to the Recycle Bin, so Undo can bring them back.
  const [hidden, setHidden] = useState<ReadonlySet<string>>(new Set())
  const [exporting, setExporting] = useState<Track[] | null>(null)
  const [prompt, setPrompt] = useState<PromptRequest | null>(null)
  const [folderDeletion, setFolderDeletion] = useState<FolderDeletion | null>(null)
  const [unseen, setUnseen] = useState(false) // a song finished while the window was in the background
  const [held, setHeld] = useState(0) // moves under way with the player off its song's file
  const audio = useRef<HTMLAudioElement>(null)
  const seen = useRef<Set<string> | null>(null)
  const pendingDeletes = useRef(new Map<number, string[]>())

  useEffect(() => {
    // Older builds kept each card's waveform envelope in localStorage; the backend serves them now.
    for (const key of Object.keys(localStorage)) if (key.startsWith("yue2-peaks:")) localStorage.removeItem(key)
  }, [])
  useEffect(() => localStorage.setItem(FORM_KEY, JSON.stringify(params)), [params])
  useEffect(() => localStorage.setItem(TAKES_KEY, String(takes)), [takes])

  const setView = useCallback((next: View) => {
    setViewState(next)
    history.replaceState(null, "", next === "library" ? "#library" : location.pathname)
  }, [])
  useEffect(() => {
    const onHash = () => setViewState(viewFromHash())
    window.addEventListener("hashchange", onHash)
    return () => window.removeEventListener("hashchange", onHash)
  }, [])

  const tracks = useMemo(() => library.tracks.filter((t) => !hidden.has(t.id)), [library.tracks, hidden])
  const current = useMemo(() => tracks.find((t) => t.id === currentId) ?? null, [tracks, currentId])
  const { refresh } = library

  // The newest song is in the player when the studio opens.
  const firstLoad = useRef(true)
  useEffect(() => {
    if (!library.loaded || !firstLoad.current) return
    firstLoad.current = false
    if (library.tracks[0]) setCurrentId((id) => id ?? library.tracks[0].id)
  }, [library.loaded, library.tracks])

  const job = snapshot?.job ?? null
  const runningJob = job?.state === "running" ? job : null
  const queue = useMemo(() => snapshot?.queue ?? [], [snapshot?.queue])
  const transcribing = runningJob?.kind === "transcribe" // shown and cancelled by the score field
  const generating = runningJob !== null && !transcribing
  const importWaiting = queue.find((j) => j.kind === "transcribe") ?? null
  const busy = runningJob !== null || queue.length > 0
  const finalizing = useMemo(
    () => new Set([runningJob, ...queue].filter((j) => j?.kind === "finalize" && j.target).map((j) => j!.target!)),
    [runningJob, queue],
  )

  // React to each finished job exactly once.
  const onFinished = useCallback(
    (j: JobBrief) => {
      const nothingPlaying = audio.current?.paused ?? true
      if (j.kind === "transcribe") {
        const t = j.result
        if (j.state === "done" && t) {
          // A cover: the transcribed melody with planning set to melody-only, as upstream recommends,
          // so YuE2 writes a new accompaniment. The length is the recording's (a cap with lyrics).
          const seconds = Math.min(360, Math.max(10, Math.ceil(t.duration / 5) * 5))
          setParams((p) => ({ ...p, abc: t.abc, cot: "melody", max_seconds: p.instrumental ? seconds : Math.max(p.max_seconds, seconds) }))
          toast.success(`Melody of ${t.name} imported (${formatTime(t.duration)})`, {
            description:
              (t.truncated ? "Only the first 6:00 was transcribed. " : "") +
              "Planning is now Melody only. Add a style (and lyrics that follow the melody's sections), then Generate.",
          })
        } else if (j.state === "error") {
          toast.error(j.error ?? "Import from audio failed")
        } else if (j.state === "cancelled" && j.ran) {
          toast("Import from audio cancelled")
        }
        return
      }
      const name = j.track?.name ?? j.label
      if (j.state === "done" && j.track) {
        const track = j.track
        if (j.kind === "finalize") {
          // The full-quality render replaces the draft (a new song id).
          if (j.target) {
            setCurrentId((id) => (id === j.target ? track.id : id))
            setSelected((ids) => ids.map((id) => (id === j.target ? track.id : id)))
          }
          toast.success(`${name} is at full quality`, { description: "The draft went to the Recycle Bin." })
          announce("Full quality ready", name, { onClick: () => setView("library") })
        } else if (j.source === "mcp") {
          // Requested by another app over MCP: that app decides whether and when to play it.
          toast(`Song for another app added to the library (${formatTime(track.duration)})`)
        } else {
          // Autoplay only when nothing is playing, so a take you're listening to isn't cut off.
          if (nothingPlaying) {
            setAutoPlay(true)
            setCurrentId(track.id)
            toast.success(`${name} is ready (${formatTime(track.duration)})`)
          } else {
            toast.success(`${name} is ready (${formatTime(track.duration)})`, {
              action: { label: "Play", onClick: () => (setAutoPlay(true), setCurrentId(track.id)) },
            })
          }
          announce(`${name} is ready`, `${formatTime(track.duration)}${j.draft ? " · draft" : ""}`, {
            onClick: () => (setAutoPlay(true), setCurrentId(track.id)),
          })
        }
        if (!inFront()) setUnseen(true)
      } else if (j.state === "error") {
        toast.error(j.error ?? "Generation failed", { description: name })
        if (j.source === "studio") announce("A song failed", j.error ?? name, { failed: true })
      } else if (j.state === "cancelled" && j.ran) {
        toast(j.kind === "finalize" ? "Full-quality render stopped" : "Generation stopped", { description: name })
      }
    },
    [setView],
  )

  const recent = snapshot?.recent
  useEffect(() => {
    if (!recent) return
    if (seen.current === null) {
      seen.current = new Set(recent.map((j) => j.id)) // finished before this page loaded
      return
    }
    for (const j of recent) {
      if (seen.current.has(j.id)) continue
      seen.current.add(j.id)
      onFinished(j)
    }
  }, [recent, onFinished])

  // The window title carries progress and a ✓ for a song that finished in the background.
  useEffect(() => {
    if (runningJob && !transcribing) {
      const left = runningJob.eta != null ? `${formatTime(Math.ceil(runningJob.eta))} left` : runningJob.stage
      document.title = `${left}${queue.length ? ` (+${queue.length})` : ""} · ${TITLE}`
    } else document.title = unseen ? `✓ Song ready · ${TITLE}` : TITLE
  }, [runningJob, transcribing, queue.length, unseen])
  useEffect(() => {
    const onFocus = () => setUnseen(false)
    window.addEventListener("focus", onFocus)
    return () => window.removeEventListener("focus", onFocus)
  }, [])

  const status = snapshot?.status
  const usable = connected && status !== undefined && status !== "error"
  const generate = async () => {
    if (!usable || submitting) return
    if (!params.style.trim()) {
      toast.error("Add a style description first")
      return
    }
    if (loadNotifySettings().desktop) void askPermission() // a click: the one moment a browser lets a page ask
    setSubmitting(true)
    try {
      const { jobs } = await api.generate({ ...params, abc: params.abc.trim(), key: effectiveKey(params), takes })
      if (busy || status !== "ready") {
        toast(`${jobs.length > 1 ? `${jobs.length} takes` : "Song"} added to the queue`, {
          description: status !== "ready" ? "They start when the model has loaded." : undefined,
        })
      }
    } catch (e) {
      toast.error((e as Error).message)
    } finally {
      setSubmitting(false)
    }
  }

  /** Lets go of the loaded song's file: Windows can't move or delete a folder with an open file in it,
   *  and the player streams the song it has loaded. load() without a source stops the download, so the
   *  backend closes the file. */
  const letGo = useCallback(() => {
    const el = audio.current
    if (!el) return
    el.pause()
    el.removeAttribute("src")
    el.load()
  }, [])
  /** Runs `work` (a move) with the player off the loaded song's file if `affected`, then picks the song
   *  up again where it was. */
  const releasing = useCallback(
    async (affected: boolean, work: () => Promise<void>) => {
      const el = audio.current
      if (!affected || !el) return work()
      const src = el.getAttribute("src")
      const at = el.currentTime
      const resume = !el.paused
      letGo()
      setHeld((n) => n + 1)
      try {
        await work()
      } finally {
        el.addEventListener(
          "loadedmetadata",
          () => {
            if (el.getAttribute("src") !== src) return // another song was picked meanwhile
            el.currentTime = at
            if (resume) void el.play().catch(() => {})
          },
          { once: true },
        )
        setHeld((n) => n - 1)
      }
    },
    [letGo],
  )
  const holdsCurrent = (folder: string) => current !== null && (current.folder === folder || current.folder.startsWith(folder + "/"))

  // Deleting: hidden at once, sent to the Recycle Bin after the Undo window (or when the page closes).
  const commitDeletes = useCallback(
    async (token: number) => {
      const ids = pendingDeletes.current.get(token)
      if (!ids || !pendingDeletes.current.delete(token)) return
      let failed = ids
      try {
        const { deleted } = await api.deleteTracks(ids)
        failed = ids.filter((id) => !deleted.includes(id))
        if (failed.length) toast.error("Some songs couldn't go to the Recycle Bin", { description: "A file may be open in another program." })
      } catch (e) {
        toast.error((e as Error).message)
      }
      // Deleted songs stay hidden: un-hiding them as soon as a refetch lands could show them again
      // for a moment if an older listing arrives last. Only the ones that failed come back.
      if (failed.length) {
        await refresh()
        setHidden((h) => new Set([...h].filter((id) => !failed.includes(id))))
      }
    },
    [refresh],
  )
  useEffect(() => {
    const flush = () => {
      for (const ids of pendingDeletes.current.values()) {
        navigator.sendBeacon("/api/tracks/delete", new Blob([JSON.stringify({ ids })], { type: "application/json" }))
      }
      pendingDeletes.current.clear()
    }
    window.addEventListener("pagehide", flush)
    return () => window.removeEventListener("pagehide", flush)
  }, [])

  const busyTargets = finalizing
  const actions: TrackActions = {
    currentId,
    playing,
    folders: library.folders,
    finalizing,
    play: (t) => {
      const el = audio.current
      if (t.id === currentId && el) {
        if (el.paused) el.play().catch(() => {})
        else el.pause()
        return
      }
      setAutoPlay(true)
      setCurrentId(t.id)
    },
    useSettings: (t, keepSeed = false) => {
      setParams((prev) => formFor(t, keepSeed, prev))
      setView("generate")
      if (keepSeed) toast(`Settings and seed ${t.params.seed} loaded`, { description: "Generate makes the same song again." })
      else
        toast("Settings loaded", {
          description: "Seed is on Random, so Generate makes a new take.",
          action: { label: `Use seed ${t.params.seed}`, onClick: () => setParams((p) => ({ ...p, seed: t.params.seed })) },
        })
    },
    anotherTake: (t) => {
      api
        .anotherTake(t.id)
        .then(() => toast(`Another take of ${t.name} queued`, { description: t.folder ? `It goes into ${t.folder}.` : undefined }))
        .catch((e: Error) => toast.error(e.message))
    },
    finalize: (t) => {
      api
        .finalize(t.id)
        .then(() =>
          toast(`Full-quality render of ${t.name} queued`, {
            description: "The melody stays the same. It takes about half the time of a new song; then the draft goes to the Recycle Bin.",
          }),
        )
        .catch((e: Error) => toast.error(e.message))
    },
    rename: (t) =>
      setPrompt({
        title: "Rename song",
        value: t.name,
        confirm: "Rename",
        onSubmit: async (name) => {
          await api.updateTrack(t.id, { name })
          await refresh()
        },
      }),
    update: (ids, patch: TrackPatch) => {
      const moving = patch.folder !== undefined
      void releasing(moving && currentId !== null && ids.includes(currentId), async () => {
        try {
          await api.updateTracks(ids, patch)
          if (moving) toast(`Moved ${ids.length === 1 ? "1 song" : `${ids.length} songs`} to ${patch.folder || "the library (no folder)"}`)
        } catch (e) {
          toast.error((e as Error).message)
        }
        await refresh()
      })
    },
    editTags: (t) =>
      setPrompt({
        title: `Tags for ${t.name}`,
        description: "Separate them with commas. Search finds songs by their tags.",
        value: t.tags.join(", "),
        placeholder: "e.g. boss fight, dark, keeper",
        confirm: "Save",
        allowEmpty: true,
        onSubmit: async (text) => {
          await api.updateTrack(t.id, { tags: text.split(",").map((s) => s.trim()).filter(Boolean) })
          await refresh()
        },
      }),
    newFolderFor: (ids) =>
      setPrompt({
        title: "New folder",
        description: ids.length ? `${ids.length === 1 ? "The song moves" : `The ${ids.length} songs move`} into it. A / makes a folder inside another.` : undefined,
        value: "",
        placeholder: "e.g. Game OST/Boss fights",
        confirm: ids.length ? "Create and move" : "Create",
        onSubmit: async (path) => {
          const made = await api.createFolder(path)
          if (ids.length) await releasing(currentId !== null && ids.includes(currentId), () => api.updateTracks(ids, { folder: made.path }).then(() => {}))
          await refresh()
        },
      }),
    remove: (ids) => {
      const gone = ids.filter((id) => !busyTargets.has(id))
      if (gone.length < ids.length) toast.error("A draft queued for its full-quality render can't be deleted; take it off the queue first.")
      if (!gone.length) return
      const names = gone.map((id) => tracks.find((t) => t.id === id)?.name ?? id)
      if (currentId && gone.includes(currentId)) {
        letGo() // so its folder can go to the Recycle Bin
        setAutoPlay(false)
      }
      setHidden((h) => new Set([...h, ...gone]))
      setSelected((s) => s.filter((id) => !gone.includes(id)))
      const token = Date.now() + Math.random()
      pendingDeletes.current.set(token, gone)
      window.setTimeout(() => void commitDeletes(token), UNDO_MS)
      toast(gone.length === 1 ? `Deleted ${names[0]}` : `Deleted ${gone.length} songs`, {
        description: "They go to the Recycle Bin.",
        duration: UNDO_MS,
        action: {
          label: "Undo",
          onClick: () => {
            if (pendingDeletes.current.delete(token)) setHidden((h) => new Set([...h].filter((id) => !gone.includes(id))))
          },
        },
      })
    },
    reveal: (t) => void api.reveal(t.id).catch((e: Error) => toast.error(e.message)),
    exportTracks: setExporting,
  }

  const folderActions: FolderActions = {
    create: (parent) =>
      setPrompt({
        title: parent ? `New folder in ${parent.split("/").pop()}` : "New folder",
        value: parent ? `${parent}/` : "",
        placeholder: "e.g. Game OST/Boss fights",
        confirm: "Create",
        onSubmit: async (path) => {
          await api.createFolder(path)
          await refresh()
        },
      }),
    rename: (path, onRenamed) =>
      setPrompt({
        title: "Rename folder",
        description: "Its songs and subfolders move with it. A / moves it inside another folder.",
        value: path,
        confirm: "Rename",
        onSubmit: async (next) => {
          await releasing(holdsCurrent(path), async () => {
            const renamed = await api.renameFolder(path, next)
            onRenamed?.(renamed.path)
          })
          await refresh()
        },
      }),
    move: (path, parent, onRenamed) => {
      const name = path.split("/").pop() ?? path
      const target = parent ? `${parent}/${name}` : name
      if (target === path) return
      void releasing(holdsCurrent(path), async () => {
        try {
          const moved = await api.renameFolder(path, target)
          onRenamed?.(moved.path)
          toast(`Moved ${name} to ${parent || "the library"}`)
        } catch (e) {
          toast.error((e as Error).message)
        }
        await refresh()
      })
    },
    reveal: (path) => void api.openLibraryFolder(path).catch((e: Error) => toast.error(e.message)),
    remove: (path, songs) => {
      const run = async (mode: "keep" | "recycle") => {
        const affected = holdsCurrent(path)
        if (mode === "recycle" && affected) {
          letGo()
          setCurrentId(null)
        }
        await releasing(mode === "keep" && affected, async () => {
          try {
            await api.deleteFolder(path, mode)
          } catch (e) {
            toast.error((e as Error).message)
          }
        })
        await refresh()
      }
      if (songs) setFolderDeletion({ path, songs, onConfirm: run })
      else void run("keep")
    },
  }

  return (
    <div className="flex h-svh flex-col overflow-hidden select-none">
      <TitleBar snapshot={snapshot} connected={connected} />
      <div className="flex min-h-0 flex-1 gap-2.5 p-2.5">
        <Sidebar view={view} onChange={setView} />
        <main className="flex min-h-0 min-w-0 flex-1 flex-col gap-2.5">
          {!connected && snapshot && (
            <Alert variant="destructive" className="panel shrink-0">
              <AlertTitle>Backend is not running</AlertTitle>
              <AlertDescription>Start YuE2 Studio from the Start menu. This page reconnects automatically.</AlertDescription>
            </Alert>
          )}
          {connected && snapshot && snapshot.status !== "ready" && (
            <Alert variant={snapshot.status === "error" ? "destructive" : "default"} className="panel shrink-0">
              {snapshot.status !== "error" && <Loader2Icon className="animate-spin" />}
              <AlertTitle>{snapshot.status === "error" ? "Model failed to load" : snapshot.detail || "Starting"}</AlertTitle>
              <AlertDescription>
                {snapshot.status === "error" ? snapshot.detail : "You can fill in the form meanwhile. Songs you Generate now start once it has loaded."}
              </AlertDescription>
            </Alert>
          )}

          <Player
            track={current}
            autoPlay={autoPlay}
            job={generating ? runningJob : null}
            audio={audio}
            onPlayingChange={setPlaying}
            onStop={runningJob ? () => void api.cancel(runningJob.id) : undefined}
            waiting={queue.length}
            suspended={held > 0}
          />

          {/* Generate stays mounted so the form's open sections and selection survive view switches. */}
          <div className={cn("flex min-h-0 flex-1 flex-col gap-2.5 overflow-y-auto", view !== "generate" && "hidden")}>
            <GenerateForm
              params={params}
              onChange={setParams}
              job={runningJob}
              importWaiting={importWaiting}
              audioImport={snapshot?.audio_import ?? false}
              onGenerate={generate}
              action={
                <GenerateButton
                  takes={takes}
                  onTakes={setTakes}
                  draft={params.draft}
                  queueing={busy}
                  submitting={submitting}
                  disabled={!usable || submitting}
                  title={!usable ? "Waiting for the backend" : busy ? "Adds to the queue (Ctrl+Enter)" : "Generate (Ctrl+Enter)"}
                  onGenerate={generate}
                />
              }
            />
            <QueuePanel queue={queue} queueEta={snapshot?.queue_eta ?? null} onRemove={(id) => void api.cancel(id)} onClear={() => void api.clearQueue()} />
            <RecentSongs tracks={tracks} actions={actions} generating={generating} onShowLibrary={() => setView("library")} />
          </div>
          {view === "library" && (
            <LibraryView
              tracks={tracks}
              folders={library.folders}
              loaded={library.loaded}
              actions={actions}
              folderActions={folderActions}
              selected={selected}
              onSelect={setSelected}
            />
          )}
        </main>
      </div>
      <StatusBar snapshot={snapshot} connected={connected} current={current} onShowQueue={() => setView("generate")} />
      <ExportDialog tracks={exporting} onClose={() => setExporting(null)} />
      <PromptDialog request={prompt} onClose={() => setPrompt(null)} />
      <DeleteFolderDialog request={folderDeletion} onClose={() => setFolderDeletion(null)} />
    </div>
  )
}
