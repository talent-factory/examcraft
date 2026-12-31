/**
 * App with Authentication
 * Main application wrapper with authentication and routing
 */

import React from 'react';
import {
  createBrowserRouter,
  RouterProvider,
  Routes,
  Route,
  Navigate,
  useLocation,
} from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { AuthProvider } from './contexts/AuthContext';
import { GenerationTasksProvider } from './contexts/GenerationTasksContext';
import {
  ProtectedRoute,
  GuestRoute,
  PermissionGuard,
  RoleGuard,
  UnauthorizedPage,
} from './components/guards';
import { AppLayout } from './components/layout';
import { LoginPage } from './components/auth/LoginPage';
import { PrivacyPage, TermsPage, ImprintPage, CompliancePage } from './pages/legal';
import { ProfilePage } from './components/profile/ProfilePage';
import { Dashboard } from './pages/Dashboard';
import Aktivitaeten from './pages/Aktivitaeten';
import { Documents } from './pages/Documents';
import { Exams } from './pages/Exams';
import { Review } from './pages/Review';
import { Admin } from './pages/Admin';
import { BillingPage } from './pages/BillingPage';
import { ExamComposer } from './pages/ExamComposer';
import Auswertungen from './pages/Auswertungen';
import AuswertungenExam from './pages/AuswertungenExam';
import AuswertungenKlassen from './pages/AuswertungenKlassen';
import AuswertungenKlassenDetail from './pages/AuswertungenKlassenDetail';
import AuswertungenStudierende from './pages/AuswertungenStudierende';
import AuswertungenStudiDetail from './pages/AuswertungenStudiDetail';
import StudentErasure from './pages/StudentErasure';
import MoodleConnectionPage from './pages/MoodleConnectionPage';
import { PortfolioGate } from './components/portfolio/PortfolioGate';
import PortfolioAssessmentsPage from './pages/portfolio/PortfolioAssessmentsPage';
import PortfolioAssessmentDetailPage from './pages/portfolio/PortfolioAssessmentDetailPage';
import PortfolioTemplatesPage from './pages/portfolio/PortfolioTemplatesPage';
import { PaymentSuccessPage } from './pages/PaymentSuccessPage';
import { PaymentCancelPage } from './pages/PaymentCancelPage';
import { SubscriptionManagementPage } from './pages/SubscriptionManagementPage';
import { UserRole } from './types/auth';
import { AppErrorBoundary } from './components/ErrorBoundary';
import { MuiLocaleThemeProvider } from './components/MuiLocaleThemeProvider';
import QuestionReviewDetail from './components/QuestionReviewDetail';
import GenerationTasksBar from './components/GenerationTasksBar';
import TagSettingsPage from './pages/TagSettingsPage';
import CompetencyFrameworkSettingsPage from './pages/CompetencyFrameworkSettingsPage';
import HelpWidgetGate from './components/help/HelpWidgetGate';
import { loadPromptLibraryWithUpload, loadDocumentChat } from './utils/componentLoader';

// Load Premium PromptLibrary with Upload (falls back to Core version)
const PromptLibrary = loadPromptLibraryWithUpload();

// Load Premium Document Chat (falls back to unavailable message)
const DocumentChatPage = loadDocumentChat();

// Create a QueryClient instance for TanStack Query. Exported only so tests
// that render AppWithAuth can clear its cache between cases.
export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      refetchOnWindowFocus: false,
      retry: 1,
      staleTime: 5 * 60 * 1000, // 5 minutes
    },
  },
});

/**
 * The whole route table lives in one catch-all route of a data router. Only a
 * data router offers `useBlocker`, which the question review detail needs to
 * warn about an unsaved draft on any in-app navigation.
 */
