import { useCallback, useEffect, useState } from "react"

/** How a finished song is announced while the studio isn't the window in front. */
export interface NotifySettings {
  /** A Windows notification. */
  desktop: boolean
  /** A short two-note chime. */
  chime: boolean
}

const KEY = "yue2-notify"
const DEFAULTS: NotifySettings = { desktop: true, chime: true }
const listeners = new Set<(s: NotifySettings) => void>()

export function loadNotifySettings(): NotifySettings {
  try {
    return { ...DEFAULTS, ...JSON.parse(localStorage.getItem(KEY) ?? "{}") }
  } catch {
    return DEFAULTS
  }
}

export function useNotifySettings() {
  const [settings, setSettings] = useState(loadNotifySettings)
  useEffect(() => {
    listeners.add(setSettings)
    return () => {
      listeners.delete(setSettings)
    }
  }, [])
  const update = useCallback((patch: Partial<NotifySettings>) => {
    const next = { ...loadNotifySettings(), ...patch }
    localStorage.setItem(KEY, JSON.stringify(next))
    listeners.forEach((l) => l(next))
    if (patch.desktop) void askPermission()
  }, [])
  return [settings, update] as const
}

export function notificationPermission(): NotificationPermission | "unsupported" {
  return "Notification" in window ? Notification.permission : "unsupported"
}

/** Asks once, from a click (browsers only show the prompt for a user gesture). */
export async function askPermission() {
  if ("Notification" in window && Notification.permission === "default") {
    try {
      await Notification.requestPermission()
    } catch {
      /* the window can't ask */
    }
  }
}

/** The studio is the window in front: a toast is enough. */
export const inFront = () => document.visibilityState === "visible" && document.hasFocus()

let audioContext: AudioContext | null = null

export function chime(sad = false) {
  try {
    audioContext ??= new AudioContext()
    const ctx = audioContext
    void ctx.resume()
    const notes = sad ? [659.25, 493.88] : [659.25, 987.77] // E5 then B5 (or B4 when something failed)
    notes.forEach((freq, i) => {
      const start = ctx.currentTime + 0.02 + i * 0.16
      const osc = ctx.createOscillator()
      const gain = ctx.createGain()
      osc.type = "sine"
      osc.frequency.value = freq
      gain.gain.setValueAtTime(0, start)
      gain.gain.linearRampToValueAtTime(0.16, start + 0.012)
      gain.gain.exponentialRampToValueAtTime(0.0001, start + 0.55)
      osc.connect(gain).connect(ctx.destination)
      osc.start(start)
      osc.stop(start + 0.6)
    })
  } catch {
    /* no audio output */
  }
}

/** Announces a finished job when the studio isn't in front; clicking the notification brings it back. */
export function announce(title: string, body: string, { failed = false, onClick }: { failed?: boolean; onClick?: () => void } = {}) {
  if (inFront()) return
  const settings = loadNotifySettings()
  if (settings.chime) chime(failed)
  if (settings.desktop && notificationPermission() === "granted") {
    try {
      const n = new Notification(title, { body, icon: "/icon-192.png", silent: settings.chime, tag: "yue2-song" })
      n.onclick = () => {
        window.focus()
        n.close()
        onClick?.()
      }
    } catch {
      /* notifications unavailable in this window */
    }
  }
}
