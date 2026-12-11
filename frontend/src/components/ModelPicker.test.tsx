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

describe('ModelPicker', () => {
  it('marks the suggested model and no other', () => {
    render(<ModelPicker models={models} value="big-model" disabled={false} suggested="small-model" onChange={vi.fn()} />);

    expect(screen.getByRole('option', { name: 'small-model (suggested)' })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'big-model' })).toBeInTheDocument();
  });

  it('marks nothing when there is no suggestion, and still reports the model chosen', async () => {
    const onChange = vi.fn();
    render(<ModelPicker models={models} value="big-model" disabled={false} onChange={onChange} />);

    expect(screen.queryByText(/suggested/)).not.toBeInTheDocument();

    await userEvent.setup().selectOptions(screen.getByLabelText('Model'), 'small-model');

    expect(onChange).toHaveBeenCalledWith('small-model');
  });

  it('hides dated versions unless one is in use', () => {
    render(<ModelPicker models={models} value="big-model" disabled={false} onChange={vi.fn()} />);

    expect(screen.queryByRole('option', { name: 'small-model-2026-01-01' })).not.toBeInTheDocument();
  });
});
