/** EXAMCRAFT-267: collapsible AI side column. */
import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import '@testing-library/jest-dom';
import ReviewAssistantAside, { ASIDE_COLLAPSED_KEY } from '../ReviewAssistantAside';

jest.mock('react-i18next', () => ({ useTranslation: () => ({ t: (k: string) => k }) }));

let mockNarrow = false;
jest.mock('@mui/material/useMediaQuery', () => ({ __esModule: true, default: () => mockNarrow }));

afterEach(() => {
  jest.restoreAllMocks();
});

beforeEach(() => {
  mockNarrow = false;
  window.localStorage.removeItem(ASIDE_COLLAPSED_KEY);
});

it('is a labelled aside, open by default', () => {
  render(<ReviewAssistantAside><div>chat</div></ReviewAssistantAside>);
  expect(screen.getByRole('complementary', { name: 'components.reviewAside.label' })).toBeInTheDocument();
  expect(screen.getByText('chat')).toBeVisible();
});

it('collapses, keeps the content mounted and remembers the state', () => {
  const { unmount } = render(<ReviewAssistantAside><div>chat</div></ReviewAssistantAside>);
  fireEvent.click(screen.getByTestId('ai-aside-toggle'));
  expect(screen.getByText('chat')).not.toBeVisible();
  expect(window.localStorage.getItem(ASIDE_COLLAPSED_KEY)).toBe('true');
  unmount();

  render(<ReviewAssistantAside><div>chat</div></ReviewAssistantAside>);
  expect(screen.getByTestId('ai-aside')).toHaveAttribute('data-collapsed', 'true');
  fireEvent.click(screen.getByTestId('ai-aside-toggle'));
  expect(screen.getByText('chat')).toBeVisible();
});

it('still works when the browser storage throws', () => {
  jest.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked'); });
  jest.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('blocked'); });
  render(<ReviewAssistantAside><div>chat</div></ReviewAssistantAside>);
  fireEvent.click(screen.getByTestId('ai-aside-toggle'));
  expect(screen.getByText('chat')).not.toBeVisible();
});

it('opens and closes as a bottom panel on narrow screens', () => {
  mockNarrow = true;
  render(<ReviewAssistantAside><div>chat</div></ReviewAssistantAside>);
  expect(screen.getByText('chat')).not.toBeVisible();
  fireEvent.click(screen.getByTestId('ai-aside-open'));
  expect(screen.getByRole('complementary', { name: 'components.reviewAside.label' })).toBeInTheDocument();
  expect(screen.getByText('chat')).toBeVisible();
  fireEvent.click(screen.getByTestId('ai-aside-close'));
  expect(screen.getByText('chat')).not.toBeVisible();
});

const Counter: React.FC = () => {
  const [n, setN] = React.useState(0);
  return <button onClick={() => setN(n + 1)}>count {n}</button>;
};

it('keeps the content state when collapsing and when crossing the breakpoint', () => {
  const ui = <ReviewAssistantAside><Counter /></ReviewAssistantAside>;
  const { rerender } = render(ui);
  fireEvent.click(screen.getByText('count 0'));
  fireEvent.click(screen.getByTestId('ai-aside-toggle'));
  fireEvent.click(screen.getByTestId('ai-aside-toggle'));
  expect(screen.getByText('count 1')).toBeInTheDocument();

  mockNarrow = true;
  rerender(<ReviewAssistantAside><Counter /></ReviewAssistantAside>);
  expect(screen.getByText('count 1')).toBeInTheDocument();
  mockNarrow = false;
  rerender(<ReviewAssistantAside><Counter /></ReviewAssistantAside>);
  expect(screen.getByText('count 1')).toBeInTheDocument();
});

it('shows the content on a narrow screen even when the column was collapsed on the desktop', () => {
  window.localStorage.setItem(ASIDE_COLLAPSED_KEY, 'true');
  mockNarrow = true;
  render(<ReviewAssistantAside><div>chat</div></ReviewAssistantAside>);
  fireEvent.click(screen.getByTestId('ai-aside-open'));
  expect(screen.getByText('chat')).toBeVisible();
});

it('shows a labelled AI button with icon when collapsed and expands on click', () => {
  window.localStorage.setItem(ASIDE_COLLAPSED_KEY, 'true');
  render(<ReviewAssistantAside><div>chat</div></ReviewAssistantAside>);
  const btn = screen.getByRole('button', { name: 'components.reviewAside.expand' });
  expect(btn).toHaveTextContent('components.reviewAside.label');
  expect(screen.getByTestId('ai-aside-toggle-icon')).toBeInTheDocument();
  expect(btn).toHaveAttribute('aria-expanded', 'false');
  fireEvent.click(btn);
  expect(screen.getByText('chat')).toBeVisible();
  expect(screen.getByRole('button', { name: 'components.reviewAside.collapse' })).toHaveAttribute('aria-expanded', 'true');
});

it('shows the AI icon and title in the expanded header', () => {
  render(<ReviewAssistantAside><div>chat</div></ReviewAssistantAside>);
  expect(screen.getByTestId('ai-aside-title')).toHaveTextContent('components.reviewAside.label');
});

it('keeps keyboard focus on the toggle after collapsing and expanding', () => {
  render(<ReviewAssistantAside><div>chat</div></ReviewAssistantAside>);
  screen.getByTestId('ai-aside-toggle').focus();
  fireEvent.click(screen.getByTestId('ai-aside-toggle'));
  expect(screen.getByTestId('ai-aside-toggle')).toHaveFocus();
  fireEvent.click(screen.getByTestId('ai-aside-toggle'));
  expect(screen.getByTestId('ai-aside-toggle')).toHaveFocus();
});

it('hides the content when starting collapsed', () => {
  window.localStorage.setItem(ASIDE_COLLAPSED_KEY, 'true');
  render(<ReviewAssistantAside><div>chat</div></ReviewAssistantAside>);
  expect(screen.getByText('chat')).not.toBeVisible();
});

it('shows the AI title in the narrow panel header', () => {
  mockNarrow = true;
  render(<ReviewAssistantAside><div>chat</div></ReviewAssistantAside>);
  fireEvent.click(screen.getByTestId('ai-aside-open'));
  expect(screen.getByTestId('ai-aside-title')).toHaveTextContent('components.reviewAside.label');
});
