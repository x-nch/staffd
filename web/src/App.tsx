import { BrowserRouter, Route, Routes } from "react-router-dom";
import { AuthProvider } from "./auth/AuthContext";
import { TokenModal } from "./auth/TokenModal";
import { Shell } from "./components/Shell";
import { JobsPage } from "./pages/JobsPage";
import { JobDetailPage } from "./pages/JobDetailPage";
import { ChatPage } from "./pages/chat/ChatPage";
import { RunPage } from "./pages/RunPage";
import { SystemPage } from "./pages/SystemPage";
import { A2aPage } from "./pages/A2aPage";
import { VoicePage } from "./pages/VoicePage";
import { SettingsPage } from "./pages/SettingsPage";

export function App() {
  return (
    <AuthProvider>
      <BrowserRouter>
        <Routes>
          <Route element={<Shell />}>
            <Route index element={<JobsPage />} />
            <Route path="jobs/:id" element={<JobDetailPage />} />
            <Route path="chat" element={<ChatPage />} />
            <Route path="run" element={<RunPage />} />
            <Route path="system" element={<SystemPage />} />
            <Route path="a2a" element={<A2aPage />} />
            <Route path="voice" element={<VoicePage />} />
            <Route path="settings" element={<SettingsPage />} />
          </Route>
        </Routes>
        <TokenModal />
      </BrowserRouter>
    </AuthProvider>
  );
}
