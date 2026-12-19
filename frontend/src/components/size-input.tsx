import { useEffect, useState } from "react";
import { InputNumber, Select, Space } from "antd";

export type SizeUnit = { value: string; label: string };

function parseValue(value: string | undefined, defaultUnit: string): { amount: number | null; unit: string } {
  const match = value ? /^(\d+(?:\.\d+)?)([KMGT])$/i.exec(value.trim()) : null;
  if (!match) return { amount: null, unit: defaultUnit };
  return { amount: Number(match[1]), unit: match[2].toUpperCase() };
}

/** A number + unit pair that together form a vm-bhyve size value like
 * "4G" or "512M" — the single-letter suffix the backend actually expects
 * (see e.g. app/vmbhyve/actions.py's _SIZE_RE), just split into two
 * plain controls instead of one string to type by hand. The number
 * itself is always freeform — `units` only constrains the suffix. */
export function SizeInput({
  value,
  onChange,
  units,
  defaultUnit,
}: {
  value?: string;
  onChange?: (value: string) => void;
  units: SizeUnit[];
  defaultUnit: string;
}) {
  const parsed = parseValue(value, defaultUnit);
  const [amount, setAmount] = useState<number | null>(parsed.amount);
  const [unit, setUnit] = useState(parsed.unit);

  useEffect(() => {
    const next = parseValue(value, defaultUnit);
    setAmount(next.amount);
    setUnit(next.unit);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);

  const emit = (nextAmount: number | null, nextUnit: string) => {
    if (nextAmount && nextAmount > 0) {
      onChange?.(`${nextAmount}${nextUnit}`);
    }
  };

  return (
    <Space.Compact>
      <InputNumber
        min={1}
        value={amount}
        onChange={(next) => {
          setAmount(next);
          emit(next, unit);
        }}
        style={{ width: 120 }}
      />
      <Select
        value={unit}
        options={units}
        onChange={(next) => {
          setUnit(next);
          emit(amount, next);
        }}
        style={{ width: 90 }}
      />
    </Space.Compact>
  );
}
