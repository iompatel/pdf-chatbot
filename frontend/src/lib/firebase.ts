/**
 * Firebase Authentication helper.
 * Preloads the Auth SDK so signInWithPopup runs inside the browser's user-gesture
 * window (preventing false auth/popup-blocked errors caused by async imports), and
 * falls back to signInWithRedirect whenever a popup blocker still intervenes.
 */
import type { Auth, GoogleAuthProvider } from "firebase/auth";

const firebaseConfig = {
  apiKey: process.env.NEXT_PUBLIC_FIREBASE_API_KEY || "",
  authDomain: process.env.NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN || "",
  projectId: process.env.NEXT_PUBLIC_FIREBASE_PROJECT_ID || "",
  storageBucket: process.env.NEXT_PUBLIC_FIREBASE_STORAGE_BUCKET || "",
  messagingSenderId: process.env.NEXT_PUBLIC_FIREBASE_MESSAGING_SENDER_ID || "",
  appId: process.env.NEXT_PUBLIC_FIREBASE_APP_ID || "",
};

type FirebaseBundle = {
  auth: Auth;
  provider: GoogleAuthProvider;
  signInWithPopup: typeof import("firebase/auth").signInWithPopup;
  signInWithRedirect: typeof import("firebase/auth").signInWithRedirect;
  getRedirectResult: typeof import("firebase/auth").getRedirectResult;
  signOut: typeof import("firebase/auth").signOut;
};

let cachedBundle: FirebaseBundle | null = null;
let bundlePromise: Promise<FirebaseBundle> | null = null;

export type FirebaseGoogleSignInResult =
  | { redirected: false; idToken: string }
  | { redirected: true };

export function isFirebaseConfigured(): boolean {
  return Boolean(
    firebaseConfig.apiKey &&
      firebaseConfig.authDomain &&
      firebaseConfig.projectId &&
      firebaseConfig.appId,
  );
}

async function loadBundle(): Promise<FirebaseBundle> {
  if (cachedBundle) return cachedBundle;
  if (!bundlePromise) {
    bundlePromise = (async () => {
      const [{ initializeApp, getApp, getApps }, authMod] = await Promise.all([
        import("firebase/app"),
        import("firebase/auth"),
      ]);
      const app = getApps().length ? getApp() : initializeApp(firebaseConfig);
      const auth = authMod.getAuth(app);
      const provider = new authMod.GoogleAuthProvider();
      provider.setCustomParameters({ prompt: "select_account" });
      cachedBundle = {
        auth,
        provider,
        signInWithPopup: authMod.signInWithPopup,
        signInWithRedirect: authMod.signInWithRedirect,
        getRedirectResult: authMod.getRedirectResult,
        signOut: authMod.signOut,
      };
      return cachedBundle;
    })().catch((err) => {
      bundlePromise = null;
      throw err;
    });
  }
  return bundlePromise;
}

export async function preloadFirebaseAuth(): Promise<void> {
  if (!isFirebaseConfigured()) return;
  await loadBundle();
}

function firebaseErrorCode(err: unknown): string {
  if (err && typeof err === "object" && "code" in err) {
    return String((err as { code?: unknown }).code || "");
  }
  return "";
}

function humanizeFirebaseError(err: unknown): Error {
  const code = firebaseErrorCode(err);
  if (code === "auth/popup-closed-by-user" || code === "auth/cancelled-popup-request") {
    return new Error("Google sign-in was cancelled. Please try again.");
  }
  if (code === "auth/unauthorized-domain") {
    return new Error("This domain is not authorized in Firebase Authentication settings.");
  }
  if (err instanceof Error) return err;
  return new Error("Google sign-in failed. Please try again.");
}

export function startFirebaseGoogleSignIn(
  onBeforeRedirect?: () => void,
): Promise<FirebaseGoogleSignInResult> {
  if (!isFirebaseConfigured()) {
    return Promise.reject(
      new Error(
        "Firebase authentication is not configured yet. Add NEXT_PUBLIC_FIREBASE_* keys to frontend/.env.local.",
      ),
    );
  }

  const runWithBundle = (bundle: FirebaseBundle): Promise<FirebaseGoogleSignInResult> =>
    bundle
      .signInWithPopup(bundle.auth, bundle.provider)
      .then((result) => result.user.getIdToken().then((idToken) => ({ redirected: false as const, idToken })))
      .catch(async (err: unknown) => {
        const code = firebaseErrorCode(err);
        if (code === "auth/popup-blocked" || code === "auth/operation-not-supported-in-this-environment") {
          onBeforeRedirect?.();
          await bundle.signInWithRedirect(bundle.auth, bundle.provider);
          return { redirected: true as const };
        }
        throw humanizeFirebaseError(err);
      });

  // When preloaded, invoke signInWithPopup synchronously inside the click handler
  // so browsers preserve the user-gesture token and do not block the popup.
  if (cachedBundle) {
    return runWithBundle(cachedBundle);
  }
  return loadBundle().then(runWithBundle);
}

export async function consumeFirebaseRedirectResult(): Promise<string | null> {
  if (!isFirebaseConfigured()) return null;
  const bundle = await loadBundle();
  const result = await bundle.getRedirectResult(bundle.auth);
  if (!result) return null;
  return result.user.getIdToken();
}

export async function firebaseSignOut(): Promise<void> {
  if (!isFirebaseConfigured()) return;
  const bundle = await loadBundle();
  await bundle.signOut(bundle.auth);
}
