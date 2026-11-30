// The chart palette in its fixed order, the same in both themes.
export const CHART = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"];

/** The color of an "Other" bucket. */
export const CHART_OTHER = "#9aa0a8";

/** Each platform's color, as the Device lists page colors its device classes. */
export const PLATFORM_COLOR: Record<string, string> = {
  ios: CHART[0],
  ipados: CHART[2],
  macos: CHART[6],
  watchos: CHART[1],
  android: CHART[3],
  wearos: CHART[4],
};
