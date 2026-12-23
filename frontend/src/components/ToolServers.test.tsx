import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, expect, test, vi } from 'vitest';
import * as api from '../api';
import ToolServers from './ToolServers';

vi.mock('../api');

beforeEach(() => {
  vi.mocked(api.getToolServers).mockResolvedValue([]);
  vi.mocked(api.saveToolServer).mockResolvedValue([{ name: 'hostinger', command: 'npx -y hostinger-api-mcp@latest', secrets: ['HOSTINGER_API_TOKEN'] }]);
  vi.mocked(api.checkToolServer).mockResolvedValue([{ name: 'search', kind: 'read' }, { name: 'execute-write', kind: 'change' }, { name: 'execute-destructive', kind: 'destroy' }]);
  vi.mocked(api.deleteToolServer).mockResolvedValue([]);
});

test('a tool server is connected, checked straight away, and can be removed', async () => {
  render(<ToolServers />);

  await userEvent.type(screen.getByLabelText('Server name'), 'Hostinger');
  await userEvent.type(screen.getByLabelText('Command that starts it'), 'npx -y hostinger-api-mcp@latest');
  await userEvent.type(screen.getByLabelText('Secrets it needs'), 'hostinger_api_token');
  await userEvent.click(screen.getByRole('button', { name: 'Connect server' }));

  expect(api.saveToolServer).toHaveBeenCalledWith('hostinger', 'npx -y hostinger-api-mcp@latest', ['HOSTINGER_API_TOKEN']);
  expect(await screen.findByText('Working: 3 tools, 2 of them ask you first')).toBeInTheDocument();

  await userEvent.click(screen.getByRole('button', { name: 'Remove hostinger' }));

  await waitFor(() => expect(screen.queryByText('hostinger')).not.toBeInTheDocument());
});

test('a server that will not start says why', async () => {
  vi.mocked(api.getToolServers).mockResolvedValue([{ name: 'ghost', command: 'ghost-mcp', secrets: [] }]);
  vi.mocked(api.checkToolServer).mockRejectedValue(new Error('The ghost server is not working: ghost-mcp was not found on this machine.'));
  render(<ToolServers />);

  await userEvent.click(await screen.findByRole('button', { name: 'Check' }));

  expect(await screen.findByRole('alert')).toHaveTextContent('ghost-mcp was not found on this machine');
});
