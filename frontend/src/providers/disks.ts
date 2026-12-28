import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { App as AntdApp } from "antd";
import { apiClient, unwrap } from "./client";

function errorDetail(err: unknown): string {
  return (err as { detail?: string })?.detail ?? "Request failed";
}

type CopyJob = { status: string };

export function useDiskCopyJobs() {
  return useQuery({
    queryKey: ["disk-copy-jobs"],
    queryFn: async () => unwrap(await apiClient.GET("/api/disks/copy-jobs")),
    // Only keep polling while something is actually in flight — these can
    // run for a while on a multi-GB/TB disk.
    refetchInterval: (query) => {
      const jobs = query.state.data as CopyJob[] | undefined;
      const active = jobs?.some((j) => j.status === "pending" || j.status === "copying");
      return active ? 3000 : false;
    },
  });
}

export function useDiskCopyMutation() {
  const qc = useQueryClient();
  const { message } = AntdApp.useApp();
  const onError = (err: unknown) => message.error(errorDetail(err));

  return useMutation({
    mutationFn: async (vars: {
      name: string;
      index: number;
      destination_directory: string;
      filename?: string;
    }) =>
      unwrap(
        await apiClient.POST("/api/vms/{name}/disks/{index}/copy", {
          params: { path: { name: vars.name, index: vars.index } },
          body: { destination_directory: vars.destination_directory, filename: vars.filename },
        }),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["disk-copy-jobs"] }),
    onError,
  });
}

type ImportJob = { status: string };

export function useDiskImportJobs() {
  return useQuery({
    queryKey: ["disk-import-jobs"],
    queryFn: async () => unwrap(await apiClient.GET("/api/disks/import-jobs")),
    // Same reasoning as useDiskCopyJobs — a VMDK/OVA conversion can take a
    // while on a large disk, so keep polling only while one's in flight.
    refetchInterval: (query) => {
      const jobs = query.state.data as ImportJob[] | undefined;
      const active = jobs?.some(
        (j) => j.status === "pending" || j.status === "extracting" || j.status === "converting",
      );
      return active ? 3000 : false;
    },
  });
}

export function useDiskImportMutation() {
  const qc = useQueryClient();
  const { message } = AntdApp.useApp();
  const onError = (err: unknown) => message.error(errorDetail(err));

  return useMutation({
    mutationFn: async (vars: {
      source_path: string;
      destination_directory: string;
      filename?: string;
    }) => unwrap(await apiClient.POST("/api/disks/import", { body: vars })),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["disk-import-jobs"] }),
    onError,
  });
}
