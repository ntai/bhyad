import { Button, Space, Typography } from "antd";
import { SearchOutlined } from "@ant-design/icons";
import { useVmAction } from "../providers/actions";

/**
 * Shows a guest network interface's IP, and how to get one if there
 * isn't one yet:
 *  - reportedIp (the seed ISO's "call home" step, if enabled at deploy
 *    time — see cloud_init.py) is shown first, since it needs no action
 *    at all; it's a one-shot-at-first-boot value though, so a "Locate
 *    IP" icon stays available next to it in case a later reboot changed
 *    the DHCP lease.
 *  - Without a reportedIp, this is the on-demand ping-sweep-then-ARP
 *    lookup (netconf.locate_ip_by_mac) as the full "Locate IP" button —
 *    deliberately on-demand rather than automatic: it takes a few
 *    seconds and sends real (if harmless) traffic across the VM's
 *    subnet, so it shouldn't fire just because the page rendered.
 */
export function LocateIpButton({
  vmName,
  networkIndex,
  reportedIp,
}: {
  vmName: string;
  networkIndex: number;
  reportedIp?: string | null;
}) {
  const { locateIp } = useVmAction();
  const searched = locateIp.isSuccess;
  const ip = searched ? locateIp.data?.ip : reportedIp;

  return (
    <Space size={4}>
      {ip ? (
        <Typography.Text copyable={{ text: ip }}>{ip}</Typography.Text>
      ) : (
        searched && <Typography.Text type="secondary">not found</Typography.Text>
      )}
      <Button
        size="small"
        type={ip ? "text" : "default"}
        icon={<SearchOutlined />}
        loading={locateIp.isPending}
        onClick={() => locateIp.mutate({ name: vmName, index: networkIndex })}
      >
        {ip ? undefined : "Locate IP"}
      </Button>
    </Space>
  );
}
