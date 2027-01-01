import { API_URL } from "../providers/constants";

/** WebSocket URL for an API path; API_URL is empty when served by bhyad itself. */
export function webSocketUrl(path: string): string {
  const url = new URL(`${API_URL}${path}`, window.location.href);
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  return url.toString();
}
