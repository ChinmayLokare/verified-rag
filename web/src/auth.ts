// Sign-in with Amazon Cognito managed login: authorization code flow with PKCE (no client secret
// in the browser). The access token lives in sessionStorage for this tab only.

const DOMAIN = import.meta.env.VITE_COGNITO_DOMAIN as string | undefined;
const CLIENT_ID = import.meta.env.VITE_COGNITO_CLIENT_ID as string | undefined;
const KEY = "vrag.auth";
const PKCE = "vrag.pkce";

export const authEnabled = Boolean(DOMAIN && CLIENT_ID);

type Stored = { accessToken: string; expiresAt: number };
type Pending = { verifier: string; state: string };

function redirectUri(): string {
  return window.location.origin + import.meta.env.BASE_URL;
}

function base64url(bytes: Uint8Array): string {
  let s = "";
  bytes.forEach((b) => (s += String.fromCharCode(b)));
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function randomString(n = 48): string {
  return base64url(crypto.getRandomValues(new Uint8Array(n)));
}

export function accessToken(): string | null {
  const raw = sessionStorage.getItem(KEY);
  if (!raw) return null;
  const stored = JSON.parse(raw) as Stored;
  if (stored.expiresAt - Date.now() < 60_000) {
    sessionStorage.removeItem(KEY);
    return null;
  }
  return stored.accessToken;
}

export async function signIn(): Promise<void> {
  if (!authEnabled) return;
  const verifier = randomString();
  const state = randomString(16);
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  sessionStorage.setItem(PKCE, JSON.stringify({ verifier, state } satisfies Pending));
  const params = new URLSearchParams({
    response_type: "code",
    client_id: CLIENT_ID!,
    redirect_uri: redirectUri(),
    scope: "openid email",
    code_challenge_method: "S256",
    code_challenge: base64url(new Uint8Array(digest)),
    state,
  });
  window.location.assign(`${DOMAIN}/oauth2/authorize?${params}`);
}

export function signOut(): void {
  sessionStorage.removeItem(KEY);
  if (!authEnabled) return;
  const params = new URLSearchParams({ client_id: CLIENT_ID!, logout_uri: redirectUri() });
  window.location.assign(`${DOMAIN}/logout?${params}`);
}

/** Finish the redirect back from Cognito, if this page load is one. */
export async function completeSignIn(): Promise<void> {
  const url = new URL(window.location.href);
  const code = url.searchParams.get("code");
  const state = url.searchParams.get("state");
  if (!authEnabled || !code) return;
  const pending = JSON.parse(sessionStorage.getItem(PKCE) ?? "null") as Pending | null;
  sessionStorage.removeItem(PKCE);
  window.history.replaceState({}, "", redirectUri());
  if (!pending || pending.state !== state) throw new Error("sign-in state didn't match; try again");
  const r = await fetch(`${DOMAIN}/oauth2/token`, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      grant_type: "authorization_code",
      client_id: CLIENT_ID!,
      code,
      redirect_uri: redirectUri(),
      code_verifier: pending.verifier,
    }),
  });
  if (!r.ok) throw new Error(`sign-in failed (${r.status})`);
  const body = (await r.json()) as { access_token: string; expires_in: number };
  const stored: Stored = {
    accessToken: body.access_token,
    expiresAt: Date.now() + body.expires_in * 1000,
  };
  sessionStorage.setItem(KEY, JSON.stringify(stored));
}
