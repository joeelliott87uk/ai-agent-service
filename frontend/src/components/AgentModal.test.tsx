import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import AgentModal from './AgentModal';
import * as api from '../api';
import type { Agent, Model } from '../api';

vi.mock('../api', async importOriginal => ({
  ...(await importOriginal<typeof import('../api')>()),
  getTools: vi.fn(),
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
    await user.selectOptions(screen.getByLabelText('Model'), 'big-model');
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
