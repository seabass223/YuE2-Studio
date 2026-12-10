import { useCallback, useEffect, useRef, useState } from "react"

import { api, type LibrarySnapshot } from "@/lib/api"

/** Every song and folder. Refetched whenever the backend's library version moves (a song saved,
 *  renamed, moved, deleted, by this page or another) and when the window gets focus (songs deleted
 *  in Explorer). */
export function useLibrary(version: number | undefined, connected: boolean) {
  const [data, setData] = useState<LibrarySnapshot | null>(null)
  const latest = useRef(0)

  const refresh = useCallback(async () => {
    const call = ++latest.current
    try {
      const next = await api.library()
      if (call === latest.current) setData(next) // an older answer never overwrites a newer one
      return next
    } catch {
      return null
    }
  }, [])

  useEffect(() => {
    if (connected) void refresh()
  }, [connected, version, refresh])

  useEffect(() => {
    const onFocus = () => void refresh()
    window.addEventListener("focus", onFocus)
    return () => window.removeEventListener("focus", onFocus)
  }, [refresh])

  return { tracks: data?.tracks ?? [], folders: data?.folders ?? [], loaded: data !== null, refresh }
}
