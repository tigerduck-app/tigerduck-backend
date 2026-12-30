// App version strings: "4.1.0", "4.1.0-fdroid". The F-Droid suffix sorts after the Play build of the same version.

export function compareVersions(a: string, b: string): number {
  const x = a.split(/[.-]/);
  const y = b.split(/[.-]/);
  for (let i = 0; i < Math.max(x.length, y.length); i++) {
    const d = (Number(x[i]) || 0) - (Number(y[i]) || 0);
    if (d) return d;
  }
  return a.localeCompare(b);
}

/** "4.1.0-fdroid" -> "4.1.0 F-Droid" */
export const versionLabel = (v: string) => v.replace(/-fdroid$/, " F-Droid");

/** "4.1.0-fdroid" -> "4.1.0": the number the backend compares (`parse_app_version`); null for none. */
export const versionNumber = (v: string) => /^[0-9]+(\.[0-9]+)*/.exec(v.trim())?.[0] ?? null;

export type AppFamily = "apple" | "android";

/** The app a platform runs: Android phones and Wear OS run the Android app, everything else the Apple app. */
export const familyOf = (platform: string): AppFamily => (platform === "android" || platform === "wearos" ? "android" : "apple");
