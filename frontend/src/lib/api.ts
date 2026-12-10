export type Cot = "full" | "melody" | "off"

export const SECTION_LABELS = [
  "intro",
  "verse",
  "pre-chorus",
  "chorus",
  "bridge",
  "interlude",
  "instrumental",
  "outro",
  "silence",
] as const
export type SectionLabel = (typeof SECTION_LABELS)[number]
export type Meter = "4/4" | "3/4"
/** Every key the backend accepts (up to 7 sharps or flats), by pitch; enharmonic spellings side by side. */
export const MAJOR_KEYS = ["C", "C#", "Db", "D", "Eb", "E", "F", "F#", "Gb", "G", "Ab", "A", "Bb", "B", "Cb"] as const
export const MINOR_KEYS = ["Cm", "C#m", "Dm", "D#m", "Ebm", "Em", "Fm", "F#m", "Gm", "G#m", "Abm", "Am", "A#m", "Bbm", "Bm"] as const
export const KEY_HINT = "Auto lets YuE2 choose; it nearly always picks E or A minor. Pick a key to vary the harmony."

export interface Section {
  id: string
  label: SectionLabel
  bars: number
  /** Extra style text used only for this section (rendered separately when `strict`). */
  description?: string
}

export interface Timeline {
  bpm: number
  meter: Meter
  sections: Section[]
  /** Render each section separately so boundaries land exactly on the bar grid. */
  strict?: boolean
}

export const beatsPerBar = (meter: Meter) => (meter === "3/4" ? 3 : 4)
export const timelineBars = (t: Timeline) => t.sections.reduce((sum, s) => sum + s.bars, 0)
export const timelineSeconds = (t: Timeline) => (timelineBars(t) * beatsPerBar(t.meter) * 60) / t.bpm
/** The key to send: a custom score sets its own key, and without planning there is no score to set it on. */
export const effectiveKey = (p: GenerateParams) => (p.abc.trim() || p.cot === "off" ? null : p.key)
export const newSectionId = () => Math.random().toString(36).slice(2, 10)

export interface GenerateParams {
  style: string
  lyrics: string
  instrumental: boolean
  timeline: Timeline
  /** The song's key ("A", "F#m", ...); null = YuE2 picks. Applies to every planned score. */
  key: string | null
  cot: Cot
  seed: number | null
  max_seconds: number
  cfg_scale: number | null
  temperature: number
  top_p: number
  top_k: number
  repetition_penalty: number
  ode_steps: number
  abc: string
  /** Instrumentals: listen for stray singing and re-render the part that has it (up to 2 times). */
  vocal_check: boolean
  /** Fewer flow steps (DRAFT_STEPS), for auditioning takes; a draft is rendered at full quality later. */
  draft: boolean
}

/** Flow steps a draft renders with (engine.DRAFT_STEPS). */
export const DRAFT_STEPS = 12

export interface VocalCheck {
  threshold?: number
  attempts?: { from: string | null; sections: { label: string; singing: number }[] }[]
  kept?: number
  clean?: boolean
  skipped?: string
}

export interface Track {
  id: string
  created: string
  duration: number
  truncated: boolean
  seconds_taken: number
  has_score: boolean
  /** Library fields, kept in the song's meta.json. */
  name: string
  folder: string
  starred: boolean
  tags: string[]
  /** Card envelope (null until the backend has analyzed an older song), sample peak and loudness. */
  peaks: number[] | null
  peak_db: number | null
  lufs: number | null
  /** Changes whenever the audio file does; appended to audio URLs so a stale copy is never played. */
  rev: number
  source?: "studio" | "mcp"
  vocal_check?: VocalCheck | null
  finalize?: { from: string; draft_steps: number; steps: number; seconds: number } | null
  params: Omit<GenerateParams, "timeline" | "key" | "draft"> & {
    seed: number
    key?: string | null
    draft?: boolean
    /** A draft's flow steps for its full-quality render. */
    final_steps?: number
    timeline?: {
      bpm: number
      meter: Meter
      key?: string | null
      strict?: boolean
      sections: { label: SectionLabel; bars: number; description?: string }[]
    } | null
  }
}

