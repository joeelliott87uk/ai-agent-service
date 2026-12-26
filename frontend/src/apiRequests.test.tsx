import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import ApiView from './components/ApiView';
import * as api from './api';

vi.mock('./api', async importOriginal => ({
  ...(await importOriginal<typeof import('./api')>()),
  getApiRequests: vi.fn(), getApiRoutes: vi.fn(), readApiRequest: vi.fn(), removeApiRequest: vi.fn(), saveApiRequest: vi.fn(), sendApiRequest: vi.fn(), setApiEnvironments: vi.fn(), runApiRequests: vi.fn(), importApiRequests: vi.fn(),
}));

const found: api.ApiRequests = {
  methods: ['GET', 'POST', 'PUT', 'DELETE'], checks: ['status', 'contains', 'json', 'time'],
  requests: [{ path: 'users/list', collection: 'users', name: 'list', method: 'GET', url: '{{base}}/users' }, { path: 'health', collection: '', name: 'health', method: 'GET', url: '{{base}}/health' }],
  environments: { Local: { base: { value: 'http://localhost:8000', private: false }, key: { value: '***', private: true } } },
};
const list: api.ApiRequest = { method: 'GET', url: '{{base}}/users', query: [{ name: 'page', value: '2', on: true }], headers: [], body: { kind: 'none', text: '' }, checks: [{ kind: 'status', path: '', value: '200' }] };
const answer: api.ApiAnswer = {
  status: 200, reason: 'OK', ms: 42, size: 2048, cut: false, kind: 'application/json', address: 'http://localhost:8000/users?page=2', body: '{"items":[{"id":7}]}', binary: false,
  headers: [{ name: 'content-type', value: 'application/json' }], checks: [{ kind: 'status', path: '', value: '200', held: true, found: 'it was 200' }, { kind: 'json', path: 'items.0.id', value: '8', held: false, found: 'it was 7' }],
};

beforeEach(() => {
  window.localStorage.clear();
  vi.mocked(api.getApiRequests).mockReset().mockResolvedValue(found);
  vi.mocked(api.readApiRequest).mockReset().mockResolvedValue(list);
  vi.mocked(api.sendApiRequest).mockReset().mockResolvedValue(answer);
  vi.mocked(api.saveApiRequest).mockReset().mockResolvedValue(found);
  vi.mocked(api.removeApiRequest).mockReset().mockResolvedValue({ ...found, requests: [] });
  vi.mocked(api.setApiEnvironments).mockReset().mockResolvedValue(found);
  vi.mocked(api.getApiRoutes).mockReset().mockResolvedValue([{ server: 'FastAPI', method: 'POST', path: '/users', about: 'Add a user', request: { ...list, method: 'POST', url: 'http://localhost:8000/users', query: [], body: { kind: 'json', text: '{\n  "name": ""\n}' } } }]);
});

