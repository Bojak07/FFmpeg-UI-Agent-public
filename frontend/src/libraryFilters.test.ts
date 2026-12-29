import { describe, expect, it } from 'vitest';
import {
  filterLibraryEntries,
  libraryFileType,
  toggleFilterValue,
} from './libraryFilters';
import type { LibraryEntry } from './types';

function entry(id: string, name: string, folder: string): LibraryEntry {
  return {
    id,
    name,
    duration: 1,
    added_at: 0,
    filename: `${id}.wav`,
    folder,
  };
}

const entries = [
  entry('1', 'kick.MP3', 'Trummor'),
  entry('2', 'snare.wav', 'Trummor'),
  entry('3', 'bass.flac', 'Bas'),
  entry('4', 'root.ogg', ''),
];

describe('libraryFileType', () => {
  it('läser originalfilens ändelse oavsett versaler', () => {
    expect(libraryFileType(entries[0])).toBe('mp3');
    expect(libraryFileType(entries[2])).toBe('flac');
  });

  it('använder normaliserade sökvägen som fallback och okänt som sista fallback', () => {
    expect(libraryFileType({ ...entries[0], name: 'no-extension' })).toBe('wav');
    expect(libraryFileType({ ...entries[0], name: 'README', filename: 'README' })).toBe('unknown');
  });
});

describe('filterLibraryEntries', () => {
  it('tomt filtypfilter visar allt', () => {
    expect(filterLibraryEntries(entries, '', [], [])).toHaveLength(4);
  });

  it('när filtren rensas visas alla filer igen', () => {
    const noMatches = filterLibraryEntries(entries, '', ['', 'Bas'], ['mp3']);
    expect(noMatches).toHaveLength(0);
    expect(filterLibraryEntries(entries, '', [], [])).toHaveLength(4);
  });

  it('filtyp utan match visar inga filer', () => {
    expect(filterLibraryEntries(entries, '', [], ['opus'])).toHaveLength(0);
  });

  it('flera mappar kombineras med OR', () => {
    const result = filterLibraryEntries(entries, '', ['Trummor', 'Bas'], []);
    expect(result.map((item) => item.id)).toEqual(['1', '2', '3']);
  });

  it('flera filtyper kombineras med OR och mapp + filtyp med AND', () => {
    expect(
      filterLibraryEntries(entries, '', ['Trummor', 'Bas'], ['mp3', 'flac']).map((item) => item.id),
    ).toEqual(['1', '3']);
    expect(
      filterLibraryEntries(entries, '', ['Trummor', 'Bas'], ['wav']).map((item) => item.id),
    ).toEqual(['2']);
  });

  it('sökning och checkboxfilter kombineras', () => {
    expect(filterLibraryEntries(entries, 'snare', ['Trummor'], ['wav'])).toHaveLength(1);
    expect(filterLibraryEntries(entries, 'kick', ['Trummor'], ['flac'])).toHaveLength(0);
  });

  it('kan filtrera filer utan mapp', () => {
    expect(filterLibraryEntries(entries, '', [''], []).map((item) => item.id)).toEqual(['4']);
  });
});

describe('toggleFilterValue', () => {
  it('lägger till och tar bort värden utan att ändra originalarrayen', () => {
    const initial = ['Trummor'];
    const added = toggleFilterValue(initial, 'Bas');
    expect(added).toEqual(['Trummor', 'Bas']);
    expect(toggleFilterValue(added, 'Trummor')).toEqual(['Bas']);
    expect(initial).toEqual(['Trummor']);
  });
});
