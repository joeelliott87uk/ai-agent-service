import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from '../api';
import SecretsModal from './SecretsModal';

vi.mock('../api', async () => ({ ...(await vi.importActual<typeof api>('../api')), getSecrets: vi.fn(), saveSecret: vi.fn(), deleteSecret: vi.fn() }));

const saved = [{ name: 'STRIPE_SECRET_KEY', updated_at: '2026-12-14T21:00:00+00:00' }];

beforeEach(() => {
  vi.mocked(api.getSecrets).mockResolvedValue(saved);
  vi.mocked(api.saveSecret).mockResolvedValue([...saved, { name: 'APP_SECRET', updated_at: '2026-12-14T21:05:00+00:00' }]);
  vi.mocked(api.deleteSecret).mockResolvedValue([]);
});

describe('the secrets window', () => {
  it('lists the names that are saved and never a value', async () => {
    render(<SecretsModal onClose={vi.fn()} />);

    expect(await screen.findByText('STRIPE_SECRET_KEY')).toBeInTheDocument();
    expect(screen.getByLabelText('Value')).toHaveAttribute('type', 'password');
    expect(screen.getByLabelText('Value')).toHaveValue('');
  });

  it('saves a new secret under a name in capitals and clears what was typed', async () => {
    const user = userEvent.setup();
    render(<SecretsModal onClose={vi.fn()} />);
    await screen.findByText('STRIPE_SECRET_KEY');

    await user.type(screen.getByLabelText('Name'), 'app_secret');
    await user.type(screen.getByLabelText('Value'), 'hunter2-long-enough');
    await user.click(screen.getByRole('button', { name: 'Save secret' }));

    expect(api.saveSecret).toHaveBeenCalledWith('APP_SECRET', 'hunter2-long-enough');
    expect(await screen.findByText('APP_SECRET')).toBeInTheDocument();
    expect(screen.getByLabelText('Value')).toHaveValue('');
    expect(screen.queryByText('hunter2-long-enough')).not.toBeInTheDocument();
  });

  it('deletes a secret', async () => {
    const user = userEvent.setup();
    render(<SecretsModal onClose={vi.fn()} />);

    await user.click(await screen.findByRole('button', { name: 'Delete STRIPE_SECRET_KEY' }));

    expect(api.deleteSecret).toHaveBeenCalledWith('STRIPE_SECRET_KEY');
    expect(await screen.findByText('No secrets yet.')).toBeInTheDocument();
  });

  it('says why a save was refused', async () => {
    vi.mocked(api.saveSecret).mockRejectedValue(new Error("A secret's value must be between 6 and 8000 characters."));
    const user = userEvent.setup();
    render(<SecretsModal onClose={vi.fn()} />);
    await screen.findByText('STRIPE_SECRET_KEY');

    await user.type(screen.getByLabelText('Name'), 'X');
    await user.type(screen.getByLabelText('Value'), 'abc');
    await user.click(screen.getByRole('button', { name: 'Save secret' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('between 6 and 8000 characters');
  });
});
