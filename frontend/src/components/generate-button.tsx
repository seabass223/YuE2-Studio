import { ChevronDownIcon, Loader2Icon } from "lucide-react"

import { SparkIcon } from "@/components/logo"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"

const TAKES = [1, 2, 3, 4, 6, 8]

/** Generate, plus how many takes one click queues. While a song runs it adds to the queue; stopping a
 *  song is the Stop button on its progress, so this button never cancels anything. */
export function GenerateButton({
  takes,
  onTakes,
  draft,
  queueing,
  submitting,
  disabled,
  title,
  onGenerate,
}: {
  takes: number
  onTakes: (n: number) => void
  draft: boolean
  /** A song is running or waiting: this one joins the queue. */
  queueing: boolean
  submitting: boolean
  disabled: boolean
  title: string
  onGenerate: () => void
}) {
  const sub = [takes > 1 && `${takes} takes`, draft && "draft"].filter(Boolean).join(" · ")
  return (
    <div className="flex h-[74px] w-full">
      <Button className="h-full min-w-0 flex-1 overflow-hidden rounded-r-none text-[19px] font-medium tracking-[0.06em]" disabled={disabled} onClick={onGenerate} title={title}>
        {submitting ? <Loader2Icon className="size-7 animate-spin" /> : <SparkIcon className="size-7" />}
        <span className="flex flex-col items-center leading-tight">
          {/* While a song runs, a click joins the queue. */}
          {queueing ? "QUEUE" : "GENERATE"}
          {sub && <span className="text-[10px] font-medium tracking-[0.08em] uppercase opacity-85">{sub}</span>}
        </span>
      </Button>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button className="h-full w-11 rounded-l-none border-l border-l-[#1b5a87] px-0" aria-label="Takes per Generate" title="How many songs one Generate queues">
            <span className="flex flex-col items-center gap-0.5 leading-none">
              <span className="text-[15px] font-semibold tabular-nums">{takes}×</span>
              <ChevronDownIcon className="size-3.5" />
            </span>
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-56">
          <DropdownMenuLabel>Takes per Generate</DropdownMenuLabel>
          <DropdownMenuRadioGroup value={String(takes)} onValueChange={(v) => onTakes(Number(v))}>
            {TAKES.map((n) => (
              <DropdownMenuRadioItem key={n} value={String(n)}>
                {n === 1 ? "1 take" : `${n} takes`}
              </DropdownMenuRadioItem>
            ))}
          </DropdownMenuRadioGroup>
          <DropdownMenuSeparator />
          <p className="px-1.5 py-1 text-xs leading-relaxed text-muted-foreground">
            Each take is its own song, generated one after another. With Seed on Random each gets a new seed; a locked seed counts up (seed, seed+1, …).
          </p>
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  )
}
