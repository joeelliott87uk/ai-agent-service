import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import SwarmSettingsModal from './SwarmSettingsModal';
import * as api from '../api';
import type { SwarmSettings } from '../api';

vi.mock('../api', async importOriginal => ({
  ...(await importOriginal<typeof import('../api')>()),
  getSwarmSettings: vi.fn(),
  getModels: vi.fn(),
  saveSwarmSettings: vi.fn(),
}));

const defaults: SwarmSettings = {
  enabled: true, confirm: true, max_helpers: 3, max_depth: 1, helper_budget_dollars: 2, helper_steps: 40, team_enabled: true, max_parts: 6, check_rounds: 2, builders_at_once: 3,
  job_budget_dollars: 20, spend_check_dollars: 0, helper_own_workspace: true, checker_model: '', images_without_asking: 1, image_model: '',
};

beforeEach(() => {
  vi.mocked(api.getSwarmSettings).mockResolvedValue(defaults);
  vi.mocked(api.getModels).mockImplementation(async kind => (kind === 'image'
    ? [{ id: 'nano-banana-2.21', provider: 'google', kind: 'image', capabilities: [] }]
    : [{ id: 'cheap', provider: 'p', kind: 'chat', capabilities: [] }, { id: 'strong', provider: 'p', kind: 'chat', capabilities: [] }]));
  vi.mocked(api.saveSwarmSettings).mockReset();
});

describe('SwarmSettingsModal', () => {
  it('shows the limits as they are and saves the ones that were changed', async () => {
    vi.mocked(api.saveSwarmSettings).mockImplementation(async settings => settings);
    const user = userEvent.setup();
    const onClose = vi.fn();
    render(<SwarmSettingsModal onClose={onClose} />);

    expect(await screen.findByLabelText('Helpers one job may use')).toHaveValue(3);
    expect(screen.getByLabelText('Ask me before each helper or builder starts')).toBeChecked();

    fireEvent.change(screen.getByLabelText('Helpers one job may use'), { target: { value: '6' } });
    fireEvent.change(screen.getByLabelText('Most one helper or builder may spend (US dollars)'), { target: { value: '0.5' } });
    expect(screen.getByLabelText('Builders working at the same time')).toHaveValue(3);
    fireEvent.change(screen.getByLabelText('Builders working at the same time'), { target: { value: '5' } });
    await user.click(screen.getByLabelText('Ask me before each helper or builder starts'));
    await user.click(screen.getByLabelText('Autonomous agents may lead a team of builders'));
    fireEvent.change(screen.getByLabelText('Budget for one job (US dollars). The job stops there until you resume it'), { target: { value: '7.5' } });
    fireEvent.change(screen.getByLabelText('Ask me each time a job has spent another (US dollars, 0 for never)'), { target: { value: '2' } });
    await user.click(screen.getByLabelText('Helpers work in their own copy, so they can work at the same time'));
    await user.selectOptions(screen.getByLabelText('Model that checks every part'), 'strong');
    await user.selectOptions(await screen.findByLabelText('Model that makes images'), 'nano-banana-2.21');
    fireEvent.change(screen.getByLabelText('Images a job may make before it must ask for a number'), { target: { value: '0' } });
    await user.click(screen.getByRole('button', { name: 'Save' }));

    expect(api.saveSwarmSettings).toHaveBeenCalledWith({
      ...defaults, max_helpers: 6, helper_budget_dollars: 0.5, confirm: false, team_enabled: false, builders_at_once: 5,
      job_budget_dollars: 7.5, spend_check_dollars: 2, helper_own_workspace: false, checker_model: 'strong', images_without_asking: 0, image_model: 'nano-banana-2.21',
    });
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

  it('keeps a checker model that is no longer listed, so saving does not change it', async () => {
    vi.mocked(api.getSwarmSettings).mockResolvedValue({ ...defaults, checker_model: 'retired' });
    render(<SwarmSettingsModal onClose={vi.fn()} />);

    expect(await screen.findByLabelText('Model that checks every part')).toHaveValue('retired');
    expect(screen.getByRole('option', { name: 'The model that built the part' })).toBeInTheDocument();
  });
});
