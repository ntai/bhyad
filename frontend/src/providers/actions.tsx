import { useInvalidate } from "@refinedev/core";
import { useMutation } from "@tanstack/react-query";
import { App as AntdApp, Button } from "antd";
import { apiClient, unwrap } from "./client";
import { vncUri } from "../utils/vnc";

function errorDetail(err: unknown): string {
  return (err as { detail?: string })?.detail ?? "Request failed";
}

type VmWithVnc = { name: string; vnc?: { port: number } | null };

export function useVmAction() {
  const invalidate = useInvalidate();
  const { message, notification } = AntdApp.useApp();
  // id must be passed explicitly — useInvalidate's "detail" case keys off
  // it; without it this only ever refreshed the VMs list query (which
  // doesn't need an id, so start/stop already "worked" there) and never
  // the single-VM detail query the Edit/Show pages read, so e.g. a newly
  // attached disk wouldn't show up until navigating away and back. Keyed
  // off the mutation's own input rather than its response, since not
  // every endpoint here returns a full VmDetail to read a name back from
  // (stop_vm returns a plain {"status": ...}).
  const invalidateVm = (name: string) =>
    invalidate({ resource: "vms", invalidates: ["list", "detail"], id: name });
  const onError = (err: unknown) => message.error(errorDetail(err));

  const offerVnc = (vm: VmWithVnc, verb: string) => {
    if (!vm.vnc) return;
    const key = `vnc-prompt-${vm.name}`;
    notification.open({
      key,
      message: `${vm.name} ${verb}`,
      description: "Open a VNC connection to it now?",
      duration: 12,
      btn: (
        <Button
          type="primary"
          size="small"
          onClick={() => {
            window.location.href = vncUri(vm.vnc!.port);
            notification.destroy(key);
          }}
        >
          Open VNC
        </Button>
      ),
    });
  };

  const start = useMutation({
    mutationFn: async (name: string) =>
      unwrap(await apiClient.POST("/api/vms/{name}/start", { params: { path: { name } } })),
    onSuccess: (vm, name) => {
      invalidateVm(name);
      offerVnc(vm, "started");
    },
    onError,
  });

  const stop = useMutation({
    mutationFn: async (name: string) =>
      unwrap(await apiClient.POST("/api/vms/{name}/stop", { params: { path: { name } } })),
    onSuccess: (_data, name) => invalidateVm(name),
    onError,
  });

  const poweroff = useMutation({
    mutationFn: async (name: string) =>
      unwrap(await apiClient.POST("/api/vms/{name}/poweroff", { params: { path: { name } } })),
    onSuccess: (_data, name) => invalidateVm(name),
    onError,
  });

  const restart = useMutation({
    mutationFn: async (name: string) =>
      unwrap(await apiClient.POST("/api/vms/{name}/restart", { params: { path: { name } } })),
    onSuccess: (vm, name) => {
      invalidateVm(name);
      offerVnc(vm, "restarted");
    },
    onError,
  });

  const addDisk = useMutation({
    mutationFn: async ({
      name,
      size,
      directory,
    }: {
      name: string;
      size: string;
      directory?: string;
    }) =>
      unwrap(
        await apiClient.POST("/api/vms/{name}/disks", {
          params: { path: { name } },
          body: { size, directory },
        }),
      ),
    onSuccess: (_data, { name }) => {
      invalidateVm(name);
      message.success("Disk added");
    },
    onError,
  });

  const attachPhysicalDisk = useMutation({
    mutationFn: async ({ name, device }: { name: string; device: string }) =>
      unwrap(
        await apiClient.POST("/api/vms/{name}/disks/physical", {
          params: { path: { name } },
          body: { device },
        }),
      ),
    onSuccess: (_data, { name }) => {
      invalidateVm(name);
      message.success("Disk attached");
    },
    onError,
  });

  const attachCdrom = useMutation({
    mutationFn: async ({ name, iso_path }: { name: string; iso_path: string }) =>
      unwrap(
        await apiClient.POST("/api/vms/{name}/cdrom", {
          params: { path: { name } },
          body: { iso_path },
        }),
      ),
    onSuccess: (_data, { name }) => {
      invalidateVm(name);
      message.success("ISO attached");
    },
    onError,
  });

  const detachDisk = useMutation({
    mutationFn: async ({ name, index }: { name: string; index: number }) =>
      unwrap(
        await apiClient.DELETE("/api/vms/{name}/disks/{index}", {
          params: { path: { name, index } },
        }),
      ),
    onSuccess: (_data, { name }) => invalidateVm(name),
    onError,
  });

  const addNetwork = useMutation({
    mutationFn: async ({ name, switch: sw }: { name: string; switch?: string }) =>
      unwrap(
        await apiClient.POST("/api/vms/{name}/networks", {
          params: { path: { name } },
          body: { switch: sw },
        }),
      ),
    onSuccess: (_data, { name }) => invalidateVm(name),
    onError,
  });

  const removeNetwork = useMutation({
    mutationFn: async ({ name, index }: { name: string; index: number }) =>
      unwrap(
        await apiClient.DELETE("/api/vms/{name}/networks/{index}", {
          params: { path: { name, index } },
        }),
      ),
    onSuccess: (_data, { name }) => invalidateVm(name),
    onError,
  });

  return {
    start,
    stop,
    poweroff,
    restart,
    addDisk,
    attachPhysicalDisk,
    attachCdrom,
    detachDisk,
    addNetwork,
    removeNetwork,
  };
}
