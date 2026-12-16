import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { App as AntdApp } from "antd";
import { apiClient, unwrap } from "./client";

function errorDetail(err: unknown): string {
  return (err as { detail?: string })?.detail ?? "Request failed";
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

type DownloadJob = { status: string };

export function useDownloadJobs() {
  return useQuery({
    queryKey: ["iso-download-jobs"],
    queryFn: async () => unwrap(await apiClient.GET("/api/isos/download-jobs")),
    // Only keep polling while something is actually in flight.
    refetchInterval: (query) => {
      const jobs = query.state.data as DownloadJob[] | undefined;
      const active = jobs?.some((j) => j.status === "pending" || j.status === "downloading");
      return active ? 3000 : false;
    },
  });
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
    mutationFn: async ({ directory, file }: { directory: string; file: File }) =>
      unwrap(
        await apiClient.POST("/api/isos/upload", {
          params: { query: { directory } },
          body: { file: file as unknown as string },
          bodySerializer: () => {
            const form = new FormData();
            form.append("file", file);
            return form;
          },
        }),
      ),
    onSuccess: invalidateIsos,
    onError,
  });

  const startDownload = useMutation({
    mutationFn: async (payload: { url: string; directory: string; filename: string }) =>
      unwrap(await apiClient.POST("/api/isos/download", { body: payload })),
    onSuccess: invalidateJobs,
    onError,
  });

  return { addDirectory, removeDirectory, upload, startDownload };
}
