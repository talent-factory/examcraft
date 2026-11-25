import React from 'react';
import { renderHook, act, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { useAdoptVersions } from '../useAdoptVersions';
import { ComposerService } from '../../../services/ComposerService';

jest.mock('../../../services/ComposerService', () => ({
  ComposerService: { adoptVersion: jest.fn() },
}));

const wrapper = ({ children }: { children: React.ReactNode }) => (
  <QueryClientProvider client={new QueryClient({ defaultOptions: { mutations: { retry: false } } })}>
    {children}
  </QueryClientProvider>
);

const setup = () => {
  const handlers = { onDone: jest.fn(), onError: jest.fn(), onNotice: jest.fn() };
  const { result } = renderHook(() => useAdoptVersions({ examId: 5, positionOf: (id) => id * 10, ...handlers }), { wrapper });
  return { result, ...handlers };
};

describe('useAdoptVersions (EXAMCRAFT-200)', () => {
  beforeEach(() => jest.clearAllMocks());

  it('opens and closes without calling the backend', () => {
    const { result } = setup();
    act(() => result.current.open([1, 2]));
    expect(result.current.targets).toEqual([1, 2]);
    act(() => result.current.close());
    expect(result.current.targets).toBeNull();
    expect(ComposerService.adoptVersion).not.toHaveBeenCalled();
  });

  it('adopts the targets in order and reports a Moodle reset if any position had one', async () => {
    (ComposerService.adoptVersion as jest.Mock)
      .mockResolvedValueOnce({ moodle_reference_reset: false })
      .mockResolvedValueOnce({ moodle_reference_reset: true });
    const { result, onDone, onNotice } = setup();
    act(() => result.current.open([1, 2]));
    act(() => result.current.confirm([1, 2]));

    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(ComposerService.adoptVersion).toHaveBeenNthCalledWith(1, 5, 1);
    expect(ComposerService.adoptVersion).toHaveBeenNthCalledWith(2, 5, 2);
    expect(onNotice).toHaveBeenCalledWith(expect.stringContaining('Moodle-Fragenreferenz'));
    expect(result.current.targets).toBeNull();
  });

  it('stops at the first failure, reports it and still reloads', async () => {
    (ComposerService.adoptVersion as jest.Mock)
      .mockResolvedValueOnce({ moodle_reference_reset: false })
      .mockRejectedValueOnce(new Error('boom'));
    const { result, onDone, onError } = setup();
    act(() => result.current.open([1, 2, 3]));
    act(() => result.current.confirm([1, 2, 3]));

    await waitFor(() => expect(onError).toHaveBeenCalled());
    expect(ComposerService.adoptVersion).toHaveBeenCalledTimes(2);
    expect(onDone).toHaveBeenCalled();
    expect(onError).toHaveBeenCalledWith(expect.stringContaining('1 von 3 Positionen wurde übernommen'));
    expect(onError).toHaveBeenCalledWith(expect.stringContaining('Fehler bei Position 20.'));
  });

  it('keeps the Moodle notice when a later position fails', async () => {
    (ComposerService.adoptVersion as jest.Mock)
      .mockResolvedValueOnce({ moodle_reference_reset: true })
      .mockRejectedValueOnce(new Error('boom'));
    const { result, onNotice, onError } = setup();
    act(() => result.current.confirm([1, 2]));

    await waitFor(() => expect(onError).toHaveBeenCalled());
    expect(onNotice).toHaveBeenCalledWith(expect.stringContaining('Moodle-Fragenreferenz'));
  });

  it('confirm without ids does nothing', () => {
    const { result } = setup();
    act(() => result.current.confirm([]));
    expect(ComposerService.adoptVersion).not.toHaveBeenCalled();
  });
});
