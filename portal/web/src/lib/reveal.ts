// Student ids and names stay dotted out until the eye reveals them. One state for
// the whole tab, so every eye agrees and a page change keeps it; it locks again
// after REVEAL_IDLE_MS without interaction, or on the eye. A reload of the tab
// within that time keeps it for what is left. Client side only: the server sends the ids either way.

import { useSyncExternalStore } from "react";
import { readStored, writeStored } from "./storage";

export const REVEAL_IDLE_MS = 60_000;

const STORAGE_KEY = "tigerduck.portal.reveal-until";
const EVENTS = ["pointermove", "pointerdown", "keydown", "wheel", "scroll", "touchstart"] as const;
// Pointer moves come many times a second; re-arming at most twice a second keeps re-renders rare.
const REARM_EVERY_MS = 500;
const OPTIONS = { capture: true, passive: true } as const;

let deadline = 0;
let timer: ReturnType<typeof setTimeout> | undefined;
const listeners = new Set<() => void>();
const emit = () => listeners.forEach((l) => l());

function onActivity() {
  // A timer can fire late in a hidden tab; time there counts as idle.
  if (Date.now() >= deadline) lock();
  else if (deadline - Date.now() < REVEAL_IDLE_MS - REARM_EVERY_MS) arm();
}

function onVisibility() {
  if (document.visibilityState === "visible" && Date.now() >= deadline) lock();
}

function arm(until = Date.now() + REVEAL_IDLE_MS) {
  if (!deadline) {
    EVENTS.forEach((e) => window.addEventListener(e, onActivity, OPTIONS));
    document.addEventListener("visibilitychange", onVisibility);
  }
  deadline = until;
  writeStored(STORAGE_KEY, String(deadline), "sessionStorage");
  clearTimeout(timer);
  timer = setTimeout(lock, until - Date.now());
  emit();
}

function lock() {
  deadline = 0;
  writeStored(STORAGE_KEY, null, "sessionStorage");
  clearTimeout(timer);
  EVENTS.forEach((e) => window.removeEventListener(e, onActivity, OPTIONS));
  document.removeEventListener("visibilitychange", onVisibility);
  emit();
}

const kept = Number(readStored(STORAGE_KEY, "sessionStorage"));
if (kept > Date.now()) arm(kept);

export const toggleReveal = () => (deadline ? lock() : arm());

const subscribe = (l: () => void) => {
  listeners.add(l);
  return () => listeners.delete(l);
};

/** When the reveal locks (epoch ms), or 0 while locked. */
export const useRevealDeadline = () => useSyncExternalStore(subscribe, () => deadline);

export const useReveal = () => useRevealDeadline() !== 0;
