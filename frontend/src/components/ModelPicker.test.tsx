import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import ModelPicker from './ModelPicker';
import type { Model } from '../api';

const models: Model[] = [
  { id: 'big-model', provider: 'a', kind: 'chat', capabilities: [] },
  { id: 'small-model', provider: 'b', kind: 'chat', capabilities: [] },
  { id: 'small-model-2026-01-01', provider: 'b', kind: 'chat', capabilities: [] },
];

const many: Model[] = Array.from({ length: 120 }, (_, n) => ({ id: `maker/model-${n}`, provider: 'router', kind: 'chat', capabilities: [] }));

async function opened(props: Partial<Parameters<typeof ModelPicker>[0]> = {}) {
  const user = userEvent.setup();
  const onChange = vi.fn();
  render(<ModelPicker models={models} value="big-model" onChange={onChange} {...props} />);
  await user.click(screen.getByRole('button', { name: 'Model' }));

  return { user, onChange };
}

describe('ModelPicker', () => {
  it('shows the model in use and lists nothing until it is opened', () => {
    render(<ModelPicker models={models} value="big-model" onChange={vi.fn()} />);

    expect(screen.getByRole('button', { name: 'Model' })).toHaveTextContent('big-model');
    expect(screen.queryByRole('option')).not.toBeInTheDocument();
  });

  it('marks the suggested model and no other', async () => {
    await opened({ suggested: 'small-model' });

    expect(screen.getByRole('option', { name: 'small-model (suggested)' })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'big-model' })).toHaveAttribute('aria-selected', 'true');
  });

  it('reports the model chosen and closes', async () => {
    const { user, onChange } = await opened();

    expect(screen.queryByText(/suggested/)).not.toBeInTheDocument();

    await user.click(screen.getByRole('option', { name: 'small-model' }));

    expect(onChange).toHaveBeenCalledWith('small-model');
    expect(screen.queryByRole('option')).not.toBeInTheDocument();
  });

  it('narrows the list as you type, by any words of the name or the provider, and takes the first with Enter', async () => {
    const { user, onChange } = await opened({ models: [...models, ...many] });

    await user.type(screen.getByLabelText('Search models'), 'router 11');

    expect(screen.getAllByRole('option').map(option => option.textContent)).toEqual(['maker/model-11', ...Array.from({ length: 10 }, (_, n) => `maker/model-11${n}`)]);

    await user.keyboard('{ArrowDown}{Enter}');

    expect(onChange).toHaveBeenCalledWith('maker/model-110');
  });

  it('shows a first screenful of a long list and says how many more there are', async () => {
    await opened({ models: many, value: 'maker/model-0' });

    expect(screen.getAllByRole('option')).toHaveLength(50);
    expect(screen.getByText('70 more. Type more of the name to narrow it down.')).toBeInTheDocument();
    expect(screen.getByPlaceholderText('Search 120 models')).toHaveFocus();
  });

  it('says when nothing matches, and closes on Escape without changing anything', async () => {
    const { user, onChange } = await opened();

    await user.type(screen.getByLabelText('Search models'), 'zzz');
    expect(screen.getByText('No model matches.')).toBeInTheDocument();

    await user.keyboard('{Escape}');

    expect(screen.queryByLabelText('Search models')).not.toBeInTheDocument();
    expect(onChange).not.toHaveBeenCalled();
  });

  it('hides dated versions unless one is in use or they are asked for', async () => {
    const { user } = await opened();

    expect(screen.queryByRole('option', { name: 'small-model-2026-01-01' })).not.toBeInTheDocument();

    await user.keyboard('{Escape}');
  });

  it('shows dated versions when asked, and a model that is gone as unavailable', async () => {
    await opened({ showDated: true, value: 'gone-model' });

    expect(screen.getByRole('option', { name: 'small-model-2026-01-01' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Model' })).toHaveTextContent('gone-model (unavailable)');
  });
});
