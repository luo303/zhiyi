type ThrottleOptions = {
  now?: () => number
  setTimer?: (fn: () => void, ms: number) => unknown
  clearTimer?: (handle: unknown) => void
}

/**
 * Leading + trailing throttle: always emits the first item immediately, at most
 * one item per `intervalMs` during bursts, and never starves on frequent input.
 */
export function createTextThrottle(
  intervalMs: number,
  options: ThrottleOptions,
  emit: (value: string) => void,
) {
  const now = options.now ?? (() => performance.now())
  const setTimer = options.setTimer ?? ((fn: () => void, ms: number) => setTimeout(fn, ms))
  const clearTimer = options.clearTimer ?? ((h: unknown) => clearTimeout(h as ReturnType<typeof setTimeout>))

  let lastAt = -Infinity
  let pending = ''
  let timer: unknown = null

  function clearPendingTimer() {
    if (timer !== null) {
      clearTimer(timer)
      timer = null
    }
  }

  return {
    push(value: string) {
      const current = now()
      const remaining = intervalMs - (current - lastAt)
      if (remaining <= 0) {
        clearPendingTimer()
        lastAt = current
        emit(value)
        return
      }
      pending = value
      if (timer === null) {
        timer = setTimer(() => {
          timer = null
          lastAt = now()
          emit(pending)
        }, remaining)
      }
    },
    flush(value: string) {
      clearPendingTimer()
      lastAt = now()
      emit(value)
    },
    cancel() {
      clearPendingTimer()
    },
  }
}
