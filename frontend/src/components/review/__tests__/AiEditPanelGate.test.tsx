/**
 * EXAMCRAFT-231: the AI panel gate. Without premium/ the panel is absent and
 * silent (no error, no upgrade hint, no request).
 */
import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';
import { MemoryRouter } from 'react-router-dom';
import AiEditPanelGate from '../AiEditPanelGate';

let mockFull = false;
let mockPerms: string[] = [];
let mockTier: string | null = 'professional';
let mockLoading = false;

jest.mock('../../../utils/deploymentMode', () => ({ isFullDeployment: () => mockFull }));
jest.mock('../../../contexts/AuthContext', () => ({
  useAuth: () => ({ hasPermission: (p: string) => mockPerms.includes(p) }),
}));
jest.mock('../../../hooks/useFeatures', () => ({
  useFeatures: () => ({ tier: mockTier, isLoading: mockLoading, error: null }),
}));
jest.mock('react-i18next', () => ({ useTranslation: () => ({ t: (k: string) => k }) }));
let mockPanelThrows = false;
jest.mock(
  '@examcraft/premium',
  () => ({
    AiEditPanel: (p: { onTargetChange?: unknown }) => {
      if (mockPanelThrows) throw new Error('panel crashed');
      return (
        <div>
          <span>panel</span>
          {typeof p.onTargetChange === 'function' && <span>target-callback</span>}
        </div>
      );
    },
  }),
  { virtual: true },
);

const props = {
  onTargetChange: jest.fn(),
  questionId: 1,
  baseVersionId: 1,
  draft: { question_text: '', correct_answer: '', explanation: '', difficulty: 'medium' },
  onKeepSuggestion: jest.fn(),
};

beforeEach(() => {
  mockFull = true;
  mockPerms = ['edit_questions'];
  mockTier = 'professional';
  mockPanelThrows = false;
  mockLoading = false;
});

it('renders nothing in a core deployment', () => {
  mockFull = false;
  const { container } = render(<AiEditPanelGate {...props} />);
  expect(container).toBeEmptyDOMElement();
});

it('renders nothing without edit_questions', () => {
  mockPerms = [];
  const { container } = render(<AiEditPanelGate {...props} />);
  expect(container).toBeEmptyDOMElement();
});

it('shows the locked hint with upgrade action below Professional', () => {
  mockTier = 'starter';
  render(
    <MemoryRouter>
      <AiEditPanelGate {...props} />
    </MemoryRouter>,
  );
  expect(screen.getByTestId('ai-edit-tier-locked')).toBeInTheDocument();
  expect(screen.getByTestId('ai-edit-tier-locked-upgrade')).toBeInTheDocument();
  expect(screen.queryByText('panel')).not.toBeInTheDocument();
});

it('loads the premium panel from Professional', async () => {
  render(<AiEditPanelGate {...props} />);
  expect(await screen.findByText('panel')).toBeInTheDocument();
});

it('puts the loaded panel into the labelled side column (EXAMCRAFT-267)', async () => {
  render(<AiEditPanelGate {...props} />);
  const aside = await screen.findByRole('complementary', { name: 'components.reviewAside.label' });
  expect(aside).toHaveTextContent('panel');
  // The page's onTargetChange reaches the panel through the gate.
  expect(aside).toHaveTextContent('target-callback');
});

it('keeps the page alive and logs when the panel crashes', async () => {
  mockPanelThrows = true;
  const spy = jest.spyOn(console, 'error').mockImplementation(() => undefined);
  render(
    <div>
      <span>page</span>
      <AiEditPanelGate {...props} />
    </div>,
  );
  expect(await screen.findByText('page')).toBeInTheDocument();
  expect(screen.queryByText('panel')).not.toBeInTheDocument();
  await waitFor(() =>
    expect(spy).toHaveBeenCalledWith(expect.stringContaining('AI panel crashed'), expect.anything()),
  );
  spy.mockRestore();
});

it('renders nothing while the tier is still loading', async () => {
  mockLoading = true;
  const { container } = render(<AiEditPanelGate {...props} />);
  await new Promise((r) => setTimeout(r, 0));
  expect(container).toBeEmptyDOMElement();
});

it.each(['enterprise', 'professional', null, 'some-future-tier'])(
  'shows the panel, not the lock, for tier %s',
  async (tier) => {
    mockTier = tier;
    render(
      <MemoryRouter>
        <AiEditPanelGate {...props} />
      </MemoryRouter>,
    );
    expect(await screen.findByText('panel')).toBeInTheDocument();
    expect(screen.queryByTestId('ai-edit-tier-locked')).not.toBeInTheDocument();
  },
);

it('locks free as well as starter', () => {
  mockTier = 'free';
  render(
    <MemoryRouter>
      <AiEditPanelGate {...props} />
    </MemoryRouter>,
  );
  expect(screen.getByTestId('ai-edit-tier-locked')).toBeInTheDocument();
});

it('shows the panel again for the next question after a crash', async () => {
  mockPanelThrows = true;
  const spy = jest.spyOn(console, 'error').mockImplementation(() => undefined);
  const { rerender } = render(<AiEditPanelGate {...props} questionId={1} />);
  await waitFor(() => expect(spy).toHaveBeenCalled());
  expect(screen.queryByText('panel')).not.toBeInTheDocument();

  mockPanelThrows = false;
  rerender(<AiEditPanelGate {...props} questionId={2} />);
  expect(await screen.findByText('panel')).toBeInTheDocument();
  spy.mockRestore();
});
