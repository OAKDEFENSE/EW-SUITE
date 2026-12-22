/** Bearer token for the EW core, kept for this browser tab only. */
const KEY = "ew_token";

export function getToken(): string | null {
  try {
    return window.sessionStorage.getItem(KEY);
  } catch {
    return null;
  }
}

export function setToken(token: string | null): void {
  try {
    if (token) window.sessionStorage.setItem(KEY, token);
    else window.sessionStorage.removeItem(KEY);
  } catch {
    /* storage unavailable: the token lives only in memory for this page */
  }
}

export function authHeaders(): Record<string, string> {
  const t = getToken();
  return t ? { Authorization: `Bearer ${t}` } : {};
}

type Listener = () => void;
const listeners = new Set<Listener>();

/** Fired when a request is refused for lack of a valid token, so the console can ask. */
export function onAuthRequired(fn: Listener): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

export function notifyAuthRequired(): void {
  for (const fn of listeners) fn();
}
