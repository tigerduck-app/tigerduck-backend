// An app icon's preview, light or dark with the portal's theme. scripts/render_app_icons.py
// copies the files from swift/AppIcons/Previews.xcassets; most icons have no dark one.

import { ImageOff } from "lucide-react";

const FILES = import.meta.glob<string>("../assets/app-icons/*.png", { eager: true, import: "default" });
const fileOf = (name: string) => FILES[`../assets/app-icons/${name}.png`];

export function AppIcon({ name, size }: { name: string; size: number }) {
  const light = fileOf(name);
  const dark = fileOf(`${name}-dark`) ?? light;
  const radius = Math.round(size * 0.225);
  if (!light) {
    return (
      <span aria-hidden="true" style={{ width: size, height: size, borderRadius: radius }} className="flex shrink-0 items-center justify-center bg-soft text-ink-3">
        <ImageOff className="size-1/2" />
      </span>
    );
  }
  return (
    <>
      <img src={light} alt="" width={size} height={size} style={{ borderRadius: radius }} className="shrink-0 dark:hidden" />
      <img src={dark} alt="" width={size} height={size} style={{ borderRadius: radius }} className="hidden shrink-0 dark:block" />
    </>
  );
}
