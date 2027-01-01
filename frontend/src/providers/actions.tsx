import { useInvalidate } from "@refinedev/core";
import { useMutation } from "@tanstack/react-query";
import { App as AntdApp } from "antd";
import { apiClient, unwrap } from "./client";
import { getAutoOpenVnc, vncUri } from "../utils/vnc";

function errorDetail(err: unknown): string {
  return (err as { detail?: string })?.detail ?? "Request failed";
}

type VmWithVnc = { name: string; vnc?: { port: number } | null };

export function useVmAction() {
  const invalidate = useInvalidate();
  const { message } = AntdApp.useApp();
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

  // Navigating to a vnc:// URL hands it off to whatever the OS/browser has
  // registered as that scheme's handler (e.g. TigerVNC Viewer on macOS) —
  // the browser itself prompts for permission the first time, not bhyad.
  //
  // Gated by the "Automatically open VNC" preference (Settings page,
  // per-browser, defaults on) — start/restart below only pass
  // wait_for_vnc: true when it's on, since there's no point holding the
  // guest's vCPUs for a VNC client (see bhyve.build_plan) that nothing
  // here is actually about to open. Only autostart (app/cli.py, run
  // unattended at boot with no one around to connect) is unaffected by
  // this preference either way — it calls actions.start_guest directly,
  // bypassing this API path entirely.
  const openVnc = (vm: VmWithVnc) => {
    if (!vm.vnc || !getAutoOpenVnc()) return;
    message.info(`Opening VNC connection to ${vm.name}…`);
    window.location.href = vncUri(vm.vnc.port);
  };

  const start = useMutation({
    mutationFn: async (name: string) =>
      unwrap(
        await apiClient.POST("/api/vms/{name}/start", {
          params: { path: { name }, query: { wait_for_vnc: getAutoOpenVnc() } },
        }),
      ),
    onSuccess: (vm, name) => {
      invalidateVm(name);
      openVnc(vm);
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
      unwrap(
        await apiClient.POST("/api/vms/{name}/restart", {
          params: { path: { name }, query: { wait_for_vnc: getAutoOpenVnc() } },
        }),
      ),
    onSuccess: (vm, name) => {
      invalidateVm(name);
      openVnc(vm);
    },
    onError,
  });

  const addDisk = useMutation({
    mutationFn: async ({
      name,
      size,
      directory,
      filename,
    }: {
      name: string;
      size: string;
      directory?: string;
      filename?: string;
    }) =>
      unwrap(
        await apiClient.POST("/api/vms/{name}/disks", {
          params: { path: { name } },
          body: { size, directory, filename },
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

  const attachExistingDisk = useMutation({
    mutationFn: async ({
      name,
      path,
      isCdrom,
    }: {
      name: string;
      path: string;
      isCdrom?: boolean;
    }) =>
      unwrap(
        await apiClient.POST("/api/vms/{name}/disks/existing", {
          params: { path: { name } },
          body: { path, is_cdrom: isCdrom ?? false },
        }),
      ),
    onSuccess: (_data, { name }) => {
      invalidateVm(name);
      message.success("Disk attached");
    },
    onError,
  });

  // Recovers a guest whose seed.iso (the cloud-init datasource a preset
  // deploy generates) got detached via the generic disk-detach flow
  // before cloud-init ever read it — see actions.reattach_seed_iso. Only
  // works if the file itself is still sitting in the guest's directory;
  // the 409 for "it was deleted, not just detached" surfaces via onError
  // same as any other rejection here.
  const reattachSeedIso = useMutation({
    mutationFn: async (name: string) =>
      unwrap(
        await apiClient.POST("/api/vms/{name}/disks/reattach-seed-iso", {
          params: { path: { name } },
        }),
      ),
    onSuccess: (_data, name) => {
      invalidateVm(name);
      message.success("Seed ISO re-attached — restart the VM for it to take effect");
    },
    onError,
  });

  const attachCdrom = useMutation({
    mutationFn: async ({
      name,
      iso_path,
      boot_first,
    }: {
      name: string;
      iso_path: string;
      boot_first?: boolean;
    }) =>
      unwrap(
        await apiClient.POST("/api/vms/{name}/cdrom", {
          params: { path: { name } },
          body: { iso_path, boot_first: boot_first ?? false },
        }),
      ),
    onSuccess: (_data, { name }) => {
      invalidateVm(name);
      message.success("ISO attached");
    },
    onError,
  });

  const detachDisk = useMutation({
    mutationFn: async ({
      name,
      index,
      deleteFile,
    }: {
      name: string;
      index: number;
      deleteFile?: boolean;
    }) =>
      unwrap(
        await apiClient.DELETE("/api/vms/{name}/disks/{index}", {
          params: { path: { name, index }, query: { delete_file: deleteFile ?? false } },
        }),
      ),
    onSuccess: (_data, { name }) => invalidateVm(name),
    onError,
  });

  const updateDiskType = useMutation({
    mutationFn: async ({ name, index, type }: { name: string; index: number; type: string }) =>
      unwrap(
        await apiClient.PATCH("/api/vms/{name}/disks/{index}", {
          params: { path: { name, index } },
          body: { type },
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

  // No invalidateVm here — this doesn't change any persisted state, just
  // returns a best-effort, right-now answer the caller shows inline
  // (see components/locate-ip-button.tsx) rather than something worth
  // refetching the VM over.
  const locateIp = useMutation({
    mutationFn: async ({ name, index }: { name: string; index: number }) =>
      unwrap(
        await apiClient.POST("/api/vms/{name}/networks/{index}/locate-ip", {
          params: { path: { name, index } },
        }),
      ),
    onError,
  });

  // Bypasses Refine's generic useDelete — it has no way to pass the
  // per-disk delete-or-keep choice through as a query param.
  const deleteVm = useMutation({
    mutationFn: async ({ name, deleteDiskIndexes }: { name: string; deleteDiskIndexes: number[] }) =>
      unwrap(
        await apiClient.DELETE("/api/vms/{name}", {
          params: { path: { name }, query: { delete_disk_indexes: deleteDiskIndexes } },
        }),
      ),
    onSuccess: (_data, { name }) => invalidate({ resource: "vms", invalidates: ["list"], id: name }),
    onError,
  });

  return {
    start,
    stop,
    poweroff,
    restart,
    addDisk,
    attachPhysicalDisk,
    attachExistingDisk,
    reattachSeedIso,
    attachCdrom,
    detachDisk,
    updateDiskType,
    addNetwork,
    removeNetwork,
    locateIp,
    deleteVm,
  };
}
