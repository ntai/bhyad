import type { BaseRecord, DataProvider } from "@refinedev/core";
import { apiClient, unwrap } from "./client";
import { API_URL } from "./constants";
import type { components } from "../types/openapi";

type VmCreate = components["schemas"]["VmCreate"];
type VmUpdate = components["schemas"]["VmUpdate"];

/**
 * "vms" is the one resource routed through a real Refine DataProvider —
 * every other resource (switches, isos, settings, users) bypasses this
 * entirely with its own hooks in src/providers/*.ts calling apiClient
 * directly, since Refine's generic CRUD hooks don't fit them well. VM
 * lifecycle actions (start/stop/addDisk/...) live in
 * src/providers/actions.tsx for the same reason — they're not CRUD.
 */
export const dataProvider: DataProvider = {
  getApiUrl: () => API_URL,

  getList: async <TData extends BaseRecord = BaseRecord>({ resource }: { resource: string }) => {
    if (resource === "vms") {
      const data = unwrap(await apiClient.GET("/api/vms"));
      const records = data.map((vm) => ({ ...vm, id: vm.name })) as unknown as TData[];
      return { data: records, total: records.length };
    }
    throw new Error(`Unsupported resource: ${resource}`);
  },

  getOne: async <TData extends BaseRecord = BaseRecord>({
    resource,
    id,
  }: { resource: string; id: BaseRecord["id"] }) => {
    if (resource === "vms") {
      const data = unwrap(
        await apiClient.GET("/api/vms/{name}", { params: { path: { name: String(id) } } }),
      );
      return { data: { ...data, id: data.name } as unknown as TData };
    }
    throw new Error(`Unsupported resource: ${resource}`);
  },

  create: async <TData extends BaseRecord = BaseRecord, TVariables = VmCreate>({
    resource,
    variables,
  }: { resource: string; variables: TVariables }) => {
    if (resource === "vms") {
      const data = unwrap(
        await apiClient.POST("/api/vms", { body: variables as unknown as VmCreate }),
      );
      return { data: { ...data, id: data.name } as unknown as TData };
    }
    throw new Error(`Unsupported resource: ${resource}`);
  },

  update: async <TData extends BaseRecord = BaseRecord, TVariables = VmUpdate>({
    resource,
    id,
    variables,
  }: { resource: string; id: BaseRecord["id"]; variables: TVariables }) => {
    if (resource === "vms") {
      const data = unwrap(
        await apiClient.PATCH("/api/vms/{name}", {
          params: { path: { name: String(id) } },
          body: variables as unknown as VmUpdate,
        }),
      );
      return { data: { ...data, id: data.name } as unknown as TData };
    }
    throw new Error(`Unsupported resource: ${resource}`);
  },

  deleteOne: async <TData extends BaseRecord = BaseRecord>({
    resource,
    id,
  }: { resource: string; id: BaseRecord["id"] }) => {
    if (resource === "vms") {
      await unwrap(
        await apiClient.DELETE("/api/vms/{name}", { params: { path: { name: String(id) } } }),
      );
      return { data: { id } as unknown as TData };
    }
    throw new Error(`Unsupported resource: ${resource}`);
  },
};
