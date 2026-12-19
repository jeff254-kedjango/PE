// Platform memos for one placement — the data behind the dismissible memo banners.
//
//   const { memos, dismiss, isLoading } = useMemos('workspace');
//
// Disabled while signed out (no 401 on an anonymous mount). Refetches every 5 minutes. `dismiss(id)` removes
// the memo from the cached list immediately (optimistic) and tells the server; on failure the list is
// restored and refetched, so the banner comes back rather than silently staying hidden.
import { useCallback } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useAuth } from '../context/AuthContext';
import { dismissMemo, listMemos, type Memo, type MemoPlacement } from '../api/memos';

export const MEMOS_REFETCH_MS = 5 * 60_000;
const EMPTY: Memo[] = [];

export const memosKey = (placement: MemoPlacement) => ['memos', placement] as const;

export function useMemos(placement: MemoPlacement): {
  memos: Memo[];
  dismiss: (id: string) => void;
  isLoading: boolean;
} {
  const { token, isAuthenticated } = useAuth();
  const qc = useQueryClient();
  const enabled = !!token && isAuthenticated;
  const key = memosKey(placement);

  const query = useQuery<Memo[], Error>({
    queryKey: key,
    queryFn: () => listMemos(token!, placement),
    enabled,
    staleTime: 60_000,
    refetchInterval: MEMOS_REFETCH_MS,
    retry: 1,
  });

  const mutation = useMutation<void, Error, string, { previous: [readonly unknown[], Memo[] | undefined][] }>({
    mutationFn: (id: string) => dismissMemo(token!, id),
    onMutate: async (id) => {
      // A memo is in exactly one placement, but drop it from every cached memo list to be safe.
      await qc.cancelQueries({ queryKey: ['memos'] });
      const previous = qc.getQueriesData<Memo[]>({ queryKey: ['memos'] });
      for (const [k, list] of previous) {
        if (list) qc.setQueryData<Memo[]>(k, list.filter((m) => m.id !== id));
      }
      return { previous };
    },
    onError: (_err, _id, ctx) => {
      for (const [k, list] of ctx?.previous ?? []) qc.setQueryData(k, list);
      qc.invalidateQueries({ queryKey: ['memos'] });
    },
  });

  const { mutate } = mutation;
  const dismiss = useCallback(
    (id: string) => {
      if (!enabled) return;
      mutate(id);
    },
    [enabled, mutate],
  );

  return {
    memos: enabled ? (query.data ?? EMPTY) : EMPTY,
    dismiss,
    isLoading: enabled && query.isLoading,
  };
}
