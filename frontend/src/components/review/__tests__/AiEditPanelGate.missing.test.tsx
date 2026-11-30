/** EXAMCRAFT-267: a premium package without the panel must not leave an empty side column. */
import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';
import AiEditPanelGate from '../AiEditPanelGate';

jest.mock('../../../utils/deploymentMode', () => ({ isFullDeployment: () => true }));
jest.mock('../../../contexts/AuthContext', () => ({
  useAuth: () => ({ hasPermission: () => true }),
}));
jest.mock('../../../hooks/useFeatures', () => ({
  useFeatures: () => ({ tier: 'professional', isLoading: false, error: null }),
}));
jest.mock('react-i18next', () => ({ useTranslation: () => ({ t: (k: string) => k }) }));
jest.mock('@examcraft/premium', () => ({}), { virtual: true });

it('renders no side column when the package has no panel', async () => {
  render(
    <div>
      <span>page</span>
      <AiEditPanelGate
        questionId={1}
        baseVersionId={1}
        draft={{ question_text: '', correct_answer: '', explanation: '', difficulty: 'medium' }}
        onKeepSuggestion={jest.fn()}
      />
    </div>,
  );
  await screen.findByText('page');
  // The lazy module has resolved once the loading spinner is gone.
  await waitFor(() => expect(screen.queryByRole('progressbar')).not.toBeInTheDocument());
  expect(screen.queryByRole('complementary')).not.toBeInTheDocument();
});
