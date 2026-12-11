import { useCallback, useEffect, useRef, useState } from 'react';

/**
 * Drives the one-shot "confirmed" feedback of the interaction system
 * (styles/interactions.css → [data-feedback="success"]).
 *
 * Call `confirm()` only once the app KNOWS the action succeeded — in a mutation's onSuccess,
 * after an awaited request resolves, or for a purely local toggle at the moment local state
 * changes. It must never be called optimistically on the gesture for a server-backed action:
 * a pop that plays and is then followed by an error tells the user the opposite of the truth.
 *
 * Spread `feedbackProps` on the control. The attribute is removed again after `durationMs`, so
 * the animation can replay on the next confirmation; under prefers-reduced-motion the CSS plays
 * no movement and the state is carried by the control's colour / icon / aria-pressed instead.
 */
const FEEDBACK_MS = 600;

export interface SuccessFeedback {
  /** True while the feedback window is open. */
  active: boolean;
  /** Open the feedback window. Call after confirmation. */
  confirm: () => void;
  /** Spread on the control: `data-feedback="success"` while active, nothing otherwise. */
  feedbackProps: { 'data-feedback'?: 'success' };
}

export default function useSuccessFeedback(durationMs: number = FEEDBACK_MS): SuccessFeedback {
  const [active, setActive] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const clear = useCallback(() => {
    if (timer.current !== null) {
      clearTimeout(timer.current);
      timer.current = null;
    }
  }, []);

  const confirm = useCallback(() => {
    clear();
    setActive(true);
    timer.current = setTimeout(() => {
      setActive(false);
      timer.current = null;
    }, durationMs);
  }, [clear, durationMs]);

  useEffect(() => clear, [clear]); // never setState on an unmounted control

  return { active, confirm, feedbackProps: active ? { 'data-feedback': 'success' } : {} };
}