const AppRoutes: React.FC = () => (
  <>
            <GenerationTasksBar />
            <HelpWidgetGate />
            <Routes>
              {/* Public Routes - Only accessible when NOT authenticated */}
              <Route
                path="/login"
                element={
                  <GuestRoute>
                    <LoginPage />
                  </GuestRoute>
                }
              />

              {/* Public legal pages */}
              <Route path="/privacy" element={<PrivacyPage />} />
              <Route path="/terms" element={<TermsPage />} />
              <Route path="/imprint" element={<ImprintPage />} />
              <Route path="/legal/compliance" element={<CompliancePage />} />

              {/* Protected Routes - Require authentication */}
              <Route
                path="/dashboard"
                element={
                  <ProtectedRoute>
                    <AppLayout>
                      <Dashboard />
                    </AppLayout>
                  </ProtectedRoute>
                }
              />

              <Route
                path="/aktivitaeten"
                element={
                  <ProtectedRoute>
                    <AppLayout>
                      <Aktivitaeten />
                    </AppLayout>
                  </ProtectedRoute>
                }
              />

              <Route
                path="/documents"
                element={
                  <ProtectedRoute>
                    <PermissionGuard requiredPermissions={['documents:read']}>
                      <AppLayout>
                        <Documents />
                      </AppLayout>
                    </PermissionGuard>
                  </ProtectedRoute>
                }
              />

              <Route
                path="/questions/generate"
                element={
                  <ProtectedRoute>
                    <PermissionGuard requiredPermissions={['create_questions']}>
                      <AppLayout>
                        <Exams />
                      </AppLayout>
                    </PermissionGuard>
                  </ProtectedRoute>
                }
              />

              <Route
                path="/questions/review"
                element={
                  <ProtectedRoute>
                    <PermissionGuard requiredPermissions={['review_questions']}>
                      <AppLayout>
                        <Review />
                      </AppLayout>
                    </PermissionGuard>
                  </ProtectedRoute>
                }
              />

              <Route
                path="/questions/review/:id"
                element={
                  <ProtectedRoute>
                    <AppLayout>
                      <QuestionReviewDetail />
                    </AppLayout>
                  </ProtectedRoute>
                }
              />

              <Route
                path="/exams/compose"
                element={
                  <ProtectedRoute>
                    <PermissionGuard requiredPermissions={['create_exams']}>
                      <AppLayout>
                        <ExamComposer />
                      </AppLayout>
                    </PermissionGuard>
                  </ProtectedRoute>
                }
              />

              <Route
                path="/auswertungen"
                element={
                  <ProtectedRoute>
                    <PermissionGuard requiredPermissions={['submissions:read']}>
                      <AppLayout>
                        <Auswertungen />
                      </AppLayout>
                    </PermissionGuard>
                  </ProtectedRoute>
                }
              />

              <Route
                path="/auswertungen/:examId/submissions"
                element={
                  <ProtectedRoute>
                    <PermissionGuard requiredPermissions={['submissions:read']}>
                      <AppLayout>
                        <AuswertungenExam />
                      </AppLayout>
                    </PermissionGuard>
                  </ProtectedRoute>
                }
              />

              {/* TF-336: Klassen-Pages (students:manage). */}
              <Route
                path="/auswertungen/klassen"
                element={
                  <ProtectedRoute>
                    <PermissionGuard requiredPermissions={['students:manage']}>
                      <AppLayout>
                        <AuswertungenKlassen />
                      </AppLayout>
                    </PermissionGuard>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/auswertungen/klassen/:classId"
                element={
                  <ProtectedRoute>
                    <PermissionGuard requiredPermissions={['students:manage']}>
                      <AppLayout>
                        <AuswertungenKlassenDetail />
                      </AppLayout>
                    </PermissionGuard>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/auswertungen/studierende"
                element={
                  <ProtectedRoute>
                    <PermissionGuard requiredPermissions={['students:manage']}>
                      <AppLayout>
                        <AuswertungenStudierende />
                      </AppLayout>
                    </PermissionGuard>
                  </ProtectedRoute>
                }
              />
              {/* EXAMCRAFT-410: the page itself checks for the owner of a
                  personal institution, there is no permission for it. */}
              <Route
                path="/auswertungen/studierende/loeschen"
                element={
                  <ProtectedRoute>
                    <AppLayout>
                      <StudentErasure />
                    </AppLayout>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/auswertungen/studierende/:studentId"
                element={
                  <ProtectedRoute>
                    <PermissionGuard requiredPermissions={['students:manage']}>
                      <AppLayout>
                        <AuswertungenStudiDetail />
                      </AppLayout>
                    </PermissionGuard>
                  </ProtectedRoute>
                }
              />
              {/* TF-987: portfolio permissions are opt-in, no default role has
                  them. PortfolioGate keeps core deployments from calling the
                  premium API and shows UpgradePrompt below Professional. */}
              <Route
                path="/portfolio"
                element={
                  <ProtectedRoute>
                    <PermissionGuard requiredPermissions={['portfolio_assessments:read']}>
                      <AppLayout>
                        <PortfolioGate>
                          <PortfolioAssessmentsPage />
                        </PortfolioGate>
                      </AppLayout>
                    </PermissionGuard>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/portfolio/templates"
                element={
                  <ProtectedRoute>
                    <PermissionGuard requiredPermissions={['portfolio_templates:read']}>
                      <AppLayout>
                        <PortfolioGate>
                          <PortfolioTemplatesPage />
                        </PortfolioGate>
                      </AppLayout>
                    </PermissionGuard>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/portfolio/:id"
                element={
                  <ProtectedRoute>
                    <PermissionGuard requiredPermissions={['portfolio_assessments:read']}>
                      <AppLayout>
                        <PortfolioGate>
                          <PortfolioAssessmentDetailPage />
                        </PortfolioGate>
                      </AppLayout>
                    </PermissionGuard>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/admin/integrations/moodle"
                element={
                  <ProtectedRoute>
                    <PermissionGuard requiredPermissions={['moodle:configure']}>
                      <AppLayout>
                        <MoodleConnectionPage />
                      </AppLayout>
                    </PermissionGuard>
                  </ProtectedRoute>
                }
              />

              <Route
                path="/chat"
                element={
                  <ProtectedRoute>
                    <PermissionGuard requiredPermissions={['document_chatbot']}>
                      <AppLayout>
                        <DocumentChatPage />
                      </AppLayout>
                    </PermissionGuard>
                  </ProtectedRoute>
                }
              />

              <Route
                path="/profile"
                element={
                  <ProtectedRoute>
                    <AppLayout>
                      <ProfilePage />
                    </AppLayout>
                  </ProtectedRoute>
                }
              />

              <Route
                path="/prompts"
                element={
                  <ProtectedRoute>
                    <PermissionGuard requiredPermissions={['prompt_templates']}>
                      <AppLayout>
                        <PromptLibrary />
                      </AppLayout>
                    </PermissionGuard>
                  </ProtectedRoute>
                }
              />

              <Route
                path="/billing"
                element={
                  <ProtectedRoute>
                    <AppLayout>
                      <BillingPage />
                    </AppLayout>
                  </ProtectedRoute>
                }
              />

              <Route
                path="/admin"
                element={
                  <ProtectedRoute>
                    <RoleGuard allowedRoles={[UserRole.ADMIN]} allowedPermissions={['manage_settings']}>
                      <AppLayout>
                        <Admin />
                      </AppLayout>
                    </RoleGuard>
                  </ProtectedRoute>
                }
              />


              <Route
                path="/settings/tags"
                element={
                  <ProtectedRoute>
                    <PermissionGuard requiredPermissions={['create_questions']}>
                      <AppLayout>
                        <TagSettingsPage />
                      </AppLayout>
                    </PermissionGuard>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/settings/competency-frameworks"
                element={
                  <ProtectedRoute>
                    <PermissionGuard requiredPermissions={['create_questions']}>
                      <AppLayout>
                        <CompetencyFrameworkSettingsPage />
                      </AppLayout>
                    </PermissionGuard>
                  </ProtectedRoute>
                }
              />

              <Route path="/billing/success" element={<PaymentSuccessPage />} />
              <Route path="/billing/cancel" element={<PaymentCancelPage />} />

              <Route
                path="/subscription"
                element={
                  <ProtectedRoute>
                    <AppLayout>
                      <SubscriptionManagementPage />
                    </AppLayout>
                  </ProtectedRoute>
                }
              />

              {/* Target of PermissionGuard and RoleGuard. Inside AppLayout so the
                  navigation and the impersonation banner stay available. */}
              <Route
                path="/unauthorized"
                element={
                  <ProtectedRoute>
                    <AppLayout>
                      <UnauthorizedPage />
                    </AppLayout>
                  </ProtectedRoute>
                }
              />

              {/* Redirect root to dashboard */}
              <Route path="/" element={<Navigate to="/dashboard" replace />} />

              {/* Redirect unknown routes to dashboard */}
              <Route path="*" element={<Navigate to="/dashboard" replace />} />
            </Routes>
  </>
);

/**
 * A data router catches render errors of its routes itself and shows its own
 * error screen with a stack trace. This boundary sits inside the route, so it
 * gets the error first: translated error page plus report to the backend
 * (EXAMCRAFT-353). Any navigation clears the error.
 */
const AppRoutesWithErrorBoundary: React.FC = () => {
  const { key } = useLocation();
  return (
    <AppErrorBoundary resetKey={key}>
      <AppRoutes />
    </AppErrorBoundary>
  );
};

export const AppWithAuth: React.FC = () => {
  // Created per mount (not at module level) so each render starts from the
  // current window location.
  const [router] = React.useState(() =>
    createBrowserRouter([{ path: '*', element: <AppRoutesWithErrorBoundary /> }])
  );
  return (
    <MuiLocaleThemeProvider>
    {/* For errors in the providers; pages have their own boundary inside the route. */}
    <AppErrorBoundary>
      <QueryClientProvider client={queryClient}>
        <AuthProvider>
          <GenerationTasksProvider>
          {/* Without transitions a URL change renders at once. As a transition, a
              second quick filter click would still read the old search params and
              overwrite the first one. */}
          <RouterProvider router={router} useTransitions={false} />
          </GenerationTasksProvider>
        </AuthProvider>
      </QueryClientProvider>
    </AppErrorBoundary>
    </MuiLocaleThemeProvider>
  );
};