export type JobKind = "song" | "transcribe" | "finalize"

export interface Job {
  id: string
  state: "queued" | "running" | "done" | "error" | "cancelled"
  stage: string
  completed: number
  total: number | null
  unit: string | null
  audio_seconds: number
  max_seconds: number
  elapsed: number
  error: string | null
  track: Track | null
  part: string | null
  /** "mcp" when another app requested it; the studio then leaves playback to that app. */
  source: "studio" | "mcp"
  /** "transcribe": Import from audio. "finalize": a draft's full-quality render (target is the draft). */
  kind: JobKind
  result: Transcription | null
  /** Seconds left (null when unknown); eta_upper: only a bound, songs with lyrics may end sooner. */
  eta?: number | null
  eta_upper?: boolean
  estimate?: number | null
  draft?: boolean
  target?: string | null
  label?: string
}

/** A queued or finished job, as the queue and the list of finished jobs carry it. */
export interface JobBrief {
  id: string
  state: Job["state"]
  kind: JobKind
  source: "studio" | "mcp"
  label: string
  instrumental: boolean
  max_seconds: number | null
  draft: boolean
  seed: number | null
  estimate: number | null
  error: string | null
  target: string | null
  /** It left the queue (false: cancelled while waiting). */
  ran: boolean
  track: { id: string; name: string; duration: number } | null
  result: Transcription | null
  /** The library folder it will be filed in, as asked for (an MCP client's project, Another take's folder). */
  folder?: string | null
}

/** Import from audio: SheetSage2's melody-only score for a recording. */
export interface Transcription {
  abc: string
  name: string
  duration: number
  /** Only the first 6:00 (YuE2's longest song) was transcribed. */
  truncated: boolean
  warnings: string[]
  /** Folder under imports\ with SheetSage2's score, MIDI and annotations. */
  folder: string
}

export interface Snapshot {
  status: "starting" | "downloading" | "loading" | "ready" | "error"
  detail: string
  gpu: { name: string; total_gib: number; used_gib: number; last_peak_gib: number | null } | null
  /** The job running now, else the last one that ran. */
  job: Job | null
  /** Waiting, in the order they run. */
  queue: JobBrief[]
  /** Recently finished jobs, newest last: the page reacts to each once. */
  recent: JobBrief[]
  /** Seconds until the queue is empty (null when unknown). */
  queue_eta: number | null
  /** Moves on every library change; the page refetches the library when it does. */
  library_version: number
  /** SheetSage2 is installed (Install.cmd adds it). */
  audio_import: boolean
}

export interface LibrarySnapshot {
  version: number
  folders: string[]
  tracks: Track[]
}

export type TrackPatch = Partial<Pick<Track, "name" | "folder" | "starred" | "tags">>

export type ExportFormat = "mp3" | "flac" | "wav"

export interface ExportOptions {
  format: ExportFormat
  /** FLAC 16/24, WAV 16/24/32 (float). */
  bits: number
  /** MP3 128-320 kbps. */
  bitrate: number
  /** null keeps 48 kHz. */
  rate: number | null
  /** "peak:-1", "lufs:-14", ... or null. */
  normalize: string | null
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, init)
  if (!res.ok) {
    let message = res.statusText
    try {
      message = (await res.json()).detail ?? message
    } catch {
      /* not JSON */
    }
    throw new Error(message)
  }
  return res.json()
}

const json = (method: string, body?: unknown): RequestInit => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: body === undefined ? undefined : JSON.stringify(body),
})

const track = (id: string) => `/api/tracks/${encodeURIComponent(id)}`

