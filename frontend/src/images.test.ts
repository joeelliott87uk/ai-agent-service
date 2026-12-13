import { describe, expect, it } from 'vitest';
import { fileProblem, withoutDocuments } from './images';

function file(name: string, type: string, size = 10) {
  return new File([new Uint8Array(size)], name, { type });
}

describe('what can be attached', () => {
  it('takes images, PDFs, Word files and text files', () => {
    for (const [name, type] of [['a.png', 'image/png'], ['a.pdf', 'application/pdf'], ['a.docx', ''], ['a.csv', 'text/csv'], ['notes', 'text/plain'], ['a.py', '']]) {
      expect(fileProblem(file(name, type))).toBeNull();
    }
  });

  it('says why anything else is refused', () => {
    expect(fileProblem(file('a.mp3', 'audio/mpeg'))).toBe('a.mp3 cannot be attached. Images, PDF, Word (.docx) and text files can.');
    expect(fileProblem(file('a.bmp', 'image/bmp'))).toBe('Images must be PNG, JPEG, WebP or GIF.');
    expect(fileProblem(file('a.pdf', 'application/pdf', 10_000_001))).toBe('Each document must be 10 MB or smaller.');
  });
});

describe('a saved message with documents in it', () => {
  it('is shown as the words the user typed and the names of the documents', () => {
    const saved = 'When does it open?\n\n<attached name="plan.pdf">\n[Page 1]\nNine to five\n</attached>\n\n<attached name="b.txt">\nx\n</attached>';

    expect(withoutDocuments(saved)).toEqual({ text: 'When does it open?', files: ['plan.pdf', 'b.txt'] });
    expect(withoutDocuments('Just words')).toEqual({ text: 'Just words', files: [] });
  });
});
