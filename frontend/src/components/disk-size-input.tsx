import { SizeInput } from "./size-input";

const DISK_UNITS = [
  { value: "M", label: "MB" },
  { value: "G", label: "GB" },
  { value: "T", label: "TB" },
];

export function DiskSizeInput(props: { value?: string; onChange?: (value: string) => void }) {
  return <SizeInput {...props} units={DISK_UNITS} defaultUnit="G" />;
}
