import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import AgentModal from './AgentModal';
import * as api from '../api';
import type { Agent, Model } from '../api';

vi.mock('../api', async importOriginal => ({
  ...(await importOriginal<typeof import('../api')>()),
  getTools: vi.fn(),
  getSuggestion: vi.fn(),
}));

const tools = [
  { name: 'read_file', description: 'Read text files from the workspace folder.', requires: 'tool_use' },
  { name: 'generate_image', description: 'Generate an image and show it in the chat.', requires: 'image_generation' },
];

const capable: Model = { id: 'big-model', provider: 'a', kind: 'chat', capabilities: ['image_generation', 'tool_use'] };
const limited: Model = { id: 'small-model', provider: 'b', kind: 'chat', capabilities: ['tool_use'] };

function existingAgent(model_id: string, toolNames: string[]): Agent {
  return {
    id: '1', name: 'Atlas', description: '', gender: 'female', model_id,
    voice_id: null, headshot: '/media/headshots/a.png', system_prompt: 'Be precise.', tools: toolNames,
  };
}

function renderModal(agent: Agent | null, onSave = vi.fn().mockResolvedValue(undefined)) {
  render(<AgentModal agent={agent} models={[capable, limited]} onSave={onSave} onClose={vi.fn()} />);
  return onSave;
}

beforeEach(() => {
  vi.mocked(api.getTools).mockResolvedValue(tools);
  vi.mocked(api.getSuggestion).mockResolvedValue({ pick: null, confident: false, basis: 'No benchmark runs yet.' });
});

describe('AgentModal tools', () => {
  it('shows every tool and has them all on for an existing agent that has them', async () => {
    renderModal(existingAgent('big-model', ['read_file', 'generate_image']));

    expect(await screen.findByLabelText(/read_file/)).toBeChecked();
    expect(screen.getByLabelText(/generate_image/)).toBeChecked();
  });

  it('saves the tools that are left ticked', async () => {
    const user = userEvent.setup();
    const onSave = renderModal(existingAgent('big-model', ['read_file', 'generate_image']));

    await user.click(await screen.findByLabelText(/generate_image/));
    await user.click(screen.getByRole('button', { name: 'Save changes' }));

    expect(onSave).toHaveBeenCalledWith(expect.objectContaining({ tools: ['read_file'] }));
  });

  it('lets the server choose the default tools for a new agent that was not changed', async () => {
    const user = userEvent.setup();
    const onSave = renderModal(null);

    await screen.findByLabelText(/read_file/);
    await user.type(screen.getByLabelText('Name'), 'Atlas');
    await user.selectOptions(screen.getByLabelText('Gender'), 'female');
    await user.click(screen.getByRole('button', { name: 'Model' }));
    await user.click(screen.getByRole('option', { name: 'big-model' }));
    await user.type(screen.getByLabelText('System prompt'), 'Be precise.');
    await user.click(screen.getByRole('button', { name: 'Create agent' }));

    expect(onSave.mock.calls[0][0].tools).toBeUndefined();
  });

  it('disables a tool the chosen model cannot support', async () => {
    renderModal(existingAgent('small-model', ['read_file', 'generate_image']));

    const image = await screen.findByLabelText(/generate_image/);

    expect(image).toBeDisabled();
    expect(screen.getByLabelText(/read_file/)).toBeEnabled();
    expect(screen.getByText(/not supported by this model/)).toBeInTheDocument();
  });
});

function suggestion(model: string, confident: boolean) {
  return {
    pick: { model, reasoning: null, runs: 5, passed: 4, pass_rate: 0.8, cost_per_finished: 0.06 },
    confident,
    basis: 'Cheapest per finished job: 4 of 5 passed.',
  };
}

describe('AgentModal model suggestion', () => {
  it('marks the suggested model, says why, and switches to it when asked', async () => {
    vi.mocked(api.getSuggestion).mockResolvedValue(suggestion('small-model', true));
    const user = userEvent.setup();
    renderModal(existingAgent('big-model', ['read_file']));

    const hint = await screen.findByTestId('modelSuggestion');

    expect(hint).toHaveTextContent('Suggested: small-model. Cheapest per finished job: 4 of 5 passed.');
    await user.click(screen.getByRole('button', { name: 'Model' }));
    expect(screen.getByRole('option', { name: 'small-model (suggested)' })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    expect(api.getSuggestion).toHaveBeenCalledWith('small');

    await user.click(screen.getByRole('button', { name: 'Use it' }));

    expect(screen.getByRole('button', { name: 'Model' })).toHaveTextContent('small-model');
    expect(screen.queryByRole('button', { name: 'Use it' })).not.toBeInTheDocument();
  });

  it('says when a suggestion rests on early results', async () => {
    vi.mocked(api.getSuggestion).mockResolvedValue(suggestion('small-model', false));
    renderModal(existingAgent('big-model', ['read_file']));

    expect(await screen.findByTestId('modelSuggestion')).toHaveTextContent('Suggested: small-model (early results).');
  });

  it('asks about bigger jobs once the agent is autonomous', async () => {
    const user = userEvent.setup();
    renderModal(existingAgent('big-model', ['read_file']));

    await user.click(await screen.findByLabelText(/Autonomous mode/));

    await vi.waitFor(() => expect(api.getSuggestion).toHaveBeenLastCalledWith('medium'));
  });

  it('saves the adult content setting and says when the chosen model does not allow it', async () => {
    const user = userEvent.setup();
    const onSave = vi.fn().mockResolvedValue(undefined);
    render(<AgentModal agent={existingAgent('big-model', ['read_file'])} models={[{ ...capable, adult: false }, limited]} onSave={onSave} onClose={vi.fn()} />);

    const box = await screen.findByLabelText(/Adult content/);
    expect(box).not.toBeChecked();
    expect(screen.queryByText(/does not allow it/)).not.toBeInTheDocument();

    await user.click(box);
    expect(screen.getByText(/The model chosen does not allow it/)).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Save changes' }));
    expect(onSave).toHaveBeenCalledWith(expect.objectContaining({ adult: true }));
  });

  it('shows no suggestion when there is none, when the model is not on offer, or when the request fails', async () => {
    vi.mocked(api.getSuggestion).mockResolvedValue(suggestion('a-model-not-listed', true));
    renderModal(existingAgent('big-model', ['read_file']));
    await screen.findByLabelText(/read_file/);

    expect(screen.queryByTestId('modelSuggestion')).not.toBeInTheDocument();
  });

  it('carries on without a suggestion when the request fails', async () => {
    vi.mocked(api.getSuggestion).mockRejectedValue(new Error('offline'));
    renderModal(existingAgent('big-model', ['read_file']));
    await screen.findByLabelText(/read_file/);

    expect(screen.queryByTestId('modelSuggestion')).not.toBeInTheDocument();
  });
});
