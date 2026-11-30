// The server's rule for an operator's one-line reason (portal/app/operator_text.py),
// read from the same file, so a dialog enables its button for exactly the text
// the server accepts.
import rule from "../../../app/operator_text.json";

const span = (s: string) =>
  s
    .split("-")
    .map((point) => `\\u{${point}}`)
    .join("-");
const chars = (...spans: string[][]) => spans.flat().map(span).join("");

const WHITESPACE = `[${chars(rule.whitespace)}]`;
const EDGES = new RegExp(`^${WHITESPACE}+|${WHITESPACE}+$`, "gu");
const REFUSED = new RegExp(`[${chars(rule.unheld, rule.bidi_controls, rule.tags, rule.line_breaking)}]`, "u");
const FLAG = new RegExp(rule.flag.map((s, i) => `[${span(s)}]${i === 1 ? "+" : ""}`).join(""), "gu");
const SHOWS_NOTHING = new RegExp(`^(?:[${chars(rule.whitespace, rule.blank)}]|\\p{Cf})*$`, "u");

export const REASON_MAX = rule.reason_max;

/** The length the server checks: characters, not UTF-16 units, once trimmed. */
export const reasonLength = (text: string) => [...text.replace(EDGES, "")].length;

/** The reason as the server keeps it, or null when the server refuses it. */
export function oneLineReason(text: string): string | null {
  const value = text.replace(EDGES, "");
  if (reasonLength(value) > REASON_MAX || REFUSED.test(value.replace(FLAG, "")) || SHOWS_NOTHING.test(value)) {
    return null;
  }
  return value;
}
