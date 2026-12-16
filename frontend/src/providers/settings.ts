import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { App as AntdApp } from "antd";
import { apiClient, unwrap } from "./client";

function errorDetail(err: unknown): string {
  return (err as { detail?: string })?.detail ?? "Request failed";
}

export function useSettings() {
  return useQuery({
    queryKey: ["settings"],
    queryFn: async () => unwrap(await apiClient.GET("/api/settings")),
  });
}

export function useSettingsMutations() {
  const qc = useQueryClient();
  const { message } = AntdApp.useApp();
  const onError = (err: unknown) => message.error(errorDetail(err));
  const invalidate = () => qc.invalidateQueries({ queryKey: ["settings"] });

  const addVmDir = useMutation({
    mutationFn: async (spec: string) =>
      unwrap(await apiClient.POST("/api/settings/vm_dirs", { body: { spec } })),
    onSuccess: invalidate,
    onError,
  });

  const removeVmDir = useMutation({
    mutationFn: async (spec: string) =>
      unwrap(await apiClient.DELETE("/api/settings/vm_dirs", { body: { spec } })),
    onSuccess: invalidate,
    onError,
  });

  const importSettings = useMutation({
    mutationFn: async () => unwrap(await apiClient.POST("/api/settings/import")),
    onSuccess: invalidate,
    onError,
  });

  const exportSettings = useMutation({
    mutationFn: async () => unwrap(await apiClient.POST("/api/settings/export")),
    onSuccess: invalidate,
    onError,
  });

  const backup = useMutation({
    mutationFn: async () =>
      unwrap(await apiClient.GET("/api/settings/backup", { parseAs: "text" })) as unknown as string,
    onSuccess: (yamlText: string) => {
      const blob = new Blob([yamlText], { type: "application/yaml" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "bhyad-backup.yaml";
      a.click();
      URL.revokeObjectURL(url);
    },
    onError,
  });

  const restore = useMutation({
    mutationFn: async (yamlText: string) =>
      unwrap(await apiClient.POST("/api/settings/restore", { body: { yaml: yamlText } })),
    onSuccess: invalidate,
    onError,
  });

  return { addVmDir, removeVmDir, importSettings, exportSettings, backup, restore };
}
