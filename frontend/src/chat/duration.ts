/** Whole-second label for streaming/think timers and finished durations. */
export function formatSeconds(ms: number): string {
  return `${Math.floor(Math.max(0, ms) / 1000)}s`
}
