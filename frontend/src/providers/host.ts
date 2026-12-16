import { useQuery } from "@tanstack/react-query";
import { apiClient, unwrap } from "./client";

export function useHostInfo() {
  return useQuery({
    queryKey: ["host"],
    queryFn: async () => unwrap(await apiClient.GET("/api/host")),
    refetchInterval: 15000,
  });
}
