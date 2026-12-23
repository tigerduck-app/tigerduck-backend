// Settings kept in this browser. Where storage is refused (a private window), a read finds
// nothing and a write is dropped, so the setting lasts for the page.

type Area = "localStorage" | "sessionStorage";

export function readStored(key: string, area: Area = "localStorage"): string | null {
  try {
    return window[area].getItem(key);
  } catch {
    return null;
  }
}

/** Null forgets the setting. */
export function writeStored(key: string, value: string | null, area: Area = "localStorage"): void {
  try {
    if (value === null) window[area].removeItem(key);
    else window[area].setItem(key, value);
  } catch {
    // Refused.
  }
}
