import { BrowserRouter, Route, Routes } from "react-router-dom";
import { AuthProvider } from "./auth/AuthContext";
import { TokenModal } from "./auth/TokenModal";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { Shell } from "./components/Shell";
import { JobsPage } from "./pages/JobsPage";
import { JobDetailPage } from "./pages/JobDetailPage";
import { ChatPage } from "./pages/chat/ChatPage";
import { RunPage } from "./pages/RunPage";
import { SystemPage } from "./pages/SystemPage";
import { GraphPage } from "./pages/GraphPage";
import { CrmPage } from "./pages/CrmPage";
import { A2aPage } from "./pages/A2aPage";
import { VoicePage } from "./pages/VoicePage";
import { SettingsPage } from "./pages/SettingsPage";

export function App() {
  return (
    <AuthProvider>
      <BrowserRouter>
        <Routes>
          <Route element={<Shell />}>
            <Route index element={<ErrorBoundary><JobsPage /></ErrorBoundary>} />
            <Route path="jobs/:id" element={<ErrorBoundary><JobDetailPage /></ErrorBoundary>} />
            <Route path="chat" element={<ErrorBoundary><ChatPage /></ErrorBoundary>} />
            <Route path="run" element={<ErrorBoundary><RunPage /></ErrorBoundary>} />
            <Route path="system" element={<ErrorBoundary><SystemPage /></ErrorBoundary>} />
            <Route path="graph" element={<ErrorBoundary><GraphPage /></ErrorBoundary>} />
            <Route path="crm" element={<ErrorBoundary><CrmPage /></ErrorBoundary>} />
            <Route path="a2a" element={<ErrorBoundary><A2aPage /></ErrorBoundary>} />
            <Route path="voice" element={<ErrorBoundary><VoicePage /></ErrorBoundary>} />
            <Route path="settings" element={<ErrorBoundary><SettingsPage /></ErrorBoundary>} />
          </Route>
        </Routes>
        <TokenModal />
      </BrowserRouter>
    </AuthProvider>
  );
}
