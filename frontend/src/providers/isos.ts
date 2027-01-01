import { useEffect, useRef } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { App as AntdApp } from "antd";
import { apiClient, unwrap } from "./client";
import { API_URL } from "./constants";
import { getCsrfToken } from "./csrf";

function errorDetail(err: unknown): string {
  return (err as { detail?: string })?.detail ?? "Request failed";
}

type IsoFileOut = { name: string; directory: string; path: string; size: number };

// A plain navigation/new-tab link, not a fetch — the session cookie goes
// along automatically (same-origin), and the endpoint's
// Content-Disposition: attachment makes the browser save it rather than
// try to navigate to it.
export function isoDownloadUrl(path: string): string {
  return `${API_URL}/api/isos/file?path=${encodeURIComponent(path)}`;
}

// openapi-fetch wraps the Fetch API, which has no usable upload-progress
// signal — XMLHttpRequest's upload.onprogress is the one thing that
// actually fires as the bytes go out, so this one call is raw XHR
// instead of going through apiClient, replicating just the two things
// client.ts's authMiddleware would otherwise do: send the session
// cookie, and echo the CSRF cookie back as a header for this mutating
// request.
function uploadIsoWithProgress(
  directory: string,
  file: File,
  onProgress?: (percent: number) => void,
): Promise<IsoFileOut> {
  return new Promise((resolve, reject) => {
    const form = new FormData();
    form.append("file", file);

    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${API_URL}/api/isos/upload?directory=${encodeURIComponent(directory)}`);
    xhr.withCredentials = true;
    const csrf = getCsrfToken();
    if (csrf) xhr.setRequestHeader("X-CSRF-Token", csrf);

    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && onProgress) {
        onProgress(Math.round((event.loaded / event.total) * 100));
      }
    };
    xhr.onload = () => {
      let body: unknown;
      try {
        body = JSON.parse(xhr.responseText);
      } catch {
        body = {};
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(body as IsoFileOut);
      } else {
        reject({ ...(body as object), statusCode: xhr.status });
      }
    };
    xhr.onerror = () => reject({ detail: "Upload failed", statusCode: xhr.status || 0 });
    xhr.send(form);
  });
}

export function useIsoDirectories() {
  return useQuery({
    queryKey: ["iso-directories"],
    queryFn: async () => unwrap(await apiClient.GET("/api/isos/directories")),
  });
}

export function useIsoFiles() {
  return useQuery({
    queryKey: ["isos"],
    queryFn: async () => unwrap(await apiClient.GET("/api/isos")),
  });
}

export function usePxeIsos() {
  return useQuery({
    queryKey: ["pxe-isos"],
    queryFn: async () => unwrap(await apiClient.GET("/api/isos/pxe-isos")),
  });
}

type DownloadJob = { status: string };

export function useDownloadJobs() {
  const qc = useQueryClient();
  const wasActive = useRef(false);
  const query = useQuery({
    queryKey: ["iso-download-jobs"],
    queryFn: async () => unwrap(await apiClient.GET("/api/isos/download-jobs")),
    // Only keep polling while something is actually in flight.
    refetchInterval: (query) => {
      const jobs = query.state.data as DownloadJob[] | undefined;
      const active = jobs?.some((j) => j.status === "pending" || j.status === "downloading");
      return active ? 3000 : false;
    },
  });

  // The ISO files list (useIsoFiles) has no reason to know about download
  // jobs, so nothing else refetches it once a job finishes — without this,
  // a just-downloaded ISO only shows up in "ISO files" after some other
  // unrelated refetch (e.g. switching tabs). Fires once, on the poll where
  // polling itself stops (active flips true -> false).
  useEffect(() => {
    const jobs = query.data as DownloadJob[] | undefined;
    const active = jobs?.some((j) => j.status === "pending" || j.status === "downloading") ?? false;
    if (wasActive.current && !active) {
      qc.invalidateQueries({ queryKey: ["isos"] });
    }
    wasActive.current = active;
  }, [query.data, qc]);

  return query;
}

export function useIsoMutations() {
  const qc = useQueryClient();
  const { message } = AntdApp.useApp();
  const onError = (err: unknown) => message.error(errorDetail(err));
  const invalidateDirs = () => qc.invalidateQueries({ queryKey: ["iso-directories"] });
  const invalidateIsos = () => qc.invalidateQueries({ queryKey: ["isos"] });
  const invalidateJobs = () => qc.invalidateQueries({ queryKey: ["iso-download-jobs"] });

  const addDirectory = useMutation({
    mutationFn: async (path: string) =>
      unwrap(await apiClient.POST("/api/isos/directories", { body: { path } })),
    onSuccess: invalidateDirs,
    onError,
  });

  const removeDirectory = useMutation({
    mutationFn: async (path: string) =>
      unwrap(await apiClient.DELETE("/api/isos/directories", { body: { path } })),
    onSuccess: () => {
      invalidateDirs();
      invalidateIsos();
    },
    onError,
  });

  const upload = useMutation({
    mutationFn: async ({
      directory,
      file,
      onProgress,
    }: {
      directory: string;
      file: File;
      onProgress?: (percent: number) => void;
    }) => uploadIsoWithProgress(directory, file, onProgress),
    onSuccess: invalidateIsos,
    onError,
  });

  const startDownload = useMutation({
    mutationFn: async (payload: { url: string; directory: string; filename: string }) =>
      unwrap(await apiClient.POST("/api/isos/download", { body: payload })),
    onSuccess: invalidateJobs,
    onError,
  });

  const deleteIso = useMutation({
    mutationFn: async (path: string) => unwrap(await apiClient.DELETE("/api/isos", { body: { path } })),
    onSuccess: invalidateIsos,
    onError,
  });

  const renameIso = useMutation({
    mutationFn: async (payload: { path: string; new_name: string }) =>
      unwrap(await apiClient.PATCH("/api/isos", { body: payload })),
    onSuccess: invalidateIsos,
    onError,
  });

  return { addDirectory, removeDirectory, upload, startDownload, deleteIso, renameIso };
}
