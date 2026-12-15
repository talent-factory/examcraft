/**
 * The Org-Unit picker belongs directly beneath the "Team" option, not below
 * the "Institution" option.
 */
import React from 'react';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';
import DocumentVisibilityDialog from '../DocumentVisibilityDialog';
import { DocumentVisibility } from '../../types/document';

jest.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key: string) => key, i18n: { language: 'de' } }),
}));

const orgUnits = [
  { id: 1, name: 'Departement Informatik' },
  { id: 2, name: 'BSc Informatik' },
] as never;

describe('DocumentVisibilityDialog team picker placement', () => {
  it('renders the org-unit picker between the team and institution options', () => {
    render(
      <DocumentVisibilityDialog
        open
        current={DocumentVisibility.TEAM}
        currentOrgUnitId={1}
        hasInstitution
        orgUnits={orgUnits}
        onClose={jest.fn()}
        onSave={jest.fn()}
      />,
    );
    const team = screen.getByDisplayValue(DocumentVisibility.TEAM);
    const institution = screen.getByDisplayValue(DocumentVisibility.INSTITUTION);
    const picker = screen.getByRole('combobox');
    expect(screen.getByText('Departement Informatik')).toBeInTheDocument();
    expect(team.compareDocumentPosition(picker) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(picker.compareDocumentPosition(institution) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('hides the picker when team is not selected', () => {
    render(
      <DocumentVisibilityDialog
        open
        current={DocumentVisibility.PRIVATE}
        hasInstitution
        orgUnits={orgUnits}
        onClose={jest.fn()}
        onSave={jest.fn()}
      />,
    );
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
  });
});
