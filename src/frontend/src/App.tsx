import { lazy, Suspense, useEffect } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Navigate, Route, Routes } from "react-router-dom";
import { api, SESSION_EXPIRED_EVENT, type AccessSession } from "./api/client";
import Shell from "./components/Shell";
import ShipmentsPage from "./pages/ShipmentsPage";
import UploadPage from "./pages/UploadPage";
import ProcessingPage from "./pages/ProcessingPage";
import { ContactPage, UserGuidePage, PolicyPage } from "./pages/SupportPages";
import LoginPage from "./pages/LoginPage";

const ACCESS_SESSION = ["access-session"] as const;
const ReviewPage = lazy(() => import("./pages/ReviewPage"));
const VerifyPage = lazy(() => import("./pages/VerifyPage"));
const ExportPage = lazy(() => import("./pages/ExportPage"));

export default function App() {
  const cache = useQueryClient();
  const access = useQuery({ queryKey: ACCESS_SESSION, queryFn: api.accessSession, retry: false });
  const signOut = useMutation({
    mutationFn: api.logout,
    onSuccess: () => {
      cache.removeQueries({ predicate: (query) => query.queryKey[0] !== ACCESS_SESSION[0] });
      cache.setQueryData<AccessSession>(ACCESS_SESSION, (current) =>
        current ? { ...current, authenticated: false } : current);
    },
  });

  useEffect(() => {
    const expire = () => {
      cache.removeQueries({ predicate: (query) => query.queryKey[0] !== ACCESS_SESSION[0] });
      void cache.invalidateQueries({ queryKey: ACCESS_SESSION });
    };
    window.addEventListener(SESSION_EXPIRED_EVENT, expire);
    return () => window.removeEventListener(SESSION_EXPIRED_EVENT, expire);
  }, [cache]);

  if (!access.data?.authenticated) {
    return (
      <LoginPage
        status={access.isPending ? "loading" : access.isError ? "unavailable" : access.data?.configured ? "ready" : "unconfigured"}
        onRetry={() => void access.refetch()}
        onAuthenticated={() => {
          cache.setQueryData<AccessSession>(ACCESS_SESSION, { required: true, configured: true, authenticated: true });
          signOut.reset();
        }}
      />
    );
  }

  return (
    <Shell onSignOut={access.data.required ? () => signOut.mutate() : undefined} signingOut={signOut.isPending}>
      {signOut.isError && <p role="alert" className="bg-canvas px-4 py-3 text-center text-critical">Chưa thể đăng xuất. Vui lòng thử lại.</p>}
      <Suspense fallback={<p role="status" className="p-6">Đang mở trang…</p>}>
        <Routes>
          <Route path="/" element={<ShipmentsPage />} />
          <Route path="/logistics-travel-booking.html" element={<Navigate to="/" replace />} />
          <Route path="/huong-dan" element={<UserGuidePage />} />
          <Route path="/cau-hoi" element={<PolicyPage kind="faq" />} />
          <Route path="/quyen-rieng-tu" element={<PolicyPage kind="privacy" />} />
          <Route path="/dieu-khoan" element={<PolicyPage kind="terms" />} />
          <Route path="/lien-he" element={<ContactPage />} />
          <Route path="/shipments/:id/upload" element={<UploadPage />} />
          <Route path="/shipments/:id/processing" element={<ProcessingPage />} />
          <Route path="/shipments/:id/review" element={<ReviewPage />} />
          <Route path="/shipments/:id/verify" element={<VerifyPage />} />
          <Route path="/shipments/:id/export" element={<ExportPage />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </Suspense>
    </Shell>
  );
}
