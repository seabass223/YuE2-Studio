import { useState } from "react"

import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"

export interface PromptRequest {
  title: string
  description?: string
  value: string
  placeholder?: string
  confirm: string
  /** An empty value is fine (clearing a song's tags). */
  allowEmpty?: boolean
  /** Throws to keep the dialog open (the error is shown). */
  onSubmit(value: string): Promise<void> | void
}

/** One text field: renaming a song or a folder, naming a new folder. */
export function PromptDialog({ request, onClose }: { request: PromptRequest | null; onClose: () => void }) {
  return (
    <Dialog open={request !== null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="panel sm:max-w-md">
        {/* Keyed, so each request starts from its own value. */}
        {request && <PromptBody key={`${request.title}:${request.value}`} request={request} onClose={onClose} />}
      </DialogContent>
    </Dialog>
  )
}

function PromptBody({ request, onClose }: { request: PromptRequest; onClose: () => void }) {
  const [value, setValue] = useState(request.value)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const submit = async () => {
    if ((!value.trim() && !request.allowEmpty) || busy) return
    setBusy(true)
    try {
      await request.onSubmit(value.trim())
      onClose()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <>
      <DialogHeader>
        <DialogTitle>{request.title}</DialogTitle>
        {request.description && <DialogDescription>{request.description}</DialogDescription>}
      </DialogHeader>
      <Input
        autoFocus
        className="bg-panel"
        value={value}
        placeholder={request.placeholder}
        onChange={(e) => {
          setValue(e.target.value)
          setError(null)
        }}
        onFocus={(e) => e.target.select()}
        onKeyDown={(e) => e.key === "Enter" && void submit()}
      />
      {error && <p className="text-sm text-destructive">{error}</p>}
      <DialogFooter>
        <Button variant="ghost" onClick={onClose}>
          Cancel
        </Button>
        <Button onClick={submit} disabled={(!value.trim() && !request.allowEmpty) || busy}>
          {request.confirm}
        </Button>
      </DialogFooter>
    </>
  )
}

export interface FolderDeletion {
  path: string
  songs: number
  onConfirm(songs: "keep" | "recycle"): Promise<void>
}

/** Deleting a folder that has songs: keep them (they move up a level) or send them to the Recycle Bin. */
export function DeleteFolderDialog({ request, onClose }: { request: FolderDeletion | null; onClose: () => void }) {
  const parent = request?.path.includes("/") ? request.path.slice(0, request.path.lastIndexOf("/")) : null
  const go = async (songs: "keep" | "recycle") => {
    await request?.onConfirm(songs)
    onClose()
  }
  return (
    <Dialog open={request !== null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="panel sm:max-w-md">
        <DialogHeader>
          <DialogTitle>Delete the folder {request?.path.split("/").pop()}?</DialogTitle>
          <DialogDescription>
            {request?.songs
              ? `It holds ${request.songs} ${request.songs === 1 ? "song" : "songs"} (subfolders included). Keep them in ${parent ?? "Unfiled"}, or send them to the Recycle Bin?`
              : "It's empty."}
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          {request?.songs ? (
            <>
              <Button variant="secondary" className="text-destructive" onClick={() => void go("recycle")}>
                Delete the songs too
              </Button>
              <Button onClick={() => void go("keep")}>Keep the songs</Button>
            </>
          ) : (
            <Button onClick={() => void go("keep")}>Delete folder</Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
