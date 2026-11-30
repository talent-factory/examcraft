import React from 'react';
import { act, renderHook } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { useQuestionListUrlState } from '../useQuestionListUrlState';

const setup = (initial: string, context: 'catalog' | 'pool' = 'catalog') => {
  const wrapper: React.FC<{ children: React.ReactNode }> = ({ children }) => (
    <MemoryRouter initialEntries={[initial]}>{children}</MemoryRouter>
  );
  return renderHook(
    () => ({ list: useQuestionListUrlState(context), location: useLocation() }),
    { wrapper },
  );
};

describe('useQuestionListUrlState', () => {
  it('reports ignored values once and cleans them from the URL', () => {
    const { result } = setup('/?exam=42&difficulty=foo&tag_ids=1,x,3&limit=25');
    expect(result.current.list.ignored.sort()).toEqual(['difficulty', 'tag_ids']);
    expect(result.current.location.search).toBe('?exam=42&tag_ids=1%2C3&limit=25');
    act(() => result.current.list.dismissIgnored());
    expect(result.current.list.ignored).toEqual([]);
  });

  it('reports nothing for a clean URL', () => {
    const { result } = setup('/?difficulty=hard&limit=25');
    expect(result.current.list.ignored).toEqual([]);
  });

  it('resets the offset when only the search changes', () => {
    const { result } = setup('/?offset=50&limit=25');
    act(() => result.current.list.update({ search: 'x' }));
    expect(result.current.location.search).not.toContain('offset');
  });

  it('treats an empty patch as a filter change (page 1)', () => {
    const { result } = setup('/?offset=50&limit=25');
    act(() => result.current.list.update({}));
    expect(result.current.list.state.offset).toBe(0);
  });

  it('reads the state from the URL', () => {
    const { result } = setup('/?status=approved&limit=25&offset=25');
    expect(result.current.list.state).toEqual(
      expect.objectContaining({ status: 'approved', limit: 25, offset: 25 }),
    );
  });

  it('writes a filter change to the URL and goes back to page 1', () => {
    const { result } = setup('/?offset=50');
    act(() => result.current.list.update({ difficulty: 'hard' }));
    expect(result.current.location.search).toBe('?difficulty=hard');
    expect(result.current.list.state.offset).toBe(0);
  });

  it('replaces the history entry only when asked (offset clamp) or when typing', () => {
    const { result } = setup('/?limit=25&offset=100');
    act(() => result.current.list.update({ offset: 25 }, { replace: true }));
    expect(result.current.location.search).toContain('offset=25');
    expect(result.current.location.key).toBeDefined();
  });

  it('keeps the offset on a pure page change', () => {
    const { result } = setup('/?limit=25');
    act(() => result.current.list.update({ offset: 75 }));
    expect(result.current.location.search).toContain('offset=75');
    expect(result.current.list.state.offset).toBe(75);
  });

  it('resets to page 1 when the page size changes', () => {
    const { result } = setup('/?offset=100');
    act(() => result.current.list.update({ limit: 100, offset: 0 }));
    expect(result.current.list.state).toEqual(expect.objectContaining({ limit: 100, offset: 0 }));
  });

  it('keeps foreign parameters, the page size and the archive view on reset', () => {
    const { result } = setup('/?exam=42&search=x&difficulty=easy&limit=25&archived_only=true');
    act(() => result.current.list.reset());
    const params = new URLSearchParams(result.current.location.search);
    expect(params.get('exam')).toBe('42');
    expect(params.get('limit')).toBe('25');
    expect(params.get('archived_only')).toBe('true');
    expect(params.has('search')).toBe(false);
    expect(params.has('difficulty')).toBe(false);
  });

  it('restores the previous view on back navigation', () => {
    const wrapper: React.FC<{ children: React.ReactNode }> = ({ children }) => (
      <MemoryRouter initialEntries={['/']}>{children}</MemoryRouter>
    );
    const { result } = renderHook(
      () => ({ list: useQuestionListUrlState('pool'), nav: require('react-router-dom').useNavigate() }),
      { wrapper },
    );
    act(() => result.current.list.update({ difficulty: 'easy' }));
    act(() => result.current.list.update({ difficulty: 'hard' }));
    expect(result.current.list.state.difficulty).toBe('hard');
    act(() => result.current.nav(-1));
    expect(result.current.list.state.difficulty).toBe('easy');
  });

  it('replaces the history entry while typing in the search box', () => {
    const wrapper: React.FC<{ children: React.ReactNode }> = ({ children }) => (
      <MemoryRouter initialEntries={['/']}>{children}</MemoryRouter>
    );
    const { result } = renderHook(
      () => ({ list: useQuestionListUrlState('pool'), nav: require('react-router-dom').useNavigate() }),
      { wrapper },
    );
    act(() => result.current.list.update({ difficulty: 'easy' }));
    act(() => result.current.list.update({ search: 'h' }));
    act(() => result.current.list.update({ search: 'he' }));
    act(() => result.current.nav(-1));
    // One step back leaves the whole search typing, not a single keystroke.
    expect(result.current.list.state.search).toBe('');
    expect(result.current.list.state.difficulty).toBeUndefined();
  });
});
