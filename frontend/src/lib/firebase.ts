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
  createUserWithEmailAndPassword: typeof import("firebase/auth").createUserWithEmailAndPassword;
  signInWithEmailAndPassword: typeof import("firebase/auth").signInWithEmailAndPassword;
  updateProfile: typeof import("firebase/auth").updateProfile;
  sendEmailVerification: typeof import("firebase/auth").sendEmailVerification;
  sendPasswordResetEmail: typeof import("firebase/auth").sendPasswordResetEmail;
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
        createUserWithEmailAndPassword: authMod.createUserWithEmailAndPassword,
        signInWithEmailAndPassword: authMod.signInWithEmailAndPassword,
        updateProfile: authMod.updateProfile,
        sendEmailVerification: authMod.sendEmailVerification,
        sendPasswordResetEmail: authMod.sendPasswordResetEmail,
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

export function isFirebaseCredentialFallbackError(err: unknown): boolean {
  const code = firebaseErrorCode(err);
  return (
    code === "auth/user-not-found" ||
    code === "auth/invalid-credential" ||
    code === "auth/wrong-password" ||
    code === "auth/operation-not-allowed"
  );
}

function humanizeFirebaseEmailError(err: unknown): Error {
  const code = firebaseErrorCode(err);
  switch (code) {
    case "auth/email-already-in-use":
      return new Error("An account with this email already exists. Try signing in instead.");
    case "auth/weak-password":
      return new Error("Use a stronger password (at least 8 characters, with a letter and a number).");
    case "auth/invalid-email":
      return new Error("Enter a valid email address.");
    case "auth/too-many-requests":
      return new Error("Too many attempts. Please wait a minute and try again.");
    case "auth/user-disabled":
      return new Error("This account has been disabled.");
    case "auth/unauthorized-domain":
      return new Error("This domain is not authorized in Firebase Authentication settings.");
    case "auth/operation-not-allowed":
      return new Error("Enable Email/Password sign-in in Firebase Console → Authentication → Sign-in method.");
    case "auth/invalid-credential":
    case "auth/wrong-password":
    case "auth/user-not-found":
      return new Error("Incorrect email or password. Please check your details and try again.");
    default:
      return err instanceof Error ? err : new Error("Authentication failed. Please try again.");
  }
}

export async function firebaseEmailSignUp(
  email: string,
  password: string,
  fullName: string,
  continueUrl?: string,
): Promise<void> {
  if (!isFirebaseConfigured()) {
    throw new Error("Firebase authentication is not configured.");
  }
  const bundle = await loadBundle();
  const cleanEmail = email.trim().toLowerCase();
  try {
    const cred = await bundle.createUserWithEmailAndPassword(bundle.auth, cleanEmail, password);
    if (fullName.trim()) {
      await bundle.updateProfile(cred.user, { displayName: fullName.trim().slice(0, 120) });
    }
    await bundle.sendEmailVerification(cred.user, continueUrl ? { url: continueUrl } : undefined);
  } catch (err) {
    throw humanizeFirebaseEmailError(err);
  } finally {
    await bundle.signOut(bundle.auth).catch(() => undefined);
  }
}

export type FirebaseEmailSignInResult =
  | { verified: true; idToken: string }
  | { verified: false };

export async function firebaseEmailSignIn(
  email: string,
  password: string,
): Promise<FirebaseEmailSignInResult> {
  if (!isFirebaseConfigured()) {
    throw new Error("Firebase authentication is not configured.");
  }
  const bundle = await loadBundle();
  const cleanEmail = email.trim().toLowerCase();
  const cred = await bundle.signInWithEmailAndPassword(bundle.auth, cleanEmail, password);
  await cred.user.reload();
  if (!cred.user.emailVerified) {
    await bundle.signOut(bundle.auth).catch(() => undefined);
    return { verified: false };
  }
  const idToken = await cred.user.getIdToken(true);
  return { verified: true, idToken };
}

export async function firebaseResendVerificationEmail(
  email: string,
  password: string,
  continueUrl?: string,
): Promise<boolean> {
  if (!isFirebaseConfigured()) {
    throw new Error("Firebase authentication is not configured.");
  }
  const bundle = await loadBundle();
  const cleanEmail = email.trim().toLowerCase();
  try {
    const cred = await bundle.signInWithEmailAndPassword(bundle.auth, cleanEmail, password);
    await cred.user.reload();
    if (cred.user.emailVerified) return true;
    await bundle.sendEmailVerification(cred.user, continueUrl ? { url: continueUrl } : undefined);
    return false;
  } catch (err) {
    throw humanizeFirebaseEmailError(err);
  } finally {
    await bundle.signOut(bundle.auth).catch(() => undefined);
  }
}

export async function firebaseSendPasswordReset(email: string, continueUrl?: string): Promise<void> {
  if (!isFirebaseConfigured()) {
    throw new Error("Firebase authentication is not configured.");
  }
  const bundle = await loadBundle();
  const cleanEmail = email.trim().toLowerCase();
  try {
    await bundle.sendPasswordResetEmail(bundle.auth, cleanEmail, continueUrl ? { url: continueUrl } : undefined);
  } catch (err) {
    const code = firebaseErrorCode(err);
    // Swallow missing-user errors to prevent account enumeration.
    if (code === "auth/user-not-found") return;
    throw humanizeFirebaseEmailError(err);
  }
}
