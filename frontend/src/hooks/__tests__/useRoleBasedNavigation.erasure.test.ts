/**
 * useRoleBasedNavigation: erasure on request (EXAMCRAFT-410).
 */
import { renderHook } from '@testing-library/react';
import { useRoleBasedNavigation } from '../useRoleBasedNavigation';

let mockPersonal = true;
let mockPermissions: string[] = [];

jest.mock('../../contexts/AuthContext', () => ({
  useAuth: () => ({
    user: { is_superuser: false, institution: { is_personal: mockPersonal } },
    hasRole: () => false,
    hasPermission: (permission: string) => mockPermissions.includes(permission),
  }),
}));

it.each([
  [true, [], true],
  [true, ['students:manage'], false],
  [false, [], false],
])('persönlich %s, Rechte %j: %s', (personal, permissions, visible) => {
  mockPersonal = personal as boolean;
  mockPermissions = permissions as string[];
  const { result } = renderHook(() => useRoleBasedNavigation());
  expect(result.current.hasAccess('/auswertungen/studierende/loeschen')).toBe(visible);
});
