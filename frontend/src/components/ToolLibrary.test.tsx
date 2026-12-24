import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import ToolLibrary from './ToolLibrary';
import * as api from '../api';
import type { CatalogEntry, ToolServer } from '../api';

vi.mock('../api', async importOriginal => ({
  ...(await importOriginal<typeof import('../api')>()),
  getToolServers: vi.fn(), getToolCatalog: vi.fn(), connectToolServer: vi.fn(), checkToolServer: vi.fn(), switchToolServer: vi.fn(), deleteToolServer: vi.fn(), saveToolServer: vi.fn(),
}));

const hostinger: CatalogEntry = { name: 'hostinger', title: 'Hostinger', url: 'https://mcp.hostinger.com', about: 'Hosting, domains, DNS and servers.', connected_as: null };
const stripe: CatalogEntry = { name: 'stripe', title: 'Stripe', url: 'https://mcp.stripe.com', about: 'Payments, customers and invoices.', connected_as: 'stripe' };
const connected: ToolServer = { name: 'stripe', command: '', secrets: [], url: 'https://mcp.stripe.com', enabled: true, signed_in: true };
const waitingFor: ToolServer = { name: 'hostinger', command: '', secrets: [], url: 'https://mcp.hostinger.com', enabled: true, signed_in: false };
const tools = [{ name: 'list_sites', kind: 'read' as const }, { name: 'delete_site', kind: 'destroy' as const }];
const opened = vi.fn();

beforeEach(() => {
  vi.mocked(api.getToolServers).mockReset().mockResolvedValue([connected]);
  vi.mocked(api.getToolCatalog).mockReset().mockResolvedValue([hostinger, stripe]);
  vi.mocked(api.connectToolServer).mockReset();
  vi.mocked(api.checkToolServer).mockReset().mockResolvedValue(tools);
  vi.mocked(api.switchToolServer).mockReset().mockResolvedValue([{ ...connected, enabled: false }]);
  vi.mocked(api.deleteToolServer).mockReset().mockResolvedValue([]);
  vi.mocked(api.saveToolServer).mockReset().mockResolvedValue([connected]);
  opened.mockReset();
  vi.stubGlobal('open', opened);
});

