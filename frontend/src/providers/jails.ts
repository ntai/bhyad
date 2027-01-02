import { useEffect, useRef } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { App as AntdApp } from "antd";
import { apiClient, unwrap } from "./client";
import { VM_POLL_INTERVAL_MS } from "./constants";
import type { components } from "../types/openapi";

type JailCreate = components["schemas"]["JailCreate"];
type JailUpdate = components["schemas"]["JailUpdate"];

function errorDetail(err: unknown): string {
  return (err as { detail?: string })?.detail ?? "Request failed";
}

export function useJails() {
  return useQuery({
    queryKey: ["jails"],
    queryFn: async () => unwrap(await apiClient.GET("/api/jails")),
    refetchInterval: VM_POLL_INTERVAL_MS,
  });
}

export function useJail(name: string) {
  return useQuery({
    queryKey: ["jails", name],
    queryFn: async () =>
      unwrap(await apiClient.GET("/api/jails/{name}", { params: { path: { name } } })),
    refetchInterval: VM_POLL_INTERVAL_MS,
  });
}

export function useJailReleases() {
  return useQuery({
    queryKey: ["jail-releases"],
    queryFn: async () => unwrap(await apiClient.GET("/api/jail-releases")),
  });
}

type DownloadJob = { status: string };

const JOB_ACTIVE = (j: DownloadJob) => j.status === "pending" || j.status === "downloading";

export function useJailReleaseDownloadJobs() {
  const qc = useQueryClient();
  const wasActive = useRef(false);
  const query = useQuery({
    queryKey: ["jail-release-download-jobs"],
    queryFn: async () => unwrap(await apiClient.GET("/api/jail-releases/download-jobs")),
    refetchInterval: (query) => {
      const jobs = query.state.data as DownloadJob[] | undefined;
      return jobs?.some(JOB_ACTIVE) ? 3000 : false;
    },
  });

  // Same reasoning as providers/presets.ts's usePresetDownloadJobs:
  // useJailReleases has no reason to poll on its own, so nothing else
  // refetches the "cached" flag once a download finishes without this.
  useEffect(() => {
    const jobs = query.data as DownloadJob[] | undefined;
    const active = jobs?.some(JOB_ACTIVE) ?? false;
    if (wasActive.current && !active) {
      qc.invalidateQueries({ queryKey: ["jail-releases"] });
    }
    wasActive.current = active;
  }, [query.data, qc]);

  return query;
}

export function useJailMutations() {
  const qc = useQueryClient();
  const { message } = AntdApp.useApp();
  const onError = (err: unknown) => message.error(errorDetail(err));
  const invalidate = () => qc.invalidateQueries({ queryKey: ["jails"] });

  const create = useMutation({
    mutationFn: async (payload: JailCreate) =>
      unwrap(await apiClient.POST("/api/jails", { body: payload })),
    onSuccess: invalidate,
    onError,
  });

  const update = useMutation({
    mutationFn: async ({ name, payload }: { name: string; payload: JailUpdate }) =>
      unwrap(await apiClient.PATCH("/api/jails/{name}", { params: { path: { name } }, body: payload })),
    onSuccess: invalidate,
    onError,
  });

  const start = useMutation({
    mutationFn: async (name: string) =>
      unwrap(await apiClient.POST("/api/jails/{name}/start", { params: { path: { name } } })),
    onSuccess: invalidate,
    onError,
  });

  const stop = useMutation({
    mutationFn: async (name: string) =>
      unwrap(await apiClient.POST("/api/jails/{name}/stop", { params: { path: { name } } })),
    onSuccess: invalidate,
    onError,
  });

  const destroy = useMutation({
    mutationFn: async (name: string) =>
      unwrap(await apiClient.DELETE("/api/jails/{name}", { params: { path: { name } } })),
    onSuccess: invalidate,
    onError,
  });

  const downloadRelease = useMutation({
    mutationFn: async (release: string) =>
      unwrap(
        await apiClient.POST("/api/jail-releases/{release}/download", {
          params: { path: { release } },
        }),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["jail-release-download-jobs"] }),
    onError,
  });

  const purgeRelease = useMutation({
    mutationFn: async (release: string) =>
      unwrap(
        await apiClient.DELETE("/api/jail-releases/{release}/cache", {
          params: { path: { release } },
        }),
      ),
    // Patch just the one entry rather than refetching the whole catalog.
    onSuccess: (updated) =>
      qc.setQueryData(
        ["jail-releases"],
        (old: Array<{ release: string }> | undefined) =>
          old?.map((r) => (r.release === updated.release ? updated : r)),
      ),
    onError,
  });

  return { create, update, start, stop, destroy, downloadRelease, purgeRelease };
}
