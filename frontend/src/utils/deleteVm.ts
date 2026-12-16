type DiskRef = { dev: string; name: string };

/** Summarizes what deleting a VM actually does to its disks, for a
 * delete confirmation: bhyad-owned sparse files are genuinely erased,
 * while disk_dev="custom" entries (an attached ISO, or a raw
 * passthrough device like immich's) are only detached — see
 * actions.destroy_guest's docstring for why. Plain string, not JSX —
 * Refine's DeleteButtonProps["confirmTitle"] is typed as string even
 * though the Popconfirm it renders into would accept a ReactNode. */
export function describeDeleteImpact(disks: DiskRef[]): string {
  const owned = disks.filter((d) => d.dev !== "custom").map((d) => d.name);
  const external = disks.filter((d) => d.dev === "custom").map((d) => d.name);
  const parts = ["Delete this VM? This can't be undone."];
  if (owned.length > 0) parts.push(`Deletes: ${owned.join(", ")}.`);
  if (external.length > 0) parts.push(`Detaches only (not erased): ${external.join(", ")}.`);
  return parts.join(" ");
}
