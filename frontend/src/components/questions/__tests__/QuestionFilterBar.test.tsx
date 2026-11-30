import React from 'react';
import { render, screen, fireEvent, act } from '@testing-library/react';
import '@testing-library/jest-dom';
import QuestionFilterBar from '../QuestionFilterBar';
import { EMPTY_QUESTION_LIST_STATE, type QuestionListState } from '../../../utils/questionListParams';

const setup = (
  context: 'catalog' | 'pool',
  state: Partial<QuestionListState> = {},
  props: Partial<React.ComponentProps<typeof QuestionFilterBar>> = {},
) => {
  const onChange = jest.fn();
  const onReset = jest.fn();
  render(
    <QuestionFilterBar
      context={context}
      state={{ ...EMPTY_QUESTION_LIST_STATE, ...state }}
      onChange={onChange}
      onReset={onReset}
      {...props}
    />,
  );
  return { onChange, onReset };
};

describe('QuestionFilterBar', () => {
  it('offers the status filter only in the catalog', () => {
    setup('catalog');
    expect(screen.getByLabelText('Nach Status filtern')).toBeInTheDocument();
  });

  it('has no status filter in the pool', () => {
    setup('pool');
    expect(screen.queryByLabelText('Nach Status filtern')).not.toBeInTheDocument();
  });

  it('toggles a type chip', () => {
    const { onChange } = setup('pool');
    fireEvent.click(screen.getByRole('button', { name: 'Offen' }));
    expect(onChange).toHaveBeenCalledWith({ question_type: 'open_ended' });
  });

  it('turns an active type chip off again', () => {
    const { onChange } = setup('pool', { question_type: 'open_ended' });
    expect(screen.getByRole('button', { name: 'Offen', pressed: true })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Offen', pressed: true }));
    expect(onChange).toHaveBeenCalledWith({ question_type: undefined });
  });

  it('reports the search once typing pauses, not per keystroke', () => {
    jest.useFakeTimers();
    try {
      const { onChange } = setup('catalog');
      const input = screen.getByLabelText('Fragen durchsuchen');
      fireEvent.change(input, { target: { value: '#4' } });
      fireEvent.change(input, { target: { value: '#41' } });
      fireEvent.change(input, { target: { value: '#412' } });
      expect(onChange).not.toHaveBeenCalled();
      expect(input).toHaveValue('#412');
      act(() => {
        jest.advanceTimersByTime(300);
      });
      expect(onChange).toHaveBeenCalledTimes(1);
      expect(onChange).toHaveBeenCalledWith({ search: '#412' });
    } finally {
      jest.useRealTimers();
    }
  });

  it('shows the ignored-parameter notice and the options error', () => {
    const onDismiss = jest.fn();
    setup('catalog', {}, {
      ignoredParams: ['difficulty', 'offset'],
      onDismissIgnored: onDismiss,
      optionsError: true,
    });
    expect(screen.getByRole('status')).toHaveTextContent('difficulty, offset');
    expect(screen.getByRole('alert')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Hinweis schliessen' }));
    expect(onDismiss).toHaveBeenCalled();
  });

  it('reset drops a search that was typed but not applied yet', () => {
    jest.useFakeTimers();
    try {
      const { onChange, onReset } = setup('catalog', { difficulty: 'easy' });
      const input = screen.getByLabelText('Fragen durchsuchen');
      fireEvent.change(input, { target: { value: 'abc' } });
      fireEvent.click(screen.getByRole('button', { name: 'Alle zurücksetzen' }));
      expect(onReset).toHaveBeenCalled();
      expect(input).toHaveValue('');
      act(() => {
        jest.advanceTimersByTime(500);
      });
      expect(onChange).not.toHaveBeenCalled();
    } finally {
      jest.useRealTimers();
    }
  });

  it('does not re-send a spaces-only search', () => {
    jest.useFakeTimers();
    try {
      const { onChange } = setup('catalog');
      fireEvent.change(screen.getByLabelText('Fragen durchsuchen'), { target: { value: '   ' } });
      act(() => {
        jest.advanceTimersByTime(500);
      });
      expect(onChange).not.toHaveBeenCalled();
    } finally {
      jest.useRealTimers();
    }
  });

  it('reports sort', () => {
    const { onChange } = setup('catalog');
    fireEvent.change(screen.getByLabelText('Sortierung'), { target: { value: 'oldest' } });
    expect(onChange).toHaveBeenCalledWith({ sort: 'oldest' });
  });

  it('shows active filters as pills that remove one filter, and resets all', () => {
    const { onChange, onReset } = setup('catalog', {
      status: 'approved',
      difficulty: 'hard',
      tag_ids: [1],
    }, { tags: [{ id: 1, name: 'alpha' } as never] });

    fireEvent.click(screen.getByRole('button', { name: 'Filter entfernen: Schwer' }));
    expect(onChange).toHaveBeenCalledWith({ difficulty: undefined });
    // pill + active tag button in the opened advanced panel
    expect(screen.getAllByText('#alpha')).toHaveLength(2);

    fireEvent.click(screen.getByRole('button', { name: 'Alle zurücksetzen' }));
    expect(onReset).toHaveBeenCalledTimes(1);
  });

  it('opens "Weitere Filter" by default when an advanced filter is active', () => {
    setup('pool', { bloom_level: 2 });
    expect(screen.getByLabelText('Nach Bloom-Stufe filtern')).toHaveValue('2');
  });

  it('keeps the advanced panel closed otherwise and opens it on demand', () => {
    setup('pool');
    expect(screen.queryByLabelText('Nach Bloom-Stufe filtern')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Weitere Filter/ }));
    expect(screen.getByLabelText('Nach Bloom-Stufe filtern')).toBeInTheDocument();
  });

  it('offers no reset when the view is at its default', () => {
    setup('pool');
    expect(screen.queryByRole('button', { name: 'Alle zurücksetzen' })).not.toBeInTheDocument();
  });
});
