import { renderHook, act } from '@testing-library/react';
import { useStoredFlag } from '../useStoredFlag';

const KEY = 'test_flag';

beforeEach(() => window.localStorage.removeItem(KEY));
afterEach(() => jest.restoreAllMocks());

it('uses the default without a stored value', () => {
  expect(renderHook(() => useStoredFlag(KEY, true)).result.current[0]).toBe(true);
});

it('prefers a stored false over a true default', () => {
  window.localStorage.setItem(KEY, 'false');
  expect(renderHook(() => useStoredFlag(KEY, true)).result.current[0]).toBe(false);
});

it('ignores a corrupt stored value', () => {
  window.localStorage.setItem(KEY, 'abc');
  expect(renderHook(() => useStoredFlag(KEY, false)).result.current[0]).toBe(false);
});

it('stores the new value', () => {
  const { result } = renderHook(() => useStoredFlag(KEY, false));
  act(() => result.current[1](true));
  expect(result.current[0]).toBe(true);
  expect(window.localStorage.getItem(KEY)).toBe('true');
});

it('falls back to the default when reading throws', () => {
  jest.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked'); });
  expect(renderHook(() => useStoredFlag(KEY, true)).result.current[0]).toBe(true);
});

it('still applies the value for this visit when writing throws', () => {
  jest.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('blocked'); });
  const { result } = renderHook(() => useStoredFlag(KEY, false));
  act(() => result.current[1](true));
  expect(result.current[0]).toBe(true);
});
