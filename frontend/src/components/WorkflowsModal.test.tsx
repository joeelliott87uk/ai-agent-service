import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import WorkflowsModal from './WorkflowsModal';
import * as api from '../api';
import type { Workflow } from '../api';

vi.mock('../api', async importOriginal => ({
  ...(await importOriginal<typeof import('../api')>()),
  saveWorkflow: vi.fn(),
  deleteWorkflow: vi.fn(),
}));

const ship: Workflow = {
  id: 'w-1', name: 'Ship it', description: '', scope: 'Only app/',
  phases: [
    { name: 'Plan', instructions: 'Write the plan.', gate: 'none', command: null },
    { name: 'Build', instructions: 'Build it.', gate: 'command', command: 'python3 -m pytest' },
  ],
};

function renderModal(workflows: Workflow[] = [], onChange = vi.fn(), onClose = vi.fn()) {
  render(<WorkflowsModal workflows={workflows} onChange={onChange} onClose={onClose} />);
  return { onChange, onClose };
}

function phase(number: number) {
  return within(screen.getByRole('group', { name: `Phase ${number}` }));
}

function names() {
  return screen.getAllByLabelText('Phase name').map(input => (input as HTMLInputElement).value);
}

beforeEach(() => {
  vi.mocked(api.saveWorkflow).mockReset();
  vi.mocked(api.deleteWorkflow).mockReset();
});

describe('WorkflowsModal list', () => {
  it('lists saved workflows with their phases, and no form until one is opened', () => {
    renderModal([ship]);

    expect(screen.getByRole('dialog', { name: 'Workflows' })).toBeInTheDocument();
    expect(screen.getByText('Ship it')).toBeInTheDocument();
    expect(screen.getByText('2 phases: Plan → Build')).toBeInTheDocument();
    expect(screen.queryByLabelText('Name')).not.toBeInTheDocument();
  });

  it('deletes a workflow from the list', async () => {
    vi.mocked(api.deleteWorkflow).mockResolvedValue(undefined);
    const user = userEvent.setup();
    const { onChange } = renderModal([ship]);

    await user.click(screen.getByRole('button', { name: 'Delete Ship it' }));

    expect(api.deleteWorkflow).toHaveBeenCalledWith('w-1');
    expect(onChange).toHaveBeenCalledWith([]);
  });

  it('opens the form from New workflow, and comes back to the list', async () => {
    const user = userEvent.setup();
    renderModal([ship]);

    await user.click(screen.getByRole('button', { name: /New workflow/ }));

    expect(screen.getByRole('dialog', { name: 'Create workflow' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /New workflow/ })).not.toBeInTheDocument();
    expect(screen.getByLabelText('Name')).toHaveValue('');

    await user.click(screen.getByRole('button', { name: /All workflows/ }));

    expect(screen.getByRole('dialog', { name: 'Workflows' })).toBeInTheDocument();
  });

  it('goes straight to the form when there is nothing to list, and closes on Escape', async () => {
    const user = userEvent.setup();
    const { onClose } = renderModal();

    expect(screen.getByRole('dialog', { name: 'Create workflow' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /All workflows/ })).not.toBeInTheDocument();

    await user.keyboard('{Escape}');

    expect(onClose).toHaveBeenCalled();
  });
});

