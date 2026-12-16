import type { BaseRecord, DataProvider } from "@refinedev/core";
import { apiClient, unwrap } from "./client";
import { API_URL } from "./constants";
import type { components } from "../types/openapi";

type VmCreate = components["schemas"]["VmCreate"];
type VmUpdate = components["schemas"]["VmUpdate"];

const unsupported = (op: string) => () => {
  throw new Error(`${op} is not supported for this resource`);
};

/**
 * bhyad's resources (vms, and eventually zfs/disk) are read-mostly with
 * a couple of fire-and-forget actions (start/stop) rather than real CRUD,
 * so only getList/getOne are implemented against the typed API client.
 * Actions live in src/providers/actions.ts and call apiClient directly
 * instead of going through DataProvider.custom(), which would lose the
 * per-path typing openapi-fetch gives us.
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

  deleteOne: unsupported("deleteOne"),
};
