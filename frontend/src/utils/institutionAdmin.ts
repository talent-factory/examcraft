import { User, UserRole } from '../types/auth';

/**
 * Whether the backend treats the user as an admin of the institution.
 *
 * The user list, the audit log, the role catalogue and granting a role check
 * the directly assigned admin role (`_is_admin_role` in `api/admin.py`). An
 * admin role that only comes from an org unit gives its permissions, but not
 * these rights, so `hasRole(UserRole.ADMIN)` is too wide for them.
 */
export const isInstitutionAdmin = (
  user: Pick<User, 'is_superuser' | 'roles'> | null | undefined,
): boolean =>
  !!user &&
  (user.is_superuser ||
    !!user.roles?.some((role) => role.name === UserRole.ADMIN && !role.via_org_unit));