describe('trying the API', () => {
  it('opens a saved request from its collection and sends it with the chosen environment', async () => {
    const user = userEvent.setup();
    render(<ApiView projectId="p-1" />);

    await user.click(await within(await screen.findByRole('group', { name: 'users' })).findByRole('button', { name: /list/ }));

    expect(await screen.findByRole('textbox', { name: 'Address' })).toHaveValue('{{base}}/users');
    expect(screen.getByRole('textbox', { name: 'Query value 1' })).toHaveValue('2');
    expect(screen.getByRole('textbox', { name: 'Save as' })).toHaveValue('users/list');

    await user.selectOptions(screen.getByRole('combobox', { name: 'Environment' }), 'Local');
    await user.click(screen.getByRole('button', { name: 'Send' }));

    expect(api.sendApiRequest).toHaveBeenCalledWith('p-1', list, 'Local');

    const got = within(await screen.findByRole('region', { name: 'Answer' }));

    expect(got.getByRole('status')).toHaveTextContent('200 OK');
    expect(got.getByText('42 ms')).toBeInTheDocument();
    expect(got.getByText('2.0 KB')).toBeInTheDocument();
    expect(got.getByLabelText('Body of the answer').textContent).toBe('{\n  "items": [\n    {\n      "id": 7\n    }\n  ]\n}');  // set out to be read
    expect(within(got.getByRole('list', { name: 'Checks' })).getAllByRole('img').map(light => light.getAttribute('aria-label'))).toEqual(['Held', 'Failed']);
    expect(got.getByText('it was 7')).toBeInTheDocument();
  });

  it('builds a request by hand, saves it under a name, and deletes it on a second press', async () => {
    const user = userEvent.setup();
    render(<ApiView projectId="p-1" />);

    await user.selectOptions(await screen.findByRole('combobox', { name: 'Method' }), 'POST');
    await user.type(screen.getByRole('textbox', { name: 'Address' }), 'http://localhost:8000/users');
    await user.click(within(screen.getByRole('group', { name: 'Headers' })).getByRole('button', { name: 'Add' }));
    await user.type(screen.getByRole('textbox', { name: 'Headers name 1' }), 'X-Key');
    await user.selectOptions(screen.getByRole('combobox', { name: 'Body kind' }), 'json');
    await user.click(screen.getByRole('textbox', { name: 'Body' }));
    await user.paste('{"name": "Ailsa"}');
    await user.click(screen.getByRole('button', { name: 'Add a check' }));

    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();  // not without a name

    await user.type(screen.getByRole('textbox', { name: 'Save as' }), 'users/add');
    await user.click(screen.getByRole('button', { name: 'Save' }));

    expect(api.saveApiRequest).toHaveBeenCalledWith('p-1', 'users/add', {
      method: 'POST', url: 'http://localhost:8000/users', query: [], headers: [{ name: 'X-Key', value: '', on: true }], body: { kind: 'json', text: '{"name": "Ailsa"}' }, checks: [{ kind: 'status', path: '', value: '200' }],
    });
    expect(await screen.findByText('Saved.')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Delete' }));
    expect(api.removeApiRequest).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: 'Yes, delete it' }));
    expect(api.removeApiRequest).toHaveBeenCalledWith('p-1', 'users/add');
  });

  it('lists the routes a running server describes and makes one into a request', async () => {
    const user = userEvent.setup();
    render(<ApiView projectId="p-1" />);

    await user.click(await screen.findByRole('button', { name: 'Find' }));
    await user.click(await screen.findByRole('button', { name: /\/users/ }));

    expect(screen.getByRole('combobox', { name: 'Method' })).toHaveValue('POST');
    expect(screen.getByRole('textbox', { name: 'Address' })).toHaveValue('http://localhost:8000/users');
    expect(screen.getByRole('textbox', { name: 'Body' })).toHaveValue('{\n  "name": ""\n}');
    expect(screen.getByRole('textbox', { name: 'Save as' })).toHaveValue('');  // not saved until it is given a name
  });

  it('edits the values of an environment, sending a private one back hidden unless it was changed', async () => {
    const user = userEvent.setup();
    window.localStorage.setItem('api-environment p-1', 'Local');
    render(<ApiView projectId="p-1" />);

    await user.click(await screen.findByRole('button', { name: 'Values' }));

    const values = within(screen.getByRole('form', { name: 'Values of an environment' }));

    expect(values.getByRole('textbox', { name: 'Value 2' })).toHaveValue('***');
    expect(values.getAllByRole('checkbox', { name: 'Private' }).map(box => (box as HTMLInputElement).checked)).toEqual([false, true]);

    await user.clear(values.getByRole('textbox', { name: 'Value 1' }));
    await user.type(values.getByRole('textbox', { name: 'Value 1' }), 'http://localhost:9000');
    await user.click(values.getByRole('button', { name: 'Save values' }));

    expect(api.setApiEnvironments).toHaveBeenCalledWith('p-1', { Local: { base: { value: 'http://localhost:9000', private: false }, key: { value: '***', private: true } } });
    expect(await screen.findByText('Saved the values of Local.')).toBeInTheDocument();
  });

  it('says why a request could not be sent', async () => {
    vi.mocked(api.sendApiRequest).mockRejectedValue(new Error('base has no value in any environment: choose one.'));
    const user = userEvent.setup();
    render(<ApiView projectId="p-1" />);

    await user.type(await screen.findByRole('textbox', { name: 'Address' }), '{{{{base}}/x');
    await user.click(screen.getByRole('button', { name: 'Send' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('base has no value in any environment');
    expect(api.sendApiRequest).toHaveBeenCalledWith('p-1', expect.objectContaining({ url: '{{base}}/x' }), null);
  });

  it('sends a whole collection in one press and shows which went as they should', async () => {
    vi.mocked(api.runApiRequests).mockResolvedValue([
      { path: 'users/list', method: 'GET', status: 200, ms: 12, checks: 1, failed: [], error: '' },
      { path: 'users/add', method: 'POST', status: 500, ms: 40, checks: 2, failed: ['status 200: it was 500'], error: '' },
      { path: 'users/old', method: 'GET', status: null, ms: null, checks: 0, failed: [], error: 'base has no value in Local.' },
    ]);
    window.localStorage.setItem('api-environment p-1', 'Local');
    const user = userEvent.setup();
    render(<ApiView projectId="p-1" />);

    await user.click(await screen.findByRole('button', { name: 'Run users' }));

    expect(api.runApiRequests).toHaveBeenCalledWith('p-1', 'users', 'Local');

    const went = within(await screen.findByRole('region', { name: 'How they went' }));

    expect(went.getByRole('status')).toHaveTextContent('1 of 3 went as they should');
    expect(went.getAllByRole('img').map(light => light.getAttribute('aria-label'))).toEqual(['Went as it should', 'Failed', 'Failed']);
    expect(went.getByText('status 200: it was 500')).toBeInTheDocument();
    expect(went.getByText('base has no value in Local.')).toBeInTheDocument();

    await user.click(went.getByRole('button', { name: 'users/list' }));
    expect(await screen.findByRole('textbox', { name: 'Address' })).toHaveValue('{{base}}/users');  // back at the request

    await user.click(screen.getByRole('button', { name: 'Run every request' }));
    expect(api.runApiRequests).toHaveBeenLastCalledWith('p-1', null, 'Local');
  });

  it('brings in a collection from Postman', async () => {
    vi.mocked(api.importApiRequests).mockResolvedValue({ ...found, made: 3 });
    const user = userEvent.setup();
    render(<ApiView projectId="p-1" />);

    await user.upload(await screen.findByLabelText('Import from Postman'), new File(['{"info":{},"item":[]}'], 'shop.postman_collection.json', { type: 'application/json' }));

    await vi.waitFor(() => expect(api.importApiRequests).toHaveBeenCalledWith('p-1', '{"info":{},"item":[]}'));
    expect(await screen.findByText('Brought in 3 requests.')).toBeInTheDocument();
  });
});
