import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { configureApi } from "../api";

const TOKEN_KEY = "staffd.token";

interface AuthContextValue {
  /** The active bearer token, or null when disconnected. */
  token: string | null;
  connected: boolean;
  modalOpen: boolean;
  /** Message shown in the modal after a stored token was rejected. */
  authError: string | null;
  openModal: () => void;
  closeModal: () => void;
  saveToken: (token: string, remember: boolean) => void;
  disconnect: () => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [token, setToken] = useState<string | null>(() => localStorage.getItem(TOKEN_KEY));
  const [modalOpen, setModalOpen] = useState<boolean>(() => localStorage.getItem(TOKEN_KEY) === null);
  const [authError, setAuthError] = useState<string | null>(null);
  const tokenRef = useRef(token);
  tokenRef.current = token;

  useEffect(() => {
    configureApi({
      getToken: () => tokenRef.current,
      onUnauthorized: () => {
        localStorage.removeItem(TOKEN_KEY);
        setToken(null);
        setAuthError("The stored token was rejected (401). Connect with a valid token.");
        setModalOpen(true);
      },
    });
  }, []);

  const openModal = useCallback(() => {
    setAuthError(null);
    setModalOpen(true);
  }, []);

  const closeModal = useCallback(() => setModalOpen(false), []);

  const saveToken = useCallback((next: string, remember: boolean) => {
    if (remember) localStorage.setItem(TOKEN_KEY, next);
    else localStorage.removeItem(TOKEN_KEY);
    setToken(next);
    setAuthError(null);
    setModalOpen(false);
  }, []);

  const disconnect = useCallback(() => {
    localStorage.removeItem(TOKEN_KEY);
    setToken(null);
    setAuthError(null);
    setModalOpen(true);
  }, []);

  const value = useMemo<AuthContextValue>(
    () => ({
      token,
      connected: token !== null,
      modalOpen,
      authError,
      openModal,
      closeModal,
      saveToken,
      disconnect,
    }),
    [token, modalOpen, authError, openModal, closeModal, saveToken, disconnect],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (ctx === null) throw new Error("useAuth must be used inside <AuthProvider>");
  return ctx;
}
