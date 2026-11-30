import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import '@testing-library/jest-dom';
import QuestionListPagination from '../QuestionListPagination';

const setup = (total: number, limit: number, offset: number, totalCurrent = true) => {
  const onChange = jest.fn();
  render(
    <QuestionListPagination
      total={total}
      limit={limit}
      offset={offset}
      totalCurrent={totalCurrent}
      onChange={onChange}
    />,
  );
  return onChange;
};

describe('QuestionListPagination', () => {
  it('changes the page via offset = (page - 1) * limit', () => {
    const onChange = setup(120, 25, 0);
    fireEvent.click(screen.getByRole('button', { name: /3/ }));
    expect(onChange).toHaveBeenCalledWith({ offset: 50 });
  });

  it('resets the offset when the page size changes', () => {
    const onChange = setup(120, 25, 50);
    fireEvent.change(screen.getByRole('combobox'), { target: { value: '100' } });
    expect(onChange).toHaveBeenCalledWith({ limit: 100, offset: 0 });
  });

  it('hides the pager when everything fits on one page', () => {
    setup(10, 25, 0);
    expect(screen.queryByRole('navigation')).not.toBeInTheDocument();
  });

  it('steps back to the last page when the offset lies behind the total', () => {
    const onChange = setup(30, 25, 500);
    expect(onChange).toHaveBeenCalledWith({ offset: 25 }, { replace: true });
  });

  it('does not clamp against a total of other filters', () => {
    const onChange = setup(30, 25, 500, false);
    expect(onChange).not.toHaveBeenCalled();
  });

  it('clamps once the total of the current filters arrives, without looping', () => {
    const onChange = jest.fn();
    const { rerender } = render(
      <QuestionListPagination total={300} limit={25} offset={100} totalCurrent onChange={onChange} />,
    );
    expect(onChange).not.toHaveBeenCalled();
    rerender(
      <QuestionListPagination total={30} limit={25} offset={100} totalCurrent onChange={onChange} />,
    );
    expect(onChange).toHaveBeenCalledTimes(1);
  });

  it('treats offset === total as behind the last page', () => {
    const onChange = setup(50, 25, 50);
    expect(onChange).toHaveBeenCalledWith({ offset: 25 }, { replace: true });
  });

  it('does not touch the offset on an empty list', () => {
    const onChange = setup(0, 25, 0);
    expect(onChange).not.toHaveBeenCalled();
  });
});
