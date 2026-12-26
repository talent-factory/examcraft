/**
 * Unauthorized Page Component
 * Shown when user doesn't have required permissions
 */

import React, { useRef } from 'react';
import { useTranslation } from 'react-i18next';
import { Navigate, useNavigate, useLocation, useNavigationType } from 'react-router-dom';
import { useAuth } from '../../contexts/AuthContext';

export const UnauthorizedPage: React.FC = () => {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const location = useLocation();
  const navigationType = useNavigationType();
  const { user } = useAuth();

  const deniedUser = useRef(user);
  const from = (location.state as any)?.from;
  // React Router counts its entries in `history.state.idx`; 0 means there is no
  // earlier page of the app. `history.length` would also count forward entries.
  const canGoBack = window.history.state?.idx > 0;

  // Without a guard redirect nothing was denied (bookmark, or GuestRoute coming
  // back here after a new login).
  if (!from) {
    return <Navigate to="/dashboard" replace />;
  }

  // Let the guard of the requested page decide again when the denial may be
  // outdated: `from` survives a reload and back/forward (both POP, whereas a
  // guard redirect is REPLACE), and the user or their roles can change while
  // this page is open (e.g. impersonation started or ended).
  if (navigationType === 'POP' || user !== deniedUser.current) {
    return <Navigate to={from} replace />;
  }

  return (
    <div data-testid="unauthorized-page" className="flex items-center justify-center py-12">
      <div className="w-full max-w-md mx-auto">
        <div className="bg-white shadow-md rounded-lg px-8 pt-6 pb-8">
          <div className="text-center">
            {/* Icon */}
            <div className="mb-4 text-red-600 text-6xl">🚫</div>

            {/* Title */}
            <h1 className="text-3xl font-bold mb-4 text-gray-800">
              {t('guards.unauthorized.title')}
            </h1>

            {/* Message */}
            <p className="text-gray-600 mb-6">
              {t('guards.unauthorized.message')}
            </p>

            <p className="text-sm text-gray-500 mb-6">
              {t('guards.unauthorized.attemptedAccess')} <code className="bg-gray-100 px-2 py-1 rounded">{from.pathname}</code>
            </p>

            {user && (
              <div className="mb-6 p-4 bg-gray-50 rounded-lg text-left">
                <p className="text-sm text-gray-600 mb-2">
                  <strong>{t('guards.unauthorized.currentUser')}</strong> {user.email}
                </p>
                <p className="text-sm text-gray-600">
                  <strong>{t('guards.unauthorized.roles')}</strong> {user.roles?.map(r => r.display_name).join(', ') || '–'}
                </p>
              </div>
            )}

            {/* Actions */}
            <div className="space-y-3">
              {canGoBack && (
                <button
                  onClick={() => navigate(-1)}
                  className="w-full bg-gray-300 hover:bg-gray-400 text-gray-800 font-bold py-2 px-4 rounded focus:outline-none focus:shadow-outline"
                >
                  {t('guards.unauthorized.goBack')}
                </button>
              )}
              <button
                onClick={() => navigate('/dashboard')}
                className="w-full bg-blue-600 hover:bg-blue-700 text-white font-bold py-2 px-4 rounded focus:outline-none focus:shadow-outline"
              >
                {t('guards.unauthorized.goToDashboard')}
              </button>
            </div>

            {/* Help Text */}
            <p className="mt-6 text-sm text-gray-500">
              {t('guards.unauthorized.helpText')}
            </p>
          </div>
        </div>
      </div>
    </div>
  );
};
