import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import AgentPicker from './AgentPicker';
import type { Agent } from '../api';

function agent(id: string, name: string, description: string): Agent {
  return {
    id, name, description, gender: 'female', model_id: 'm', voice_id: null, headshot: '', system_prompt: 'x', tools: [],
  };
}

const luna = agent('1', 'Luna', 'A friendly assistant');
const miles = agent('2', 'Miles', 'A wildcard');

describe('AgentPicker', () => {
  it('filters agents by what you type and selects the one you click', async () => {
    const onSelect = vi.fn();
    const user = userEvent.setup();
    render(<AgentPicker agents={[luna, miles]} selected={luna} onSelect={onSelect} />);

    await user.click(screen.getByRole('button', { name: /luna/i }));
    await user.type(screen.getByPlaceholderText('Search agents...'), 'wild');

    expect(screen.queryByText('A friendly assistant')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /miles/i }));

    expect(onSelect).toHaveBeenCalledWith(miles);
  });

  it('says so when nothing matches', async () => {
    const user = userEvent.setup();
    render(<AgentPicker agents={[luna]} selected={luna} onSelect={vi.fn()} />);

    await user.click(screen.getByRole('button', { name: /luna/i }));
    await user.type(screen.getByPlaceholderText('Search agents...'), 'zzz');

    expect(screen.getByText('No agents found')).toBeInTheDocument();
  });
});