// See components/ui/MediaUnavailable.tsx — the state this hook leads to.
import { useCallback, useState } from 'react';

/**
 * Whether loading `src` failed, and the `onError` handler that records it. The failure belongs to
 * that one URL: a different `src` starts clean (so a carousel's next slide is tried on its own).
 */
export function useMediaFailure(src: string | undefined): [boolean, () => void] {
  const [failedSrc, setFailedSrc] = useState<string | undefined>(undefined);
  const onError = useCallback(() => setFailedSrc(src), [src]);
  return [src !== undefined && failedSrc === src, onError];
}
