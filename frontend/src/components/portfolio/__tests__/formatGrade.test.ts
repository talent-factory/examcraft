import { formatGrade } from '../formatGrade';

describe('formatGrade', () => {
  it.each([
    ['de', '4,7'],
    ['en', '4.7'],
    ['fr', '4,7'],
    ['it', '4,7'],
  ])('formatiert die Note in %s wie die Prozentangabe daneben', (language, expected) => {
    expect(formatGrade('4.7', language)).toBe(expected);
    const separator = (66.7).toLocaleString(language, { maximumFractionDigits: 1 })[2];
    expect(formatGrade('4.7', language)[1]).toBe(separator);
  });

  it.each([
    ['5.0', '5,0'],
    ['4.25', '4,25'],
  ])('behält die Nachkommastellen von %s', (grade, expected) => {
    expect(formatGrade(grade, 'de')).toBe(expected);
  });

  it.each(['5', 'A', 'bestanden', 'B+', '4.0 (genügend)'])('lässt «%s» unverändert', (grade) => {
    expect(formatGrade(grade, 'de')).toBe(grade);
  });
});
