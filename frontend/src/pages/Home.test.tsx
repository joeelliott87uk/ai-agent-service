import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import Home from './Home';
import * as api from '../api';
import type { Agent } from '../api';

vi.mock('../api', async importOriginal => ({
  ...(await importOriginal<typeof import('../api')>()),
  getAgents: vi.fn(),
  getChat: vi.fn(),
}));

function agent(id: string, name: string): Agent {
  return {
    id, name, description: `${name} description`, gender: 'female',
    model_id: 'm', voice_id: null, headshot: '', system_prompt: 'x', tools: [],
  };
}

const luna = agent('1', 'Luna');
const miles = agent('2', 'Miles');

function renderHome(path = '/') {
  render(<MemoryRouter initialEntries={[path]}><Home /></MemoryRouter>);
}

async function send(user: ReturnType<typeof userEvent.setup>, name: string, text: string) {
  await user.type(await screen.findByPlaceholderText(`Message ${name}...`), text);
  await user.click(screen.getByRole('button', { name: 'Send' }));
}

beforeEach(() => {
  vi.mocked(api.getAgents).mockResolvedValue([luna, miles]);
});

describe('Home', () => {
  it('opens the agent named in the address, or the first agent', async () => {
    renderHome('/?agent=2');

    expect(await screen.findByPlaceholderText('Message Miles...')).toBeInTheDocument();
  });

  it('sends a message to the agent and renders the reply as markdown', async () => {
    vi.mocked(api.getChat).mockResolvedValue({ text: 'This is **bold**', image: null });
    const user = userEvent.setup();
    renderHome();

    await send(user, 'Luna', 'hello');

    expect(await screen.findByText('bold')).toContainHTML('<strong>bold</strong>');
    expect(api.getChat).toHaveBeenCalledWith('hello', [], '1');
  });

  it('does not send a failed exchange back to the model', async () => {
    vi.mocked(api.getChat)
      .mockRejectedValueOnce(new Error('That message is too long to send.'))
      .mockResolvedValueOnce({ text: 'Fine', image: null });
    const user = userEvent.setup();
    renderHome();

    await send(user, 'Luna', 'a huge paste');
    expect(await screen.findByText('That message is too long to send.')).toBeInTheDocument();

    await send(user, 'Luna', 'a normal message');
    await screen.findByText('Fine');

    expect(vi.mocked(api.getChat).mock.calls[1]).toEqual(['a normal message', [], '1']);
  });
});