export const api = {
  /** Queues `takes` songs with these settings (into `folder`, if given). */
  generate: (params: GenerateParams & { takes?: number; folder?: string }) =>
    request<{ jobs: Job[] }>("/api/generate", json("POST", params)),
  /** Import from audio: uploads the file and queues its transcription to a melody score (it runs next). */
  transcribe: (file: File) =>
    request<Job>(`/api/transcribe?name=${encodeURIComponent(file.name)}`, {
      method: "POST",
      headers: { "Content-Type": file.type || "application/octet-stream" },
      body: file,
    }),
  /** Stops the job with this id (running or waiting); with none, the running job. */
  cancel: (id?: string) => request<{ ok: boolean }>("/api/cancel", json("POST", id ? { id } : {})),
  clearQueue: () => request<{ cleared: number }>("/api/queue/clear", json("POST", {})),
  library: () => request<LibrarySnapshot>("/api/library"),
  updateTrack: (id: string, patch: TrackPatch) => request<Track>(track(id), json("PATCH", patch)),
  updateTracks: (ids: string[], patch: TrackPatch) =>
    request<{ tracks: Track[] }>("/api/tracks/update", json("POST", { ids, patch })),
  /** To the Recycle Bin. */
  deleteTracks: (ids: string[]) => request<{ deleted: string[] }>("/api/tracks/delete", json("POST", { ids })),
  /** Queues a song with this one's settings and a new seed. */
  anotherTake: (id: string) => request<Job>(`${track(id)}/take`, json("POST", {})),
  /** Queues a draft's full-quality render. */
  finalize: (id: string) => request<Job>(`${track(id)}/finalize`, json("POST", {})),
  reveal: (id: string) => request(`${track(id)}/reveal`, json("POST", {})),
  /** Opens the library, or one of its folders, in Explorer. */
  openLibraryFolder: (path = "") => request(`/api/library/open?path=${encodeURIComponent(path)}`, json("POST", {})),
  createFolder: (path: string) => request<{ path: string }>("/api/library/folders", json("POST", { path })),
  renameFolder: (path: string, newPath: string) =>
    request<{ path: string }>("/api/library/folders", json("PATCH", { path, new_path: newPath })),
  deleteFolder: (path: string, songs: "keep" | "recycle") =>
    request(`/api/library/folders?path=${encodeURIComponent(path)}&songs=${songs}`, { method: "DELETE" }),
  audioUrl: (t: Pick<Track, "id" | "rev">) => `${track(t.id)}/audio.flac?rev=${t.rev}`,
  waveformUrl: (t: Pick<Track, "id" | "rev">) => `${track(t.id)}/waveform?rev=${t.rev}`,
  downloadUrl: (t: Pick<Track, "id" | "rev">) => `${track(t.id)}/audio.flac?download=true&rev=${t.rev}`,
  mp3Url: (t: Pick<Track, "id" | "rev">) => `${track(t.id)}/audio.mp3?rev=${t.rev}`,
  scoreUrl: (t: Pick<Track, "id">) => `${track(t.id)}/score.abc`,
  exportUrl: (t: Pick<Track, "id" | "rev">, o: ExportOptions, filename?: string) => {
    const q = new URLSearchParams({ format: o.format, bits: String(o.bits), bitrate: String(o.bitrate), rev: String(t.rev) })
    if (o.rate) q.set("rate", String(o.rate))
    if (o.normalize) q.set("normalize", o.normalize)
    if (filename) q.set("filename", filename)
    return `${track(t.id)}/export?${q}`
  },
}

/** A name Windows accepts as a file name: reserved characters and control codes become "_". */
export function safeFileName(name: string, fallback = "song") {
  const cleaned = [...name].map((c) => (c.charCodeAt(0) < 32 || '<>:"/\\|?*'.includes(c) ? "_" : c)).join("")
  return cleaned.replace(/^[\s.]+|[\s.]+$/g, "").slice(0, 150) || fallback
}

/** "about 1:10 left" / "up to 3:20 left" / "almost done". */
export function formatLeft(seconds: number | null | undefined, upper = false) {
  if (seconds == null) return null
  if (seconds < 3) return "almost done"
  return `${upper ? "up to" : "about"} ${formatTime(Math.ceil(seconds))} left`
}

export function formatTime(seconds: number) {
  if (!Number.isFinite(seconds) || seconds < 0) seconds = 0
  const m = Math.floor(seconds / 60)
  const s = Math.floor(seconds % 60)
  return `${m}:${s.toString().padStart(2, "0")}`
}

/** Like formatTime, with tenths when the length isn't a whole second (e.g. 1:07.5). */
export function formatLength(seconds: number) {
  const tenths = Math.round(seconds * 10) % 10
  return formatTime(seconds) + (tenths ? `.${tenths}` : "")
}
