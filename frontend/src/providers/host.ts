import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { App as AntdApp } from "antd";
import { apiClient, unwrap } from "./client";

function errorDetail(err: unknown): string {
  return (err as { detail?: string })?.detail ?? "Request failed";
}

export function useHostInfo() {
  return useQuery({
    queryKey: ["host"],
    queryFn: async () => unwrap(await apiClient.GET("/api/host")),
    refetchInterval: 15000,
  });
}

export function useZfsDatasets() {
  return useQuery({
    queryKey: ["host", "zfs-datasets"],
    queryFn: async () => unwrap(await apiClient.GET("/api/host/zfs-datasets")),
  });
}

export function useBrowseDirectory(path: string | undefined, includeFiles = false) {
  return useQuery({
    queryKey: ["host", "browse", path, includeFiles],
    queryFn: async () =>
      unwrap(
        await apiClient.GET("/api/host/browse", {
          params: { query: { path, include_files: includeFiles } },
        }),
      ),
    enabled: path !== undefined,
  });
}

export function useCreateDirectory() {
  const qc = useQueryClient();
  const { message } = AntdApp.useApp();

  return useMutation({
    mutationFn: async (vars: { parent: string; name: string }) =>
      unwrap(await apiClient.POST("/api/host/browse", { body: vars })),
    onSuccess: (_data, { parent }) => qc.invalidateQueries({ queryKey: ["host", "browse", parent] }),
    onError: (err) => message.error(errorDetail(err)),
  });
}
