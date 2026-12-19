export function formatBytes(bytes: number): string {
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value.toFixed(1)} ${units[unit]}`;
}

const MEMORY_UNIT_MULTIPLIERS: Record<string, number> = {
  "": 1,
  k: 1024,
  m: 1024 ** 2,
  g: 1024 ** 3,
  t: 1024 ** 4,
};

/** Parses a vm-bhyve memory config value ("2G", "512M", "1048576") into bytes. */
export function parseMemoryBytes(value: string): number {
  const match = /^(\d+(?:\.\d+)?)\s*([kmgt]?)b?$/i.exec(value.trim());
  if (!match) return 0;
  const [, amount, unit] = match;
  return Math.round(Number(amount) * MEMORY_UNIT_MULTIPLIERS[unit.toLowerCase()]);
}

/** How much host RAM isn't currently committed to a running VM — same
 * capacity-planning number the dashboard shows, reused here to cap what
 * a VM's memory can be set to. excludeName lets editing a running VM's
 * own memory not count that VM's own current share against itself. */
export function computeAvailableMemoryBytes(
  totalBytes: number | null | undefined,
  vms: { name: string; status: string; memory: string | null }[],
  excludeName?: string,
): number {
  if (totalBytes == null) return 0;
  const allocated = vms
    .filter((vm) => vm.status === "running" && vm.name !== excludeName)
    .reduce((sum, vm) => sum + (vm.memory ? parseMemoryBytes(vm.memory) : 0), 0);
  return Math.max(totalBytes - allocated, 0);
}

export function formatUptime(seconds: number): string {
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  if (days > 0) return `${days}d ${hours}h`;
  if (hours > 0) return `${hours}h ${minutes}m`;
  return `${minutes}m`;
}
