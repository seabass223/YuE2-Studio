import { useEffect, useState } from "react"
import { Loader2Icon, SquareIcon } from "lucide-react"

import { Progress } from "@/components/ui/progress"
import { formatLeft, formatTime, type Job } from "@/lib/api"
import { cn } from "@/lib/utils"

const STAGES = ["Planning score", "Generating song", "Synthesizing audio", "Decoding audio"]

type JobStatus = Pick<Job, "stage" | "completed" | "total" | "unit" | "audio_seconds" | "max_seconds" | "elapsed" | "part"> &
  Partial<Pick<Job, "eta" | "eta_upper" | "kind">>

/** Progress through the current stage, or null when the stage doesn't know its total. */
export function jobPercent(job: JobStatus) {
  if (job.stage === "Generating song") return Math.min(100, (job.audio_seconds / job.max_seconds) * 100)
  return job.total ? (job.completed / job.total) * 100 : null
}

export function JobProgress({ job, onStop }: { job: JobStatus; onStop?: () => void }) {
  const index = job.kind === "finalize" ? -1 : STAGES.indexOf(job.stage)
  const value = jobPercent(job)
  let detail = ""
  if (job.stage === "Generating song") {
    detail = `${formatTime(job.audio_seconds)} of music (max ${formatTime(job.max_seconds)})`
  } else if (job.total) {
    detail = `${job.completed} / ${job.total} ${job.unit ?? ""}`
  } else if (job.stage === "Planning score") {
    detail = `${job.completed} score tokens`
  } else if (job.stage === "Transcribing melody" && job.completed) {
    detail = `${job.completed} ${job.unit}`
  }
  const left = formatLeft(job.eta, job.eta_upper)
  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-baseline justify-between gap-3 text-sm">
        <span className="flex min-w-0 items-center gap-2">
          <Loader2Icon className="size-3.5 shrink-0 animate-spin text-muted-foreground" />
          {index >= 0 && <span className="text-muted-foreground">{index + 1}/4</span>}
          <span className="truncate">{job.stage}</span>
        </span>
        <span className="flex shrink-0 items-center gap-3 text-xs tabular-nums text-muted-foreground">
          {left && <span className="text-foreground/80" title="Estimated from how long recent songs took on this GPU">{left}</span>}
          <span title="Time so far">{formatTime(job.elapsed)}</span>
        </span>
      </div>
      <Progress value={value ?? 0} className={value === null ? "animate-pulse" : undefined} />
      <div className="flex h-4 items-center justify-between gap-3">
        <span className="truncate text-xs tabular-nums text-muted-foreground">
          {job.part ? `${job.part}${detail ? " · " + detail : ""}` : detail}
        </span>
        {onStop && <StopButton onStop={onStop} />}
      </div>
    </div>
  )
}

/** Stops the running job on a second click, so one stray click doesn't throw away minutes of work. */
function StopButton({ onStop }: { onStop: () => void }) {
  const [armed, setArmed] = useState(false)
  useEffect(() => {
    if (!armed) return
    const timer = window.setTimeout(() => setArmed(false), 3000)
    return () => window.clearTimeout(timer)
  }, [armed])
  return (
    <button
      className={cn(
        "-my-1 flex shrink-0 items-center gap-1.5 rounded px-2 py-0.5 text-xs font-medium",
        armed ? "bg-destructive/20 text-destructive" : "text-muted-foreground hover:bg-white/5 hover:text-foreground",
      )}
      title="Stop this song (songs waiting in the queue still run)"
      onClick={() => {
        if (armed) {
          setArmed(false)
          onStop()
        } else setArmed(true)
      }}
    >
      <SquareIcon className="size-3 fill-current" />
      {armed ? "Click again to stop" : "Stop"}
    </button>
  )
}
