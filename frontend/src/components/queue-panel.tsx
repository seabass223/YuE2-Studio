import { XIcon } from "lucide-react"

import { formatTime, type JobBrief } from "@/lib/api"

function describe(j: JobBrief) {
  if (j.kind === "finalize") return "full-quality render"
  if (j.kind === "transcribe") return "Import from audio"
  return [
    j.instrumental ? "Instrumental" : "Vocal",
    j.max_seconds != null && `${j.instrumental ? "" : "up to "}${formatTime(j.max_seconds)}`,
    j.draft && "draft",
    j.seed != null && `seed ${j.seed}`,
    j.source === "mcp" && "for another app",
    j.folder && `into ${j.folder}`,
  ]
    .filter(Boolean)
    .join(" · ")
}

/** Songs waiting behind the one that's generating, in the order they run. */
export function QueuePanel({ queue, queueEta, onRemove, onClear }: { queue: JobBrief[]; queueEta: number | null; onRemove: (id: string) => void; onClear: () => void }) {
  if (!queue.length) return null
  return (
    <div className="panel flex shrink-0 flex-col gap-2 px-4 pt-2.5 pb-3">
      <div className="flex items-baseline gap-3">
        <span className="label-caps">Up next</span>
        <span className="text-xs text-muted-foreground">
          {queue.length} waiting{queueEta != null && ` · all done in about ${formatTime(Math.ceil(queueEta))}`}
        </span>
        <button className="ml-auto text-xs text-muted-foreground hover:text-foreground" onClick={onClear} title="Take every waiting song off the queue (the one generating keeps going)">
          Clear queue
        </button>
      </div>
      <ol className="flex flex-col gap-1">
        {queue.map((j, i) => (
          <li key={j.id} className="flex items-center gap-3 rounded-md bg-white/[0.025] px-3 py-1.5 text-sm">
            <span className="w-4 shrink-0 text-right font-mono text-xs text-muted-foreground">{i + 1}</span>
            <span className="min-w-0 flex-1 truncate">
              <span className="font-medium">{j.label}</span>
              <span className="text-muted-foreground"> · {describe(j)}</span>
            </span>
            {j.estimate != null && (
              <span className="shrink-0 text-xs text-muted-foreground tabular-nums" title="Estimated from recent songs">
                ~{formatTime(Math.ceil(j.estimate))}
              </span>
            )}
            <button aria-label="Take off the queue" title="Take off the queue" onClick={() => onRemove(j.id)} className="shrink-0 rounded p-0.5 text-muted-foreground hover:bg-white/5 hover:text-foreground">
              <XIcon className="size-4" />
            </button>
          </li>
        ))}
      </ol>
    </div>
  )
}
