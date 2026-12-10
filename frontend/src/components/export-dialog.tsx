import { useEffect, useState } from "react"
import { FolderOpenIcon, Loader2Icon } from "lucide-react"
import { toast } from "sonner"

import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { api, safeFileName, type ExportFormat, type ExportOptions, type Track } from "@/lib/api"

const OPTIONS_KEY = "yue2-export"
const DEFAULTS: ExportOptions & { template: string } = { format: "mp3", bits: 24, bitrate: 320, rate: null, normalize: null, template: "{name}" }

// The File System Access API (Chromium): the studio runs in an Edge or Chrome window, so it can write
// straight into a folder you pick, and remember that folder for next time.
interface DirectoryHandle {
  name: string
  getFileHandle(name: string, options?: { create?: boolean }): Promise<{ createWritable(): Promise<{ write(data: Blob): Promise<void>; close(): Promise<void> }> }>
  queryPermission(options: { mode: "readwrite" }): Promise<PermissionState>
  requestPermission(options: { mode: "readwrite" }): Promise<PermissionState>
}
const pickDirectory = (window as unknown as { showDirectoryPicker?: (o?: object) => Promise<DirectoryHandle> }).showDirectoryPicker

function remembered<T>(mode: "get" | "put", value?: T): Promise<T | undefined> {
  return new Promise((resolve) => {
    const open = indexedDB.open("yue2-studio", 1)
    open.onupgradeneeded = () => open.result.createObjectStore("handles")
    open.onerror = () => resolve(undefined)
    open.onsuccess = () => {
      const store = open.result.transaction("handles", mode === "get" ? "readonly" : "readwrite").objectStore("handles")
      const req = mode === "get" ? store.get("export-dir") : store.put(value, "export-dir")
      req.onsuccess = () => resolve(mode === "get" ? (req.result as T) : value)
      req.onerror = () => resolve(undefined)
    }
  })
}

function loadOptions(): typeof DEFAULTS {
  try {
    return { ...DEFAULTS, ...JSON.parse(localStorage.getItem(OPTIONS_KEY) ?? "{}") }
  } catch {
    return DEFAULTS
  }
}

function fileStem(template: string, t: Track, index: number, count: number) {
  const date = t.created.slice(0, 10)
  const n = String(index + 1).padStart(String(count).length, "0")
  return safeFileName(
    template
      .replaceAll("{name}", t.name)
      .replaceAll("{n}", n)
      .replaceAll("{seed}", String(t.params.seed))
      .replaceAll("{folder}", t.folder.replaceAll("/", " - "))
      .replaceAll("{date}", date),
  )
}

async function uniqueName(dir: DirectoryHandle, stem: string, ext: string) {
  for (let i = 1; ; i++) {
    const name = i === 1 ? `${stem}.${ext}` : `${stem} (${i}).${ext}`
    try {
      await dir.getFileHandle(name)
    } catch {
      return name // doesn't exist yet
    }
  }
}

