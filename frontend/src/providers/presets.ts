import { useEffect, useRef } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { App as AntdApp } from "antd";
import { apiClient, unwrap } from "./client";
import type { components } from "../types/openapi";

type PresetDeployRequest = components["schemas"]["PresetDeployRequest"];

function errorDetail(err: unknown): string {
  return (err as { detail?: string })?.detail ?? "Request failed";
}

export function usePresets() {
  return useQuery({
    queryKey: ["presets"],
    queryFn: async () => unwrap(await apiClient.GET("/api/presets")),
  });
}

type DownloadJob = { status: string };

export function usePresetDownloadJobs() {
  const qc = useQueryClient();
  const wasActive = useRef(false);
  const query = useQuery({
    queryKey: ["preset-download-jobs"],
    queryFn: async () => unwrap(await apiClient.GET("/api/presets/download-jobs")),
    refetchInterval: (query) => {
      const jobs = query.state.data as DownloadJob[] | undefined;
      const active = jobs?.some((j) => j.status === "pending" || j.status === "downloading" || j.status === "converting");
      return active ? 3000 : false;
    },
  });

  // Same reasoning as useDownloadJobs in providers/isos.ts: usePresets
  // has no reason to poll on its own, so nothing else refetches the
  // "cached" flag once a download finishes without this.
  useEffect(() => {
    const jobs = query.data as DownloadJob[] | undefined;
    const active =
      jobs?.some((j) => j.status === "pending" || j.status === "downloading" || j.status === "converting") ?? false;
    if (wasActive.current && !active) {
      qc.invalidateQueries({ queryKey: ["presets"] });
    }
    wasActive.current = active;
  }, [query.data, qc]);

  return query;
}

export function usePresetMutations() {
  const qc = useQueryClient();
  const { message } = AntdApp.useApp();
  const onError = (err: unknown) => message.error(errorDetail(err));

  const startDownload = useMutation({
    mutationFn: async (presetId: string) =>
      unwrap(await apiClient.POST("/api/presets/{preset_id}/download", { params: { path: { preset_id: presetId } } })),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["preset-download-jobs"] }),
    onError,
  });

  const deploy = useMutation({
    mutationFn: async ({ presetId, payload }: { presetId: string; payload: PresetDeployRequest }) =>
      unwrap(
        await apiClient.POST("/api/presets/{preset_id}/deploy", {
          params: { path: { preset_id: presetId } },
          body: payload,
        }),
      ),
    onError,
  });

  const sync = useMutation({
    mutationFn: async () => unwrap(await apiClient.POST("/api/presets/sync")),
    // The route already returns the refreshed catalog, so just replace
    // the cached list directly rather than invalidating + refetching.
    onSuccess: (data) => qc.setQueryData(["presets"], data),
    onError,
  });

  const purge = useMutation({
    mutationFn: async (presetId: string) =>
      unwrap(
        await apiClient.DELETE("/api/presets/{preset_id}/cache", {
          params: { path: { preset_id: presetId } },
        }),
      ),
    // Patch just the one entry rather than refetching the whole catalog.
    onSuccess: (updated) =>
      qc.setQueryData(
        ["presets"],
        (old: Array<{ id: string }> | undefined) =>
          old?.map((p) => (p.id === updated.id ? updated : p)),
      ),
    onError,
  });

  return { startDownload, deploy, sync, purge };
}
