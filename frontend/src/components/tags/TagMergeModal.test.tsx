import React from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';
import '@testing-library/jest-dom';
import TagMergeModal from './TagMergeModal';
import { type Tag } from '../../api/tagsApi';

const makeTag = (id: number, usage_count: number, document_count: number): Tag => ({
  id,
  name: `Tag${id}`,
  institution_id: 10,
  scope: 'institution',
  kind: 'content',
  usage_count,
  document_count,
  is_archived: false,
  is_own: true,
});

const openWithTarget = (source: Tag) => {
  render(
    <TagMergeModal
      open
      selectedTags={[source, makeTag(9, 0, 0)]}
      onConfirm={jest.fn()}
      onClose={jest.fn()}
    />,
  );
  fireEvent.mouseDown(screen.getByRole('combobox'));
  fireEvent.click(within(screen.getByRole('listbox')).getByText(/#Tag9/));
};

const NONE = /Es werden keine Zuordnungen verschoben/;
const QUESTIONS = /3 Fragen werden auf #Tag9 migriert/;
const DOCUMENTS = /2 Dokumente werden auf #Tag9 migriert/;

describe('TagMergeModal', () => {
  it.each([
    ['nichts', 0, 0, [NONE], [QUESTIONS, DOCUMENTS]],
    ['Fragen', 3, 0, [QUESTIONS], [NONE, DOCUMENTS]],
    ['Dokumente', 0, 2, [DOCUMENTS], [NONE, QUESTIONS]],
    ['Fragen und Dokumente', 3, 2, [QUESTIONS, DOCUMENTS], [NONE]],
  ])('kündigt an, was verschoben wird: %s', (_name, questions, documents, shown, absent) => {
    openWithTarget(makeTag(1, questions, documents));
    shown.forEach((text) => expect(screen.getByText(text)).toBeInTheDocument());
    absent.forEach((text) => expect(screen.queryByText(text)).not.toBeInTheDocument());
  });
});
