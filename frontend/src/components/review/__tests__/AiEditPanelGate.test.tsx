/**
 * EXAMCRAFT-231: the AI panel gate. Without premium/ the panel is absent and
 * silent (no error, no upgrade hint, no request).
 */
import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';
import AiEditPanelGate from '../AiEditPanelGate';

let mockFull = false;
let mockPerms: string[] = [];
let mockTier: string | null = 'professional';

jest.mock('../../../utils/deploymentMode', () => ({ isFullDeployment: () => mockFull }));
jest.mock('../../../contexts/AuthContext', () => ({
  useAuth: () => ({ hasPermission: (p: string) => mockPerms.includes(p) }),
}));
jest.mock('../../../hooks/useFeatures', () => ({
  useFeatures: () => ({ tier: mockTier, isLoading: false, error: null }),
}));
jest.mock('react-i18next', () => ({ useTranslation: () => ({ t: (k: string) => k }) }));
let mockPanelThrows = false;
jest.mock(
  '@examcraft/premium',
  () => ({
    AiEditPanel: () => {
      if (mockPanelThrows) throw new Error('panel crashed');
      return <div>panel</div>;
    },
  }),
  { virtual: true },
);

const props = {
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

it('shows the locked hint below Professional', () => {
  mockTier = 'starter';
  render(<AiEditPanelGate {...props} />);
  expect(screen.getByTestId('ai-edit-tier-locked')).toBeInTheDocument();
});

it('loads the premium panel from Professional', async () => {
  render(<AiEditPanelGate {...props} />);
  expect(await screen.findByText('panel')).toBeInTheDocument();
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
