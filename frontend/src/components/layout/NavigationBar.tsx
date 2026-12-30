/**
 * Navigation Bar Component
 * Role-based navigation with user menu
 */

import React, { useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { useAuth } from '../../contexts/AuthContext';
import { useTranslation } from 'react-i18next';
import { PackageTierBadge } from './PackageTierBadge';

export const NavigationBar: React.FC = () => {
  const { user, logout, isImpersonating } = useAuth();
  const navigate = useNavigate();
  const [showUserMenu, setShowUserMenu] = useState(false);
  // The URL that failed, not a flag: a new picture has a new URL and is tried again.
  const [failedAvatarUrl, setFailedAvatarUrl] = useState<string | null>(null);
  const { t, i18n } = useTranslation();

  const handleLogout = async () => {
    const result = await logout();
    // Ending an impersonation failed: the impersonation banner stays and the
    // user must not be sent away as if signed out.
    if (result && result.backendEndFailed) return;
    navigate('/login');
  };

  // Get proxied avatar URL to avoid Google rate limiting (429 errors)
  const getAvatarUrl = (userId: number, version?: string | null): string => {
    const API_BASE_URL = process.env.REACT_APP_API_URL;

    if (!API_BASE_URL) {
      console.error('REACT_APP_API_URL is not configured. Avatar proxy will not work.');
      return ''; // Return empty string to trigger onError fallback
    }

    // The version changes on upload and removal, so the browser asks again.
    const v = version ? `?v=${encodeURIComponent(version)}` : '';
    return `${API_BASE_URL}/api/auth/avatar/${userId}${v}`;
  };
  const avatarUrl = user?.id ? getAvatarUrl(user.id, user.avatar_updated_at) : null;

  const LANGUAGE_LABELS: Record<string, string> = {
    de: 'Deutsch', en: 'English', fr: 'Français', it: 'Italiano',
  };

  const currentLanguageLabel = LANGUAGE_LABELS[i18n.language?.substring(0, 2)] || i18n.language;

  return (
    <nav
      data-testid="navigation-bar"
      // TF-743: pushed below the persistent impersonation banner (h-10)
      // while active — static-class ternary so Tailwind's JIT scanner sees
      // both literal class names.
      className={`fixed inset-x-0 z-50 bg-white shadow-lg ${isImpersonating ? 'top-10' : 'top-0'}`}
    >
      <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
        <div className="flex justify-between items-center h-16">
          {/* Logo */}
          <div className="flex-shrink-0 flex items-center space-x-4">
            <Link to="/dashboard" className="text-2xl font-bold text-primary-600 hover:text-primary-700 transition-colors">
              ExamCraft AI
            </Link>
            {/* Package Tier Badge */}
            <PackageTierBadge />
          </div>

          {/* User Menu */}
          <div className="flex items-center">
            {/* User Dropdown */}
            <div className="relative">
              <button
                type="button"
                onClick={() => setShowUserMenu(!showUserMenu)}
                className="flex items-center space-x-2 text-sm focus:outline-none focus:ring-2 focus:ring-primary-500 rounded-full p-1 hover:bg-gray-100 transition-colors"
                aria-label={t('layout.navigationBar.userMenu')}
                data-testid="user-menu"
              >
                {/* Avatar Image or Initials */}
                {user && avatarUrl !== null && avatarUrl !== failedAvatarUrl ? (
                  <img
                    src={avatarUrl}
                    alt={`${user.first_name} ${user.last_name}`}
                    className="w-8 h-8 rounded-full object-cover"
                    onError={() => setFailedAvatarUrl(avatarUrl)}
                  />
                ) : (
                  <div className="w-8 h-8 bg-primary-600 rounded-full flex items-center justify-center text-white font-medium">
                    {user?.first_name?.[0] || user?.email?.[0]?.toUpperCase() || '?'}{user?.last_name?.[0] || ''}
                  </div>
                )}
                <span className="text-gray-700 font-medium">
                  {user?.first_name && user?.last_name
                    ? `${user.first_name} ${user.last_name}`
                    : user?.email || t('layout.navigationBar.userFallback')}
                </span>
                <svg className="w-4 h-4 text-gray-500" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M19 9l-7 7-7-7" />
                </svg>
              </button>

              {/* Dropdown Menu */}
              {showUserMenu && (
                <div className="absolute right-0 mt-2 w-48 rounded-md shadow-lg bg-white ring-1 ring-black ring-opacity-5 z-50">
                  <div className="py-1">
                    <div className="px-4 py-2 text-xs text-gray-500 border-b">
                      {user?.email}
                    </div>
                    <Link
                      to="/profile"
                      className="block px-4 py-2 text-sm text-gray-700 hover:bg-gray-100"
                      onClick={() => setShowUserMenu(false)}
                    >
                      👤 {t('nav.profile')}
                    </Link>
                    <Link
                      to="/subscription"
                      className="block px-4 py-2 text-sm text-gray-700 hover:bg-gray-100"
                      onClick={() => setShowUserMenu(false)}
                    >
                      ⚙️ {t('nav.settings')}
                    </Link>
                    <div className="border-t border-gray-100 my-1"></div>
                    <Link
                      to="/profile"
                      className="block px-4 py-2 text-sm text-gray-700 hover:bg-gray-100"
                      onClick={() => setShowUserMenu(false)}
                    >
                      🌐 {t('nav.language')}: {currentLanguageLabel}
                    </Link>
                    <a
                      href="https://docs.examcraft.ch/"
                      target="_blank"
                      rel="noopener noreferrer"
                      className="block px-4 py-2 text-sm text-gray-700 hover:bg-gray-100"
                      onClick={() => setShowUserMenu(false)}
                    >
                      📖 {t('nav.documentation')}
                    </a>
                    <div className="border-t border-gray-100 my-1"></div>
                    <button
                      type="button"
                      onClick={handleLogout}
                      className="block w-full text-left px-4 py-2 text-sm text-red-600 hover:bg-gray-100"
                      data-testid="logout-button"
                    >
                      🚪 {t('nav.logout')}
                    </button>
                  </div>
                </div>
              )}
            </div>
          </div>
        </div>
      </div>
    </nav>
  );
};
