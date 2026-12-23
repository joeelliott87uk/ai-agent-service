import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import type { Helper } from '../api';
import { WorkList } from './ActivityLine';
import HelperBoard from './HelperBoard';

const writer: Helper = {
  name: "MacKenzie's test writer", role: 'test writer', task: 'Write tests for the cart.', model: 'gemini-4-neon', reasoning: 'high', state: 'working',
  steps: 3, doing: 'run_command', detail: 'npm test', report: null, dollars: 0.12, files: [], background: true, seconds: 75,
};
const painter: Helper = {
  ...writer, name: "MacKenzie's painter", role: 'painter', state: 'finished', doing: null, detail: null, reasoning: null, background: false,
  files: ['styles.css'], report: 'Helper (painter) finished after 4 steps.\n\nPainted the **hero**. The footer is left to do.',
};

describe('HelperBoard', () => {
  it('shows each helper with its state and what it is doing now', () => {
    render(<HelperBoard helpers={[writer, painter]} />);

    const lines = within(screen.getByRole('list', { name: 'Helpers' })).getAllByRole('listitem');

    expect(lines).toHaveLength(2);
    expect(lines[0]).toHaveTextContent("WorkingMacKenzie's test writerRunning a command npm test3 steps · 1m 15s · $0.12");
    expect(lines[1]).toHaveTextContent("FinishedMacKenzie's painterChanged styles.css");
  });

  it('opens a helper to its task and the whole of its report', async () => {
    render(<HelperBoard helpers={[writer, painter]} />);

    await userEvent.click(screen.getByRole('button', { name: /painter/ }));

    expect(screen.getByText('Write tests for the cart.')).toBeInTheDocument();
    expect(screen.getByText(/The footer is left to do/)).toBeInTheDocument();
    expect(screen.getByText('hero').tagName).toBe('STRONG');

    await userEvent.click(screen.getByRole('button', { name: /test writer/ }));

    expect(screen.getByText('It has not reported yet.')).toBeInTheDocument();
    expect(screen.getByText('gemini-4-neon · reasoning high · working alongside the lead')).toBeInTheDocument();
  });

  it('draws nothing when the job has no helpers', () => {
    const { container } = render(<HelperBoard helpers={[]} />);

    expect(container).toBeEmptyDOMElement();
  });

  it("puts a helper's name on its own steps in the feed", () => {
    render(<WorkList events={[
      { kind: 'tool', tool: 'write_file', detail: 'app/test_cart.py', status: 'ok', note: null, seconds: 1, worker: "MacKenzie's test writer" },
      { kind: 'say', text: 'Tests are in.', worker: "MacKenzie's test writer" },
      { kind: 'tool', tool: 'read_file', detail: 'a.txt', status: 'ok', note: null, seconds: 1 },
    ]} />);

    const items = screen.getAllByRole('listitem');

    expect(items[0]).toHaveTextContent("MacKenzie's test writer");
    expect(items[1]).toHaveTextContent("MacKenzie's test writer: Tests are in.");
    expect(items[2]).not.toHaveTextContent('MacKenzie');
  });
});
