import { useCallback, useEffect, useRef } from "react";

/** A card counts as viewed once at least this share of it is on screen ... */
const VISIBLE_RATIO = 0.6;
/** ... for this long (ms). Scrolling past does not count. */
export const VIEW_DWELL_MS = 1500;

/**
 * Reports ids whose element stayed visible for `VIEW_DWELL_MS` (EXAMCRAFT-49).
 *
 * Returns a ref callback factory: `ref={track(id)}`. Without
 * `IntersectionObserver` nothing is reported, so the selection stays locked
 * rather than silently counting unseen cards as viewed.
 */
export function useViewedTracker(
  onViewed: (id: number) => void,
  isViewed: (id: number) => boolean,
): (id: number) => (el: HTMLElement | null) => void {
  const observer = useRef<IntersectionObserver | null>(null);
  const idByElement = useRef(new Map<Element, number>());
  const timers = useRef(new Map<number, ReturnType<typeof setTimeout>>());
  const onViewedRef = useRef(onViewed);
  const isViewedRef = useRef(isViewed);
  onViewedRef.current = onViewed;
  isViewedRef.current = isViewed;

  const ensureObserver = useCallback((): IntersectionObserver | null => {
    if (observer.current) return observer.current;
    if (typeof IntersectionObserver === "undefined") return null;
    observer.current = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          const id = idByElement.current.get(entry.target);
          if (id === undefined) continue;
          const visible =
            entry.isIntersecting && entry.intersectionRatio >= VISIBLE_RATIO;
          const running = timers.current.get(id);
          if (visible && !running && !isViewedRef.current(id)) {
            timers.current.set(
              id,
              setTimeout(() => {
                timers.current.delete(id);
                onViewedRef.current(id);
              }, VIEW_DWELL_MS),
            );
          } else if (!visible && running) {
            clearTimeout(running);
            timers.current.delete(id);
          }
        }
      },
      { threshold: [0, VISIBLE_RATIO, 1] },
    );
    return observer.current;
  }, []);

  useEffect(
    () => () => {
      observer.current?.disconnect();
      observer.current = null;
      timers.current.forEach(clearTimeout);
      timers.current.clear();
      idByElement.current.clear();
    },
    [],
  );

  // One stable ref callback per id: a new function each render would make React
  // detach and re-attach the element and restart the dwell timer on every render.
  const refCache = useRef(new Map<number, (el: HTMLElement | null) => void>());

  return useCallback(
    (id: number) => {
      const cached = refCache.current.get(id);
      if (cached) return cached;
      const callback = (el: HTMLElement | null) => {
        const obs = ensureObserver();
        if (!obs) return;
        if (el) {
          idByElement.current.set(el, id);
          obs.observe(el);
          return;
        }
        for (const [known, knownId] of idByElement.current) {
          if (knownId === id) {
            obs.unobserve(known);
            idByElement.current.delete(known);
          }
        }
        const running = timers.current.get(id);
        if (running) {
          clearTimeout(running);
          timers.current.delete(id);
        }
      };
      refCache.current.set(id, callback);
      return callback;
    },
    [ensureObserver],
  );
}