describe('the MCP library', () => {
  it('lists what is connected and the services that can be, with the ones connected already', async () => {
    render(<ToolLibrary onClose={vi.fn()} />);

    const mine = within(await screen.findByRole('list', { name: 'Connected tool servers' }));

    expect(await mine.findByText('stripe')).toBeInTheDocument();
    expect(mine.getByText('https://mcp.stripe.com')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Stripe is connected' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Connect Hostinger' })).toBeEnabled();
  });

  it('connects a service with one press: its sign-in page opens, and it is here when that is done', async () => {
    const user = userEvent.setup();
    vi.mocked(api.connectToolServer).mockResolvedValue({ name: 'hostinger', connected: false, sign_in: 'https://auth.hostinger.com/authorize?state=x' });
    render(<ToolLibrary onClose={vi.fn()} />);

    vi.mocked(api.getToolServers).mockResolvedValue([waitingFor, connected]);
    await user.click(await screen.findByRole('button', { name: 'Connect Hostinger' }));

    expect(api.connectToolServer).toHaveBeenCalledWith('https://mcp.hostinger.com', 'hostinger', null, null);
    expect(opened).toHaveBeenCalledWith('https://auth.hostinger.com/authorize?state=x', 'tool-server-sign-in', expect.any(String));
    expect(await screen.findByRole('status')).toHaveTextContent('Sign in to hostinger in the window that opened.');
    expect(screen.getByRole('link', { name: 'open its sign-in page' })).toHaveAttribute('href', 'https://auth.hostinger.com/authorize?state=x');

    vi.mocked(api.getToolServers).mockResolvedValue([{ ...waitingFor, signed_in: true }, connected]);
    window.dispatchEvent(new MessageEvent('message', { origin: window.location.origin, data: { mcp: 'hostinger', connected: true } }));  // the sign-in window says it is done

    expect(await screen.findByText('Working: 2 tools, 1 of them asks you first')).toBeInTheDocument();
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
    expect(api.checkToolServer).toHaveBeenCalledWith('hostinger');
  });

  it('takes no word from another site that a sign-in is done', async () => {
    const user = userEvent.setup();
    vi.mocked(api.connectToolServer).mockResolvedValue({ name: 'hostinger', connected: false, sign_in: 'https://auth.hostinger.com/authorize' });
    render(<ToolLibrary onClose={vi.fn()} />);

    vi.mocked(api.getToolServers).mockResolvedValue([waitingFor, connected]);
    await user.click(await screen.findByRole('button', { name: 'Connect Hostinger' }));
    await screen.findByRole('status');
    window.dispatchEvent(new MessageEvent('message', { origin: 'https://elsewhere.example', data: { mcp: 'hostinger', connected: true } }));

    expect(screen.getByRole('status')).toBeInTheDocument();
    expect(api.checkToolServer).not.toHaveBeenCalled();
  });

  it('connects any other server by its address, with the name of a secret when it has no sign-in', async () => {
    const user = userEvent.setup();
    vi.mocked(api.connectToolServer).mockResolvedValue({ name: 'example', connected: true, tools });
    render(<ToolLibrary onClose={vi.fn()} />);

    await user.type(await screen.findByLabelText('Its address'), 'https://mcp.example.com');
    await user.type(screen.getByLabelText('Its key, if it has no sign-in'), 'example_key');
    await user.click(within(screen.getByLabelText('Its address').closest('form')!).getByRole('button', { name: 'Connect' }));

    expect(api.connectToolServer).toHaveBeenCalledWith('https://mcp.example.com', null, 'EXAMPLE_KEY', null);
    expect(opened).not.toHaveBeenCalled();  // it answered straight away
    expect(screen.getByLabelText('Its address')).toHaveValue('');
  });

  it('says why a server could not be connected', async () => {
    const user = userEvent.setup();
    vi.mocked(api.connectToolServer).mockRejectedValue(new Error('The example server could not be connected: this service does not let an app sign you in by itself. Paste a key from it instead.'));
    render(<ToolLibrary onClose={vi.fn()} />);

    await user.click(await screen.findByRole('button', { name: 'Connect Hostinger' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('Paste a key from it instead.');
  });

  it('asks for a key there and then when a service has no sign-in, and connects with the one pasted', async () => {
    const user = userEvent.setup();
    const github = { name: 'github', title: 'GitHub', url: 'https://api.githubcopilot.com/mcp/', about: 'Repositories, issues and pull requests.', connected_as: null };
    vi.mocked(api.getToolCatalog).mockResolvedValue([github]);
    vi.mocked(api.connectToolServer).mockResolvedValueOnce({ name: 'github', connected: false, needs_key: true, key_at: 'https://github.com/settings/personal-access-tokens' }).mockResolvedValueOnce({ name: 'github', connected: true, tools });
    render(<ToolLibrary onClose={vi.fn()} />);

    await user.click(await screen.findByRole('button', { name: 'Connect GitHub' }));

    const form = within(await screen.findByRole('form', { name: 'Key for github' }));

    expect(screen.queryByRole('alert')).not.toBeInTheDocument();  // not an error: it is the way this service is connected
    expect(opened).not.toHaveBeenCalled();
    expect(form.getByRole('link', { name: 'github.com/settings/personal-access-tokens' })).toHaveAttribute('href', 'https://github.com/settings/personal-access-tokens');
    expect(form.getByRole('button', { name: 'Connect' })).toBeDisabled();
    expect(form.getByLabelText('Key from github')).toHaveAttribute('type', 'password');

    await user.type(form.getByLabelText('Key from github'), 'a-key-from-github');
    await user.click(form.getByRole('button', { name: 'Connect' }));

    expect(api.connectToolServer).toHaveBeenLastCalledWith('https://api.githubcopilot.com/mcp/', 'github', null, 'a-key-from-github');
    await vi.waitFor(() => expect(screen.queryByRole('form', { name: 'Key for github' })).not.toBeInTheDocument());
  });

  it('lets the key of a service be changed, and says what the key must allow', async () => {
    const user = userEvent.setup();
    const github = { name: 'github', command: '', secrets: ['GITHUB_MCP_KEY'], url: 'https://api.githubcopilot.com/mcp/', enabled: true, signed_in: false, key_at: 'https://github.com/settings/personal-access-tokens', key_note: 'To let them make new repositories, give it access to All repositories and set Administration to Read and write.' };
    vi.mocked(api.getToolServers).mockResolvedValue([github]);
    vi.mocked(api.connectToolServer).mockResolvedValue({ name: 'github', connected: true, tools });
    render(<ToolLibrary onClose={vi.fn()} />);

    await user.click(await screen.findByRole('button', { name: 'Change key' }));

    const form = within(screen.getByRole('form', { name: 'Key for github' }));

    expect(form.getByText(/set Administration to Read and write/)).toBeInTheDocument();

    await user.type(form.getByLabelText('Key from github'), 'a-key-that-allows-more');
    await user.click(form.getByRole('button', { name: 'Connect' }));

    expect(api.connectToolServer).toHaveBeenCalledWith('https://api.githubcopilot.com/mcp/', 'github', null, 'a-key-that-allows-more');
  });

  it('checks a server, keeps one out of the agents\' way, and removes one', async () => {
    const user = userEvent.setup();
    render(<ToolLibrary onClose={vi.fn()} />);

    await user.click(await screen.findByRole('button', { name: 'Check' }));

    expect(await screen.findByText('Working: 2 tools, 1 of them asks you first')).toBeInTheDocument();

    await user.click(screen.getByRole('checkbox', { name: 'Offer stripe to agents' }));

    expect(api.switchToolServer).toHaveBeenCalledWith('stripe', false);
    await vi.waitFor(() => expect(screen.getByRole('checkbox', { name: 'Offer stripe to agents' })).not.toBeChecked());

    await user.click(screen.getByRole('button', { name: 'Remove stripe' }));

    expect(api.deleteToolServer).toHaveBeenCalledWith('stripe');
    expect(await screen.findByText('Nothing is connected yet.')).toBeInTheDocument();
  });

  it('offers a sign-in again for a server that is saved and not signed in', async () => {
    const user = userEvent.setup();
    vi.mocked(api.getToolServers).mockResolvedValue([waitingFor]);
    vi.mocked(api.connectToolServer).mockResolvedValue({ name: 'hostinger', connected: false, sign_in: 'https://auth.hostinger.com/authorize' });
    render(<ToolLibrary onClose={vi.fn()} />);

    expect(await screen.findByText('Not signed in yet')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Sign in' }));

    expect(api.connectToolServer).toHaveBeenCalledWith('https://mcp.hostinger.com', 'hostinger', null, null);
  });

  it('adds a program on this computer', async () => {
    const user = userEvent.setup();
    render(<ToolLibrary onClose={vi.fn()} />);

    await user.click(await screen.findByText('A program on this computer'));
    await user.type(screen.getByLabelText('Name'), 'Files');
    await user.type(screen.getByLabelText('Command that starts it'), 'npx -y files-mcp');
    await user.type(screen.getByLabelText('Secrets it needs'), 'files_key, other_key');
    await user.click(within(screen.getByLabelText('Name').closest('form')!).getByRole('button', { name: 'Connect' }));

    expect(api.saveToolServer).toHaveBeenCalledWith('files', 'npx -y files-mcp', ['FILES_KEY', 'OTHER_KEY']);
  });
});
