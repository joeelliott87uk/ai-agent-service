import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import SwarmSettingsModal from './SwarmSettingsModal';
import * as api from '../api';
import type { SwarmSettings } from '../api';

vi.mock('../api', async importOriginal => ({
  ...(await importOriginal<typeof import('../api')>()),
  getSwarmSettings: vi.fn(),
  saveSwarmSettings: vi.fn(),
}));

const defaults: SwarmSettings = {
  enabled: true, confirm: true, max_helpers: 3, max_depth: 1, helper_budget_dollars: 2, helper_steps: 40, team_enabled: true, max_parts: 6, check_rounds: 2,
};

beforeEach(() => {
  vi.mocked(api.getSwarmSettings).mockResolvedValue(defaults);
  vi.mocked(api.saveSwarmSettings).mockReset();
});

describe('SwarmSettingsModal', () => {
  it('shows the limits as they are and saves the ones that were changed', async () => {
    vi.mocked(api.saveSwarmSettings).mockImplementation(async settings => settings);
    const user = userEvent.setup();
    const onClose = vi.fn();
    render(<SwarmSettingsModal onClose={onClose} />);

    expect(await screen.findByLabelText('Helpers one job may recruit')).toHaveValue(3);
    expect(screen.getByLabelText('Ask me before each helper or builder starts')).toBeChecked();

    fireEvent.change(screen.getByLabelText('Helpers one job may recruit'), { target: { value: '6' } });
    fireEvent.change(screen.getByLabelText('Most one helper or builder may spend (US dollars)'), { target: { value: '0.5' } });
    await user.click(screen.getByLabelText('Ask me before each helper or builder starts'));
    await user.click(screen.getByLabelText('Autonomous agents may lead a team of builders'));
    await user.click(screen.getByRole('button', { name: 'Save' }));

    expect(api.saveSwarmSettings).toHaveBeenCalledWith({ ...defaults, max_helpers: 6, helper_budget_dollars: 0.5, confirm: false, team_enabled: false });
    await vi.waitFor(() => expect(onClose).toHaveBeenCalled());
  });

  it('says why a save failed and stays open', async () => {
    vi.mocked(api.saveSwarmSettings).mockRejectedValue(new Error('max_helpers: Input should be less than or equal to 20'));
    const user = userEvent.setup();
    const onClose = vi.fn();
    render(<SwarmSettingsModal onClose={onClose} />);

    await user.click(await screen.findByRole('button', { name: 'Save' }));

    expect(await screen.findByText(/less than or equal to 20/)).toBeInTheDocument();
    expect(onClose).not.toHaveBeenCalled();
  });

  it('says so when the settings cannot be loaded, and shows no form', async () => {
    vi.mocked(api.getSwarmSettings).mockRejectedValue(new Error('offline'));
    render(<SwarmSettingsModal onClose={vi.fn()} />);

    expect(await screen.findByText('Could not load the settings')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Save' })).not.toBeInTheDocument();
  });
});
