import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { App as AntdApp } from "antd";
import { apiClient, unwrap } from "./client";

function errorDetail(err: unknown): string {
  return (err as { detail?: string })?.detail ?? "Request failed";
}

export function useSwitches() {
  return useQuery({
    queryKey: ["switches"],
    queryFn: async () => unwrap(await apiClient.GET("/api/switches")),
  });
}

export function useSwitchMutations() {
  const qc = useQueryClient();
  const { message } = AntdApp.useApp();
  const onError = (err: unknown) => message.error(errorDetail(err));
  const invalidate = () => qc.invalidateQueries({ queryKey: ["switches"] });

  const create = useMutation({
    mutationFn: async (payload: { name: string; vlan?: number; addr?: string; mtu?: number }) =>
      unwrap(await apiClient.POST("/api/switches", { body: payload })),
    onSuccess: invalidate,
    onError,
  });

  const destroy = useMutation({
    mutationFn: async (name: string) =>
      unwrap(await apiClient.DELETE("/api/switches/{name}", { params: { path: { name } } })),
    onSuccess: invalidate,
    onError,
  });

  const addPort = useMutation({
    mutationFn: async ({ name, port }: { name: string; port: string }) =>
      unwrap(
        await apiClient.POST("/api/switches/{name}/ports", {
          params: { path: { name } },
          body: { port },
        }),
      ),
    onSuccess: invalidate,
    onError,
  });

  const removePort = useMutation({
    mutationFn: async ({ name, port }: { name: string; port: string }) =>
      unwrap(
        await apiClient.DELETE("/api/switches/{name}/ports/{port}", {
          params: { path: { name, port } },
        }),
      ),
    onSuccess: invalidate,
    onError,
  });

  return { create, destroy, addPort, removePort };
}
