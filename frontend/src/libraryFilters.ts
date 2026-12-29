import type { LibraryEntry } from './types';

type LibraryFilterEntry = Pick<LibraryEntry, 'name' | 'filename' | 'folder'>;

function extensionOf(source: string): string | null {
  const basename = source.split(/[\\/]/).pop() ?? source;
  const dot = basename.lastIndexOf('.');
  if (dot <= 0 || dot === basename.length - 1) return null;
  return basename.slice(dot + 1).toLowerCase();
}

/** Originalnamnet behåller filtypen även när biblioteksfilen normaliserats till WAV. */
export function libraryFileType(entry: LibraryFilterEntry): string {
  for (const source of [entry.name, entry.filename]) {
    const extension = extensionOf(source);
    if (extension) return extension;
  }
  return 'unknown';
}

export function toggleFilterValue(values: string[], value: string): string[] {
  return values.includes(value)
    ? values.filter((item) => item !== value)
    : [...values, value];
}

/** Tomt filtypval betyder "alla filtyper"; flera val kombineras med OR. */
export function filterLibraryEntries(
  entries: LibraryEntry[],
  query: string,
  selectedFolders: string[],
  selectedFileTypes: string[],
): LibraryEntry[] {
  const q = query.trim().toLowerCase();
  return entries.filter((entry) => {
    const matchesQuery =
      !q ||
      entry.name.toLowerCase().includes(q) ||
      entry.folder.toLowerCase().includes(q);
    const matchesFolder =
      selectedFolders.length === 0 || selectedFolders.includes(entry.folder);
    const matchesFileType =
      selectedFileTypes.length === 0 ||
      selectedFileTypes.includes(libraryFileType(entry));
    return matchesQuery && matchesFolder && matchesFileType;
  });
}
