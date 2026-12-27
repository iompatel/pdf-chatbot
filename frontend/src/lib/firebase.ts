/**
 * Firebase Authentication scaffold.
 * Add the NEXT_PUBLIC_FIREBASE_* values from frontend/.env.example to activate.
 */
const firebaseConfig = {
  apiKey: process.env.NEXT_PUBLIC_FIREBASE_API_KEY || "",
  authDomain: process.env.NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN || "",
  projectId: process.env.NEXT_PUBLIC_FIREBASE_PROJECT_ID || "",
  storageBucket: process.env.NEXT_PUBLIC_FIREBASE_STORAGE_BUCKET || "",
  messagingSenderId: process.env.NEXT_PUBLIC_FIREBASE_MESSAGING_SENDER_ID || "",
  appId: process.env.NEXT_PUBLIC_FIREBASE_APP_ID || "",
};

export function isFirebaseConfigured(): boolean {
  return Boolean(
    firebaseConfig.apiKey &&
      firebaseConfig.authDomain &&
      firebaseConfig.projectId &&
      firebaseConfig.appId,
  );
}

export async function signInWithFirebaseGoogle(): Promise<string> {
  if (!isFirebaseConfigured()) {
    throw new Error(
      "Firebase authentication is not configured yet. Add NEXT_PUBLIC_FIREBASE_* keys to frontend/.env.local.",
    );
  }
  const { initializeApp, getApp, getApps } = await import("firebase/app");
  const { GoogleAuthProvider, getAuth, signInWithPopup } = await import("firebase/auth");
  const app = getApps().length ? getApp() : initializeApp(firebaseConfig);
  const auth = getAuth(app);
  const provider = new GoogleAuthProvider();
  provider.setCustomParameters({ prompt: "select_account" });
  const result = await signInWithPopup(auth, provider);
  return result.user.getIdToken();
}

export async function firebaseSignOut(): Promise<void> {
  if (!isFirebaseConfigured()) return;
  const { initializeApp, getApp, getApps } = await import("firebase/app");
  const { getAuth, signOut } = await import("firebase/auth");
  const app = getApps().length ? getApp() : initializeApp(firebaseConfig);
  await signOut(getAuth(app));
}