describe('WorkflowsModal form', () => {
  it('creates a workflow with its phases, gates and scope, then shows the list', async () => {
    const saved = { ...ship, id: 'w-9' };
    vi.mocked(api.saveWorkflow).mockResolvedValue(saved);
    const user = userEvent.setup();
    const { onChange } = renderModal();

    await user.type(screen.getByLabelText('Name'), 'Ship it');
    await user.type(screen.getByLabelText('Scope (optional)'), 'Only app/');
    await user.type(screen.getByLabelText('Phase name'), 'Plan');
    await user.type(screen.getByLabelText('Instructions'), 'Write the plan.');
    await user.click(screen.getByRole('button', { name: /Add a phase/ }));
    await user.type(phase(2).getByLabelText('Phase name'), 'Build');
    await user.type(phase(2).getByLabelText('Instructions'), 'Build it.');
    await user.selectOptions(phase(2).getByLabelText('Gate before the next phase'), 'Run verification command (must pass)');
    await user.type(phase(2).getByLabelText(/Verification command/), 'python3 -m pytest');
    await user.click(screen.getByRole('button', { name: 'Create workflow' }));

    expect(api.saveWorkflow).toHaveBeenCalledWith({ name: 'Ship it', description: '', scope: 'Only app/', phases: ship.phases, max_changed_lines: null }, undefined);
    expect(onChange).toHaveBeenCalledWith([saved]);
    expect(await screen.findByRole('dialog', { name: 'Workflows' })).toBeInTheDocument();
  });

  it('offers the three gates in plain words', async () => {
    renderModal();

    expect(within(screen.getByLabelText('Gate before the next phase')).getAllByRole('option').map(option => option.textContent)).toEqual([
      'No gate (proceed immediately)', 'User approval required', 'Run verification command (must pass)',
    ]);
  });

  it('edits an existing workflow and saves the change under its id', async () => {
    vi.mocked(api.saveWorkflow).mockImplementation(async workflow => ({ ...workflow, id: 'w-1' }));
    const user = userEvent.setup();
    const { onChange } = renderModal([ship]);

    await user.click(screen.getByRole('button', { name: 'Edit Ship it' }));

    expect(screen.getByRole('dialog', { name: 'Edit workflow' })).toBeInTheDocument();
    expect(screen.getByLabelText('Name')).toHaveValue('Ship it');
    expect(phase(2).getByLabelText(/Verification command/)).toHaveValue('python3 -m pytest');

    await user.selectOptions(phase(1).getByLabelText('Gate before the next phase'), 'approval');
    await user.click(screen.getByRole('button', { name: 'Save changes' }));

    expect(vi.mocked(api.saveWorkflow).mock.calls[0][1]).toBe('w-1');
    expect(vi.mocked(api.saveWorkflow).mock.calls[0][0].phases[0]).toEqual({ name: 'Plan', instructions: 'Write the plan.', gate: 'approval', command: null });
    await vi.waitFor(() => expect(onChange).toHaveBeenCalled());
    expect(onChange.mock.calls[0][0][0].phases[0].gate).toBe('approval');
  });

  it('reorders phases with the arrows and by dragging, and always keeps one', async () => {
    const user = userEvent.setup();
    renderModal([ship]);
    await user.click(screen.getByRole('button', { name: 'Edit Ship it' }));

    await user.click(screen.getByRole('button', { name: 'Move phase 2 up' }));

    expect(names()).toEqual(['Build', 'Plan']);
    expect(screen.getByRole('button', { name: 'Move phase 1 up' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Move phase 2 down' })).toBeDisabled();

    fireEvent.dragStart(screen.getByRole('group', { name: 'Phase 2' }));
    fireEvent.dragOver(screen.getByRole('group', { name: 'Phase 1' }));
    fireEvent.drop(screen.getByRole('group', { name: 'Phase 1' }));

    expect(names()).toEqual(['Plan', 'Build']);

    await user.click(screen.getByRole('button', { name: 'Remove phase 2' }));

    expect(names()).toEqual(['Plan']);
    expect(screen.getByRole('button', { name: 'Remove phase 1' })).toBeDisabled();
  });

  it('drops the command when the gate is no longer a command', async () => {
    vi.mocked(api.saveWorkflow).mockImplementation(async workflow => ({ ...workflow, id: 'w-1' }));
    const user = userEvent.setup();
    renderModal([ship]);
    await user.click(screen.getByRole('button', { name: 'Edit Ship it' }));

    await user.selectOptions(phase(2).getByLabelText('Gate before the next phase'), 'none');

    expect(phase(2).queryByLabelText(/Verification command/)).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Save changes' }));

    expect(vi.mocked(api.saveWorkflow).mock.calls[0][0].phases[1].command).toBeNull();
  });

  it('shows why a save failed, keeps what was typed and stays on the form', async () => {
    vi.mocked(api.saveWorkflow).mockRejectedValue(new Error('every phase needs its own name'));
    const user = userEvent.setup();
    const { onChange } = renderModal([ship]);
    await user.click(screen.getByRole('button', { name: 'Edit Ship it' }));

    await user.click(screen.getByRole('button', { name: 'Save changes' }));

    expect(await screen.findByText('every phase needs its own name')).toBeInTheDocument();
    expect(screen.getByLabelText('Name')).toHaveValue('Ship it');
    expect(onChange).not.toHaveBeenCalled();
  });

  it('sets a change limit with the slider, and saves no limit when it is at zero', async () => {
    vi.mocked(api.saveWorkflow).mockImplementation(async workflow => ({ ...workflow, id: 'w-1' }));
    const user = userEvent.setup();
    renderModal([{ ...ship, max_changed_lines: 300 }]);
    await user.click(screen.getByRole('button', { name: 'Edit Ship it' }));
    const slider = screen.getByRole('slider', { name: 'Change limit' });

    expect(slider).toHaveValue('300');
    expect(screen.getByText(/Change limit: 300 lines/)).toBeInTheDocument();

    fireEvent.change(slider, { target: { value: '150' } });
    await user.click(screen.getByRole('button', { name: 'Save changes' }));

    expect(vi.mocked(api.saveWorkflow).mock.calls[0][0].max_changed_lines).toBe(150);

    await user.click(screen.getByRole('button', { name: 'Edit Ship it' }));
    fireEvent.change(screen.getByRole('slider', { name: 'Change limit' }), { target: { value: '0' } });

    expect(screen.getByText(/Change limit: no limit/)).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Save changes' }));

    expect(vi.mocked(api.saveWorkflow).mock.calls[1][0].max_changed_lines).toBeNull();
  });
});
