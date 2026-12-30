/**
 * Role Guard Component
 * Requires specific role(s) to access, or one of the alternative permissions
 */

import React from 'react';
import { useTranslation } from 'react-i18next';
import { Navigate, useLocation } from 'react-router-dom';
import { useAuth } from '../../contexts/AuthContext';
import { UserRole } from '../../types/auth';

interface RoleGuardProps {
  children: React.ReactNode;
  allowedRoles: UserRole[];
  /** Any of these permissions grants access without an allowed role. */
  allowedPermissions?: string[];
  requireSuperuser?: boolean;
  redirectTo?: string;
  fallback?: React.ReactNode;
}

export const RoleGuard: React.FC<RoleGuardProps> = ({
  children,
  allowedRoles,
  allowedPermissions = [],
  requireSuperuser = false,
  redirectTo = '/unauthorized',
  fallback,
}) => {
  const { t } = useTranslation();
  const { user, isAuthenticated, isLoading, hasPermission } = useAuth();
  const location = useLocation();

  // Show loading spinner while checking auth
  if (isLoading) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-gray-100">
        <div className="text-center">
          <div className="inline-block animate-spin rounded-full h-12 w-12 border-b-2 border-blue-600 mb-4"></div>
          <p className="text-gray-600">{t('guards.loading')}</p>
        </div>
      </div>
    );
  }

  // Redirect to login if not authenticated
  if (!isAuthenticated || !user) {
    return <Navigate to="/login" state={{ from: location }} replace />;
  }

  // If superuser-only, check is_superuser directly (no role bypass)
  if (requireSuperuser && !user.is_superuser) {
    if (fallback) return <>{fallback}</>;
    return <Navigate to={redirectTo} state={{ from: location }} replace />;
  }

  // Check if user has any of the allowed roles or permissions
  const hasAccess = user.is_superuser || user.roles?.some(role =>
    allowedRoles.includes(role.name as UserRole)
  ) || allowedPermissions.some(permission => hasPermission(permission));

  // Show fallback or redirect if user has neither
  if (!hasAccess) {
    if (fallback) {
      return <>{fallback}</>;
    }
    return <Navigate to={redirectTo} state={{ from: location }} replace />;
  }

  return <>{children}</>;
};