const sel = (label: string, value: string, onChange: (v: string) => void, options: [string, string][], hint?: string) => (
  <div className="grid gap-1.5" title={hint}>
    <Label>{label}</Label>
    <Select value={value} onValueChange={onChange}>
      <SelectTrigger className="h-9 w-full bg-panel">
        <SelectValue />
      </SelectTrigger>
      <SelectContent position="popper">
        {options.map(([v, l]) => (
          <SelectItem key={v} value={v}>
            {l}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  </div>
)

/** Converted copies of songs (format, rate, loudness, file names), written into a folder you pick or downloaded. */
export function ExportDialog({ tracks, onClose }: { tracks: Track[] | null; onClose: () => void }) {
  const [opts, setOpts] = useState(loadOptions)
  const [dir, setDir] = useState<DirectoryHandle | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const open = tracks !== null && tracks.length > 0

  useEffect(() => {
    if (open && pickDirectory) void remembered<DirectoryHandle>("get").then((d) => d && setDir(d))
  }, [open])
  useEffect(() => localStorage.setItem(OPTIONS_KEY, JSON.stringify(opts)), [opts])

  const set = (patch: Partial<typeof opts>) => setOpts((o) => ({ ...o, ...patch }))
  const choose = async () => {
    try {
      const picked = await pickDirectory!({ id: "yue2-export", mode: "readwrite" })
      setDir(picked)
      await remembered("put", picked)
    } catch {
      /* cancelled */
    }
  }

  const run = async () => {
    if (!tracks) return
    let target = dir
    if (target && (await target.queryPermission({ mode: "readwrite" })) !== "granted") {
      if ((await target.requestPermission({ mode: "readwrite" })) !== "granted") target = null
    }
    const notes: string[] = []
    try {
      for (const [i, t] of tracks.entries()) {
        setBusy(tracks.length > 1 ? `Exporting ${i + 1} of ${tracks.length}…` : "Exporting…")
        const stem = fileStem(opts.template, t, i, tracks.length)
        const res = await fetch(api.exportUrl(t, opts, stem))
        if (!res.ok) throw new Error((await res.json().catch(() => null))?.detail ?? res.statusText)
        for (const note of JSON.parse(res.headers.get("X-Export-Notes") ?? "[]") as string[]) notes.push(`${t.name}: ${note}`)
        const blob = await res.blob()
        if (target) {
          const name = await uniqueName(target, stem, opts.format)
          const writable = await (await target.getFileHandle(name, { create: true })).createWritable()
          await writable.write(blob)
          await writable.close()
        } else {
          const a = document.createElement("a")
          a.href = URL.createObjectURL(blob)
          a.download = `${stem}.${opts.format}`
          a.click()
          setTimeout(() => URL.revokeObjectURL(a.href), 60_000)
        }
      }
      for (const note of notes) toast.warning(note)
      toast.success(`Exported ${tracks.length === 1 ? tracks[0].name : `${tracks.length} songs`}`, {
        description: target ? `To ${target.name}` : "To your Downloads folder",
      })
      onClose()
    } catch (e) {
      toast.error(`Export failed: ${(e as Error).message}`)
    } finally {
      setBusy(null)
    }
  }

  const quality: [string, string][] =
    opts.format === "mp3"
      ? [["320", "320 kbps"], ["256", "256 kbps"], ["192", "192 kbps"], ["128", "128 kbps"]]
      : opts.format === "flac"
        ? [["24", "24-bit"], ["16", "16-bit (CD)"]]
        : [["24", "24-bit"], ["16", "16-bit (CD)"], ["32", "32-bit float"]]
  return (
    <Dialog open={open} onOpenChange={(o) => !o && !busy && onClose()}>
      <DialogContent className="panel sm:max-w-xl">
        <DialogHeader>
          <DialogTitle>Export {tracks && tracks.length > 1 ? `${tracks.length} songs` : tracks?.[0]?.name}</DialogTitle>
          <DialogDescription>Converted copies; the songs in the library stay as they are (48 kHz, 24-bit FLAC).</DialogDescription>
        </DialogHeader>
        <div className="grid grid-cols-2 gap-4 py-1">
          {sel("Format", opts.format, (v) => set({ format: v as ExportFormat, bits: v === "flac" && opts.bits === 32 ? 24 : opts.bits }), [
            ["mp3", "MP3"],
            ["flac", "FLAC"],
            ["wav", "WAV"],
          ])}
          {sel(opts.format === "mp3" ? "Bitrate" : "Bit depth", String(opts.format === "mp3" ? opts.bitrate : opts.bits), (v) => set(opts.format === "mp3" ? { bitrate: Number(v) } : { bits: Number(v) }), quality)}
          {sel("Sample rate", String(opts.rate ?? "keep"), (v) => set({ rate: v === "keep" ? null : Number(v) }), [
            ["keep", "48 kHz (as generated)"],
            ["44100", "44.1 kHz (CD, most players)"],
          ])}
          {sel(
            "Loudness",
            opts.normalize ?? "none",
            (v) => set({ normalize: v === "none" ? null : v }),
            [
              ["none", "As generated"],
              ["lufs:-14", "−14 LUFS (streaming)"],
              ["lufs:-16", "−16 LUFS (podcasts, Apple)"],
              ["lufs:-23", "−23 LUFS (broadcast)"],
              ["peak:-1", "Peak at −1 dB"],
            ],
            "Loudness targets never push peaks above −1 dB; if that stops one short, you'll get a note.",
          )}
          <div className="col-span-2 grid gap-1.5">
            <Label title="{name} {n} (1, 2, ...) {seed} {folder} {date}">File names</Label>
            <Input className="bg-panel" value={opts.template} onChange={(e) => set({ template: e.target.value })} />
            <span className="text-xs text-muted-foreground">
              {"{name}"} {"{n}"} {"{seed}"} {"{folder}"} {"{date}"} · e.g. {tracks?.[0] ? `${fileStem(opts.template, tracks[0], 0, tracks.length)}.${opts.format}` : ""}
            </span>
          </div>
          <div className="col-span-2 grid gap-1.5">
            <Label>Save to</Label>
            {pickDirectory ? (
              <div className="flex gap-2">
                <div className="flex h-9 min-w-0 flex-1 items-center gap-2 rounded-md border border-input bg-panel px-3 text-sm">
                  <FolderOpenIcon className="size-4 shrink-0 text-muted-foreground" />
                  <span className="truncate">{dir ? dir.name : "Downloads (choose a folder to write there directly)"}</span>
                </div>
                <Button variant="secondary" onClick={choose}>
                  Choose…
                </Button>
                {dir && (
                  <Button variant="ghost" onClick={() => setDir(null)} title="Use the Downloads folder">
                    Downloads
                  </Button>
                )}
              </div>
            ) : (
              <span className="text-sm text-muted-foreground">Your Downloads folder</span>
            )}
          </div>
        </div>
        <DialogFooter>
          <Button variant="ghost" onClick={onClose} disabled={busy !== null}>
            Cancel
          </Button>
          <Button onClick={run} disabled={busy !== null} className="min-w-28">
            {busy ? (
              <>
                <Loader2Icon className="animate-spin" /> {busy}
              </>
            ) : (
              "Export"
            )}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
