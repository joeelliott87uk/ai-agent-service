export const MAX_IMAGES = 4;
export const MAX_IMAGE_BYTES = 5_000_000;
export const IMAGE_TYPES = ['image/png', 'image/jpeg', 'image/webp', 'image/gif'];
export const MAX_DOCUMENTS = 4;
export const MAX_DOCUMENT_BYTES = 10_000_000;
// Documents whose text the backend reads and gives to the model, so they work on any model
export const DOCUMENT_ENDINGS = ['pdf', 'docx', 'txt', 'md', 'csv', 'tsv', 'json', 'xml', 'yaml', 'yml', 'html', 'css', 'js', 'ts', 'tsx', 'jsx', 'py', 'sql', 'log', 'ini', 'toml', 'rtf'];
export const ACCEPTED = [...IMAGE_TYPES, ...DOCUMENT_ENDINGS.map(ending => `.${ending}`)].join(',');

// An image has a preview to show; a document has only its name
export type Attached = { id: number; preview: string; data: string; name?: string };

let nextId = 1;

export function isDocument(file: File): boolean {
  return DOCUMENT_ENDINGS.includes(file.name.toLowerCase().split('.').pop() ?? '') || (file.type.startsWith('text/') && !file.type.startsWith('text/rtf'));
}

export function imageProblem(file: File): string | null {
  if (!IMAGE_TYPES.includes(file.type)) return 'Images must be PNG, JPEG, WebP or GIF.';
  if (file.size > MAX_IMAGE_BYTES) return 'Each image must be 5 MB or smaller.';
  return null;
}

// Why a file cannot be attached, or null when it can
export function fileProblem(file: File): string | null {
  if (file.type.startsWith('image/')) return imageProblem(file);
  if (!isDocument(file)) return `${file.name} cannot be attached. Images, PDF, Word (.docx) and text files can.`;
  if (file.size > MAX_DOCUMENT_BYTES) return 'Each document must be 10 MB or smaller.';
  return null;
}

export function readImage(file: File): Promise<Attached> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error(`Could not read ${file.name || 'that image'}.`));
    reader.onload = () => {
      const preview = String(reader.result);
      const data = preview.slice(preview.indexOf(',') + 1);
      resolve(file.type.startsWith('image/') ? { id: nextId++, preview, data } : { id: nextId++, preview: '', data, name: file.name });
    };
    reader.readAsDataURL(file);
  });
}

const BLOCK = /\s*<attached name="([^"]*)">[\s\S]*?<\/attached>/g;

// A message as the page shows it: the user's own words, and the names of any documents that were attached to it
export function withoutDocuments(text: string): { text: string; files: string[] } {
  const files = [...text.matchAll(BLOCK)].map(found => found[1]);

  return { text: files.length ? text.replace(BLOCK, '').trim() : text, files };
}
