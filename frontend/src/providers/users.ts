import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { App as AntdApp } from "antd";
import { apiClient, unwrap } from "./client";
import type { components } from "../types/openapi";

type UserCreate = components["schemas"]["UserCreate"];

function errorDetail(err: unknown): string {
  return (err as { detail?: string })?.detail ?? "Request failed";
}

export function useUsers() {
  return useQuery({
    queryKey: ["users"],
    queryFn: async () => unwrap(await apiClient.GET("/api/users")),
  });
}

export function useUserMutations() {
  const qc = useQueryClient();
  const { message } = AntdApp.useApp();
  const onError = (err: unknown) => message.error(errorDetail(err));
  const invalidate = () => qc.invalidateQueries({ queryKey: ["users"] });

  const create = useMutation({
    mutationFn: async (payload: UserCreate) =>
      unwrap(await apiClient.POST("/api/users", { body: payload })),
    onSuccess: invalidate,
    onError,
  });

  const setAccess = useMutation({
    mutationFn: async ({ id, hasAccess }: { id: string; hasAccess: boolean }) =>
      unwrap(
        await apiClient.PATCH("/api/users/{user_id}", {
          params: { path: { user_id: id } },
          body: { has_access: hasAccess },
        }),
      ),
    onSuccess: invalidate,
    onError,
  });

  const resetPassword = useMutation({
    mutationFn: async (id: string) =>
      unwrap(
        await apiClient.POST("/api/users/{user_id}/reset-password", {
          params: { path: { user_id: id } },
        }),
      ),
    onSuccess: () => message.success("Reset-password email sent"),
    onError,
  });

  const destroy = useMutation({
    mutationFn: async (id: string) =>
      unwrap(
        await apiClient.DELETE("/api/users/{user_id}", { params: { path: { user_id: id } } }),
      ),
    onSuccess: invalidate,
    onError,
  });

  return { create, setAccess, resetPassword, destroy };
}
