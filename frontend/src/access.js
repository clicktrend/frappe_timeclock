// This terminal's own key, from the start URL: /kiosk#key=<id>.<secret>
// The fragment never leaves the browser on its own, so the key does not end up in
// server or proxy logs. It is posted once per sign-in; from then on the session
// decides which device this is (timeclock/device_access.py).
export const KEY = new URLSearchParams(window.location.hash.slice(1)).get("key") || ""

// Only for terminals without a key of their own: the name they go by.
const params = new URLSearchParams(window.location.search)
export const CLAIMED_DEVICE = params.get("device") || "kiosk"

// What the page knew about its session when it was served (absent under vite dev).
const session = window.timeclock_session || { signed_in: true, key_id: null }

export const needsSignIn = Boolean(KEY) && session.key_id !== KEY.split(".")[0]
export const refusedToken = !KEY && !session.signed_in && params.has("token")
export const needsLogin = !KEY && !session.signed_in && !params.has("token")

const REFUSALS = ["DeviceRefused", "PermissionError", "AuthenticationError", "SessionExpired", "CSRFTokenError"]

// The server answered, but not for this terminal: signed out, locked or a renewed key.
export const isRefusal = (err) => REFUSALS.includes(err?.exc_type)
