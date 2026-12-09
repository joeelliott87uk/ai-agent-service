export const MAX_IMAGES = 4;
export const MAX_IMAGE_BYTES = 5_000_000;
export const IMAGE_TYPES = ['image/png', 'image/jpeg', 'image/webp', 'image/gif'];

export type Attached = { id: number; preview: string; data: string };

let nextId = 1;

export function imageProblem(file: File): string | null {
  if (!IMAGE_TYPES.includes(file.type)) return 'Images must be PNG, JPEG, WebP or GIF.';
  if (file.size > MAX_IMAGE_BYTES) return 'Each image must be 5 MB or smaller.';
  return null;
}

export function readImage(file: File): Promise<Attached> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error('Could not read that image.'));
    reader.onload = () => {
      const preview = String(reader.result);
      resolve({ id: nextId++, preview, data: preview.slice(preview.indexOf(',') + 1) });
    };
    reader.readAsDataURL(file);
  });
}