// Queries for the owner's building-condition and BIM screen (api/propertyCondition.ts). No automatic
// retry: a refusal (403, 409, 503) is an answer to show, and the screen offers its own "Try again".
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useCallback } from 'react';
import {
  getBim, getBimProfile, getCondition,
  type BimProfileResponse, type BimResponse, type ConditionApiError, type ConditionResponse,
} from '../api/propertyCondition';

export const conditionKey = (propertyId: string) => ['property-condition', propertyId] as const;
export const bimKey = (propertyId: string) => ['property-bim', propertyId] as const;
export const bimProfileKey = (propertyId: string) => ['property-bim-profile', propertyId] as const;

export const usePropertyCondition = (token: string, propertyId: string) =>
  useQuery<ConditionResponse, ConditionApiError>({
    queryKey: conditionKey(propertyId),
    queryFn: () => getCondition(token, propertyId),
    retry: false,
    staleTime: 0,
  });

export const usePropertyBim = (token: string, propertyId: string) =>
  useQuery<BimResponse, ConditionApiError>({
    queryKey: bimKey(propertyId),
    queryFn: () => getBim(token, propertyId),
    retry: false,
    staleTime: 0,
  });

export const useBimProfile = (token: string, propertyId: string, enabled: boolean) =>
  useQuery<BimProfileResponse, ConditionApiError>({
    queryKey: bimProfileKey(propertyId),
    queryFn: () => getBimProfile(token, propertyId),
    retry: false,
    enabled,
  });

/** Re-read the condition records and the BIM submissions after a change. */
export function useRefreshCondition(propertyId: string) {
  const queryClient = useQueryClient();
  return useCallback(
    () => Promise.all([
      queryClient.invalidateQueries({ queryKey: conditionKey(propertyId) }),
      queryClient.invalidateQueries({ queryKey: bimKey(propertyId) }),
    ]),
    [queryClient, propertyId],
  );
}
