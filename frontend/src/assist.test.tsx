import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { suggester } from './assist';
import RewriteBar from './components/RewriteBar';

const still = { isCancellationRequested: false };

describe('suggestions as you type', () => {
  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => { vi.useRealTimers(); });

  it('asks only once typing has paused, and gives the model\'s words', async () => {
    const ask = vi.fn().mockResolvedValue('return a + b');
    const wanted = suggester(ask, 600)('def add(a, b):\n    ', '', still);

    await vi.advanceTimersByTimeAsync(599);
    expect(ask).not.toHaveBeenCalled();

    await vi.advanceTimersByTimeAsync(1);
    expect(await wanted).toBe('return a + b');
    expect(ask).toHaveBeenCalledWith('def add(a, b):\n    ', '', expect.any(AbortSignal));
  });

  it('asks nothing for a place the editor has already moved on from', async () => {
    const ask = vi.fn().mockResolvedValue('x');
    const gone = { isCancellationRequested: false };
    const wanted = suggester(ask, 600)('const total = ', '', gone);

    gone.isCancellationRequested = true;  // another key was pressed
    await vi.advanceTimersByTimeAsync(600);

    expect(await wanted).toBe('');
    expect(ask).not.toHaveBeenCalled();
  });

  it('does not ask twice for the same place, or with nothing to go on', async () => {
    const ask = vi.fn().mockResolvedValue('1');
    const suggest = suggester(ask, 600);
    const first = suggest('const one = ', ';', still);

    await vi.advanceTimersByTimeAsync(600);

    expect(await first).toBe('1');
    expect(await suggest('const one = ', ';', still)).toBe('1');
    expect(await suggest('  ', '', still)).toBe('');
    expect(ask).toHaveBeenCalledTimes(1);
  });

  it('stops asking for a while after the model could not be asked, so typing on does not keep failing', async () => {
    const ask = vi.fn().mockRejectedValue(new Error('No model is chosen for this.'));
    const suggest = suggester(ask, 600);
    const first = suggest('const one = ', '', still);

    await vi.advanceTimersByTimeAsync(600);

    expect(await first).toBe('');
    expect(await suggest('const one = 1', '', still)).toBe('');
    expect(ask).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(30_000);
    const later = suggest('const one = 12', '', still);

    await vi.advanceTimersByTimeAsync(600);
    await later;

    expect(ask).toHaveBeenCalledTimes(2);
  });

  it('drops a question that is under way when the editor moves on', async () => {
    let heard = () => {};
    const gone = { isCancellationRequested: false, onCancellationRequested: (call: () => void) => { heard = call; } };
    const ask = vi.fn((_before: string, _after: string, signal: AbortSignal) => new Promise<string>((_, fail) => signal.addEventListener('abort', () => fail(new Error('stopped')))));
    const suggest = suggester(ask, 600);
    const wanted = suggest('const one = ', '', gone);

    await vi.advanceTimersByTimeAsync(600);
    heard();

    expect(await wanted).toBe('');

    const again = suggest('const two = ', '', still);  // being stopped is not a failure: the next place is still asked about

    await vi.advanceTimersByTimeAsync(600);
    expect(ask).toHaveBeenCalledTimes(2);
    again.catch(() => {});
  });
});

describe('rewriting the selection', () => {
  it('says which lines, sends what should change, and closes when it is done', async () => {
    const user = userEvent.setup();
    const onAsk = vi.fn().mockResolvedValue(undefined);
    const onClose = vi.fn();
    render(<RewriteBar lines={[4, 9]} onAsk={onAsk} onClose={onClose} />);

    expect(screen.getByText('Lines 4 to 9')).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'What should change' })).toHaveFocus();
    expect(screen.getByRole('button', { name: 'Rewrite' })).toBeDisabled();

    await user.type(screen.getByRole('textbox', { name: 'What should change' }), 'Add type hints{Enter}');

    expect(onAsk).toHaveBeenCalledWith('Add type hints');
    expect(onClose).toHaveBeenCalled();
  });

  it('stays open with the reason when it could not be done, and Escape closes it', async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    render(<RewriteBar lines={[3, 3]} onAsk={vi.fn().mockRejectedValue(new Error("No model is chosen for this. Choose one in the editor's settings."))} onClose={onClose} />);

    expect(screen.getByText('Line 3')).toBeInTheDocument();

    await user.type(screen.getByRole('textbox', { name: 'What should change' }), 'Shorten this{Enter}');

    expect(await screen.findByRole('alert')).toHaveTextContent("Choose one in the editor's settings.");
    expect(onClose).not.toHaveBeenCalled();
    expect(screen.getByRole('textbox', { name: 'What should change' })).toBeEnabled();

    await user.keyboard('{Escape}');

    expect(onClose).toHaveBeenCalled();
  });
});
