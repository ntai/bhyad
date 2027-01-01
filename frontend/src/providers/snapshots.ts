import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { App as AntdApp } from "antd";
import { apiClient, unwrap } from "./client";

function errorDetail(err: unknown): string {
  return (err as { detail?: string })?.detail ?? "Request failed";
}

export function useSnapshots(name: string) {
  const queryClient = useQueryClient();
  const { message } = AntdApp.useApp();
  const queryKey = ["snapshots", name];

  const query = useQuery({
    queryKey,
    queryFn: async () =>
      unwrap(await apiClient.GET("/api/vms/{name}/snapshots", { params: { path: { name } } })),
  });

  const options = (done: string) => ({
    onSuccess: () => {
      message.success(done);
    },
    onError: (err: unknown) => {
      message.error(errorDetail(err));
    },
    // Also after a failure: a rollback can stop partway through.
    onSettled: () => queryClient.invalidateQueries({ queryKey }),
  });

  const create = useMutation({
    mutationFn: async (snapshot: string) =>
      unwrap(
        await apiClient.POST("/api/vms/{name}/snapshots", {
          params: { path: { name } },
          body: { name: snapshot },
        }),
      ),
    ...options("Snapshot created"),
  });

  const rollback = useMutation({
    mutationFn: async ({ snapshot, destroyNewer }: { snapshot: string; destroyNewer: boolean }) =>
      unwrap(
        await apiClient.POST("/api/vms/{name}/snapshots/{snapshot}/rollback", {
          params: { path: { name, snapshot }, query: { destroy_newer: destroyNewer } },
        }),
      ),
    ...options("Rolled back"),
  });

  const remove = useMutation({
    mutationFn: async (snapshot: string) =>
      unwrap(
        await apiClient.DELETE("/api/vms/{name}/snapshots/{snapshot}", {
          params: { path: { name, snapshot } },
        }),
      ),
    ...options("Snapshot deleted"),
  });

  const convertToDataset = useMutation({
    mutationFn: async () =>
      unwrap(
        await apiClient.POST("/api/vms/{name}/convert-to-dataset", { params: { path: { name } } }),
      ),
    ...options("Converted to its own ZFS dataset"),
  });

  return { query, create, rollback, remove, convertToDataset };
}
