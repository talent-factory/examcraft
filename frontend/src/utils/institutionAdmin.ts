import { User, UserRole } from '../types/auth';

/**
 * Whether the admin role is assigned to the user directly.
 *
 * An admin role that only comes from an org unit gives its permissions, but
 * the backend does not count it where it checks the role itself, so
 * `hasRole(UserRole.ADMIN)` is too wide for those cases.
 */
export const hasDirectAdminRole = (user: Pick<User, 'roles'> | null | undefined): boolean =>
  !!user?.roles?.some((role) => role.name === UserRole.ADMIN && !role.via_org_unit);

/**
 * Whether the backend treats the user as an admin of the institution: for the
 * user list, the audit log, the role catalogue and granting a role
 * (`_is_admin_role` in `api/admin.py`).
 */
export const isInstitutionAdmin = (
  user: Pick<User, 'is_superuser' | 'roles'> | null | undefined,
): boolean => !!user?.is_superuser || hasDirectAdminRole(user);
