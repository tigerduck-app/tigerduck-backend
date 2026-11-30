// Which redesigned pages production shows. Each turns on in the pull request
// that adds the backend it needs (docs/portal/MOCK-SPEC.md); until then production keeps
// the page it replaces, or hides it. Mock mode shows every page.

export const MOCK = import.meta.env.MODE === "mock";

const READY = {
  overview: false,
  review: false,
  students: false,
  devices: false,
  versions: false,
  pushOutcomes: false,
  changeSources: false,
  phase2: false,
} as const;

export type Feature = keyof typeof READY;

export const live = (feature: Feature): boolean => MOCK || READY[feature];
