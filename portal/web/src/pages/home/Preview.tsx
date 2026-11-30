// What one phone shows at a chosen moment, from the rules as they stand.

import { useId, useState } from "react";
import { Ellipsis, Shuffle } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Panel, fieldClass } from "@/components/page";
import { cn } from "@/lib/cn";
import { FAMILY, taipeiNow, timeText, versionsOf } from "./format";
import { resolve, type Lang } from "./greeting";
import type { AppFamily, AppHome } from "./types";

const LANGS: [Lang, string][] = [
  ["zh", "Chinese"],
  ["en", "English"],
  ["other", "Other"],
];

export function Preview({ home }: { home: AppHome }) {
  const id = useId();
  const now = taipeiNow();
  const [date, setDate] = useState(now.date);
  const [time, setTime] = useState(now.time);
  const [family, setFamily] = useState<AppFamily>("apple");
  const [version, setVersion] = useState(() => versionsOf(home.versions, "apple")[0]?.app_version ?? home.floors.apple);
  const [lang, setLang] = useState<Lang>("zh");
  const [device, setDevice] = useState(1);
  const options = versionsOf(home.versions, family);
  const floor = home.floors[family];
  const out = resolve(home.greetings, { date, time }, { family, version }, lang, floor, `device-${device}`);
  const source =
    out.kind === "rule"
      ? out.chances.length > 1
        ? `Drawn from ${out.chances.length} rules, kept for this device today`
        : "The only matching rule"
      : out.reason === "too_old"
        ? `Built-in greeting · ${FAMILY[family]} ${version} is older than ${floor}`
        : out.reason === "language"
          ? "Built-in greeting, in the device's language"
          : "Built-in greeting · no rule matches";

  return (
    <Panel title="Preview" className="@5xl/app:sticky @5xl/app:top-20">
      <div className="flex flex-col gap-4 px-6 py-5 phone:px-4">
        <div className="grid grid-cols-2 gap-3">
          <label className="flex flex-col gap-1.5 text-[13px] font-medium">
            Date
            <input type="date" value={date} onChange={(e) => e.target.value && setDate(e.target.value)} className={cn(fieldClass, "font-normal tabular-nums")} />
          </label>
          <label className="flex flex-col gap-1.5 text-[13px] font-medium">
            Time
            <input type="time" value={time} onChange={(e) => e.target.value && setTime(e.target.value)} className={cn(fieldClass, "font-normal tabular-nums")} />
          </label>
          <label className="flex flex-col gap-1.5 text-[13px] font-medium">
            App
            <select
              value={family}
              onChange={(e) => {
                const next = e.target.value as AppFamily;
                setFamily(next);
                setVersion(versionsOf(home.versions, next)[0]?.app_version ?? home.floors[next]);
              }}
              className={cn(fieldClass, "font-normal")}
            >
              <option value="apple">Apple</option>
              <option value="android">Android</option>
            </select>
          </label>
          <label className="flex flex-col gap-1.5 text-[13px] font-medium">
            Version
            <select value={version} onChange={(e) => setVersion(e.target.value)} className={cn(fieldClass, "font-normal tabular-nums")}>
              {options.map((v) => (
                <option key={v.app_version} value={v.app_version}>
                  {v.app_version}
                </option>
              ))}
            </select>
          </label>
        </div>
        <fieldset>
          <legend className="mb-1.5 text-[13px] font-medium">Language</legend>
          <div className="flex gap-1 rounded-[10px] bg-soft p-1">
            {LANGS.map(([value, label]) => (
              <button
                key={value}
                type="button"
                aria-pressed={lang === value}
                onClick={() => setLang(value)}
                className={cn(
                  "min-h-[30px] flex-1 rounded-[7px] px-3 text-[13px]",
                  lang === value ? "bg-surface font-semibold text-ink shadow-[0_1px_2px_rgba(20,22,26,0.12)]" : "text-ink-2",
                )}
              >
                {label}
              </button>
            ))}
          </div>
        </fieldset>

        <figure aria-labelledby={`${id}-cap`} className="flex flex-col gap-2 rounded-[18px] border border-line bg-ground p-4">
          <div className="flex items-center gap-3">
            <output aria-live="polite" lang={lang === "zh" ? "zh-Hant" : "en"} className="min-w-0 flex-1 text-[26px] leading-tight font-bold tracking-[-0.01em] break-words">
              {out.text}
            </output>
            <span aria-hidden="true" className="flex shrink-0 items-center gap-3 text-ink-3">
              <span className="size-2 rounded-full bg-dot-ok" />
              <Ellipsis className="size-5" />
            </span>
          </div>
          <figcaption id={`${id}-cap`} className="text-xs text-ink-3">
            {source}
          </figcaption>
        </figure>

        {out.chances.length > 0 && (
          <div className="flex flex-col gap-2">
            <div className="flex items-center justify-between gap-2">
              <h3 className="text-[13px] font-semibold">Matching rules</h3>
              {out.kind === "rule" && out.chances.length > 1 && (
                <Button variant="quiet" size="sm" onClick={() => setDevice((d) => d + 1)}>
                  <Shuffle />
                  Another device
                </Button>
              )}
            </div>
            <ul className="flex flex-col gap-2">
              {out.chances.map(({ rule, share }) => {
                const shown = out.kind === "rule" && out.rule.id === rule.id;
                return (
                  <li key={rule.id} className="flex flex-col gap-1">
                    <div className="flex items-center gap-2 text-[13px]">
                      <span lang="zh-Hant" className={cn("min-w-0 flex-1 truncate", shown && "font-semibold")}>
                        {rule.text_zh}
                        <span className="font-normal text-ink-3"> · {timeText(rule)}</span>
                      </span>
                      {shown && <span className="shrink-0 text-xs font-semibold text-badge-success-fg">Shown</span>}
                      <span className="w-10 shrink-0 text-right tabular-nums">{Math.round(share * 100)}%</span>
                    </div>
                    <div aria-hidden="true" className="h-1.5 rounded-full bg-divider">
                      <div className={cn("h-1.5 rounded-full", shown ? "bg-chart-1" : "bg-field")} style={{ width: `${share * 100}%` }} />
                    </div>
                  </li>
                );
              })}
            </ul>
          </div>
        )}
        <p className="text-xs text-ink-3">Apps fetch the rules once a day and fall back to the built-in greeting after 7 days offline.</p>
      </div>
    </Panel>
  );
}
