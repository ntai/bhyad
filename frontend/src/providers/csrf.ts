// bhyad_csrf is the one cookie app/api/auth.py sets non-httpOnly on
// purpose (double-submit pattern — see the CSRF middleware in
// app/main.py) specifically so this can read it back.
const CSRF_COOKIE = "bhyad_csrf";

export function getCsrfToken(): string | null {
  const match = document.cookie.match(new RegExp(`(?:^|; )${CSRF_COOKIE}=([^;]*)`));
  return match ? decodeURIComponent(match[1]) : null;
}
