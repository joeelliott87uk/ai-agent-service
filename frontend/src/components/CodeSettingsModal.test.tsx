import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import CodeSettingsModal from './CodeSettingsModal';
import * as api from '../api';
import { CODE_DEFAULTS } from '../api';

vi.mock('../api', async importOriginal => ({ ...(await importOriginal<typeof import('../api')>()), getModels: vi.fn() }));

const models = [{ id: 'fable-5-2', provider: 'anthropic', kind: 'chat', capabilities: [] }, { id: 'gpt-astra', provider: 'openai', kind: 'chat', capabilities: [] }];

beforeEach(() => {
  vi.mocked(api.getModels).mockReset().mockResolvedValue(models);
});

describe('a model\'s help in the editor, in its settings', () => {
  it('offers every chat model from any provider, and suggestions only once one is chosen', async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<CodeSettingsModal settings={CODE_DEFAULTS} onChange={onChange} onClose={vi.fn()} />);

    const pick = screen.getByRole('combobox', { name: 'Model that helps in the editor' });

    expect(await screen.findByRole('option', { name: 'gpt-astra' })).toBeInTheDocument();
    expect(api.getModels).toHaveBeenCalledWith('chat');
    expect(pick).toHaveValue('');
    expect(screen.getByRole('checkbox', { name: 'Suggest as I type' })).toBeDisabled();
    expect(screen.getByText(/Each suggestion is a paid question to that model/)).toBeInTheDocument();

    await user.selectOptions(pick, 'fable-5-2');

    expect(onChange).toHaveBeenCalledWith({ ...CODE_DEFAULTS, assist_model: 'fable-5-2', suggest: false });  // choosing a model does not turn suggestions on
  });

  it('turns suggestions on when asked, and off again when the model is taken away', async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    const chosen = { ...CODE_DEFAULTS, assist_model: 'old-model', suggest: false };
    const { rerender } = render(<CodeSettingsModal settings={chosen} onChange={onChange} onClose={vi.fn()} />);

    expect(screen.getByRole('option', { name: 'old-model' })).toBeInTheDocument();  // still shown though it is not in the list

    await user.click(screen.getByRole('checkbox', { name: 'Suggest as I type' }));

    expect(onChange).toHaveBeenLastCalledWith({ ...chosen, suggest: true });

    rerender(<CodeSettingsModal settings={{ ...chosen, suggest: true }} onChange={onChange} onClose={vi.fn()} />);
    await user.selectOptions(screen.getByRole('combobox', { name: 'Model that helps in the editor' }), '');

    expect(onChange).toHaveBeenLastCalledWith({ ...chosen, assist_model: '', suggest: false });
  });

  it('turns formatting on save on', async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<CodeSettingsModal settings={CODE_DEFAULTS} onChange={onChange} onClose={vi.fn()} />);

    await user.click(screen.getByRole('checkbox', { name: 'Format a file when I save it with Ctrl+S' }));

    expect(onChange).toHaveBeenCalledWith({ ...CODE_DEFAULTS, format_on_save: true });
  });
});
