import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import { testsState, usePointing } from './review';
import * as api from './api';
import type { ProjectTests } from './api';

vi.mock('./api', async importOriginal => ({ ...(await importOriginal<typeof import('./api')>()), findProjectFiles: vi.fn(), getTerminals: vi.fn() }));

const tests: ProjectTests = { key: 'Node tests:', name: 'Node tests', folder: '', command: 'npm test', needs: [], ready: true, state: 'never', code: null, terminal: null, covers_now: false };

beforeEach(() => {
  vi.mocked(api.findProjectFiles).mockReset().mockResolvedValue({ files: ['src/train.py', 'src/trainer/loop.py'], more: false });
  vi.mocked(api.getTerminals).mockReset().mockResolvedValue({ terminals: [{ id: 't-1', name: 'PowerShell', number: 1, kept: false, ended: false }], shells: [] });
});

describe('how a set of tests stands', () => {
  it('says whether a result is on the files as they are now', () => {
    expect(testsState(tests)).toBe('Not run yet');
    expect(testsState({ ...tests, ready: false })).toBe('Cannot run yet');
    expect(testsState({ ...tests, state: 'running' })).toBe('Running');
    expect(testsState({ ...tests, state: 'passed', code: 0, covers_now: true })).toBe('Passed, on the files as they are now');
    expect(testsState({ ...tests, state: 'failed', code: 1, covers_now: false })).toBe('Failed (code 1), before the last change');
  });
});

describe('pointing at things', () => {
  it('finds files, the folders they are in, the terminals and the owner\'s own changes', async () => {
    const { result } = renderHook(() => usePointing('p-1'));

    const found = await result.current.find('train');

    expect(found.map(item => `${item.kind} ${item.label}`)).toEqual(['file src/train.py', 'file src/trainer/loop.py', 'folder src/trainer']);
    expect(api.findProjectFiles).toHaveBeenCalledWith('p-1', 'train');

    const always = await result.current.find('');

    expect(always).toEqual([{ kind: 'changes', label: 'My changes' }, { kind: 'terminal', label: 'Terminal: PowerShell', terminal: 't-1' }]);
    expect(api.findProjectFiles).toHaveBeenCalledTimes(1);  // nothing typed, nothing searched for
  });

  it('holds each thing once, lets one go, and lets them all go', () => {
    const { result } = renderHook(() => usePointing('p-1'));
    const file = { kind: 'file' as const, label: 'a.py', path: 'a.py' };

    act(() => { result.current.add(file); result.current.add(file); result.current.add({ kind: 'changes', label: 'My changes' }); });

    expect(result.current.items).toHaveLength(2);

    act(() => result.current.remove(0));

    expect(result.current.items).toEqual([{ kind: 'changes', label: 'My changes' }]);

    act(() => result.current.clear());

    expect(result.current.items).toEqual([]);
  });
});
