import { SizeInput } from "./size-input";

const MEMORY_UNITS = [
  { value: "K", label: "KB" },
  { value: "M", label: "MB" },
  { value: "G", label: "GB" },
];

export function MemorySizeInput(props: { value?: string; onChange?: (value: string) => void }) {
  return <SizeInput {...props} units={MEMORY_UNITS} defaultUnit="G" />;
}
