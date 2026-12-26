/**
 * Decimal separator of a grade in the UI language (EXAMCRAFT-64).
 *
 * The backend sends the grade as text: a number with a decimal point
 * («4.7», «5.0») or, for stepped schemes, any label («A», «bestanden»). Only
 * decimal numbers are formatted, with the decimals the grading scheme chose.
 * Pass the same `language` as for the numbers next to it, so that all of them
 * share one separator.
 */
export function formatGrade(grade: string, language: string): string {
  const decimals = /^\d+\.(\d+)$/.exec(grade)?.[1].length;
  if (decimals === undefined) return grade;
  return Number(grade).toLocaleString(language, {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
    useGrouping: false,
  });
}
