import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import DatabaseView from './components/DatabaseView';
import * as api from './api';

vi.mock('./api', async importOriginal => ({
  ...(await importOriginal<typeof import('./api')>()),
  getDatabases: vi.fn(), setOwnDatabases: vi.fn(), setSavedQueries: vi.fn(), getDbTables: vi.fn(), getDbRows: vi.fn(), runDbQuery: vi.fn(), changeDbRow: vi.fn(), addDbRow: vi.fn(),
}));

const found = {
  kinds: ['MySQL', 'PostgreSQL', 'SQLite'], queries: [{ name: 'By town', key: 'file:shop.db', sql: 'SELECT town FROM towns' }],
  databases: [{ key: 'file:shop.db', name: 'shop.db', kind: 'SQLite', address: 'sqlite:////work/shop.db', own: false }, { key: 'own:0', name: 'Live', kind: 'MySQL', address: 'mysql+pymysql://joe:***@db/shop', own: true }],
};
const tables = [
  { name: 'customers', kind: 'table' as const, columns: [{ name: 'id', type: 'INTEGER', key: true, nullable: false }, { name: 'name', type: 'TEXT', key: false, nullable: false }, { name: 'town', type: 'TEXT', key: false, nullable: true }] },
  { name: 'towns', kind: 'view' as const, columns: [{ name: 'town', type: 'TEXT', key: false, nullable: true }] },
];
const rows = { columns: ['id', 'name', 'town'], rows: [[1, 'Ailsa', 'Oban'], [2, 'Bruce', null]] as api.DbCell[][], total: 250, keys: ['id'], offset: 0, limit: 100 };

// The query box is the editor, which a test page cannot draw: a plain box stands in for it
const box = (props: { value: string; onChange: (text: string) => void }) => <textarea aria-label="Query" value={props.value} onChange={e => props.onChange(e.target.value)} />;
const view = () => <DatabaseView projectId="p-1" theme="vs" fontSize={14} box={box} />;

beforeEach(() => {
  window.localStorage.clear();
  vi.mocked(api.getDatabases).mockReset().mockResolvedValue(found);
  vi.mocked(api.getDbTables).mockReset().mockResolvedValue(tables);
  vi.mocked(api.getDbRows).mockReset().mockResolvedValue(rows);
  vi.mocked(api.runDbQuery).mockReset().mockResolvedValue({ columns: ['town'], rows: [['Oban'], ['Perth']], cut: false, changed: null, seconds: 0.004 });
  vi.mocked(api.changeDbRow).mockReset().mockResolvedValue({ changed: 1 });
  vi.mocked(api.setOwnDatabases).mockReset().mockResolvedValue(found);
  vi.mocked(api.setSavedQueries).mockReset().mockResolvedValue(found);
});

async function openCustomers(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole('button', { name: 'shop.db' }));
  await user.click(await screen.findByRole('button', { name: 'customers' }));

  return within(await screen.findByRole('table'));
}

describe('the database workbench', () => {
  it('lists the databases, opens one to its tables, and shows a table a page at a time', async () => {
    const user = userEvent.setup();
    render(view());

    const grid = await openCustomers(user);

    expect(api.getDbRows).toHaveBeenCalledWith('p-1', 'file:shop.db', { limit: 100, table: 'customers' });
    expect(grid.getAllByRole('columnheader').slice(0, 3).map(head => head.textContent)).toEqual(['id', 'name', 'town']);
    expect(grid.getByText('NULL')).toHaveClass('null');
    expect(screen.getByText('1 to 2 of 250')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Previous' })).toBeDisabled();

    await user.click(screen.getByRole('button', { name: 'Next' }));
    expect(api.getDbRows).toHaveBeenLastCalledWith('p-1', 'file:shop.db', { limit: 100, table: 'customers', offset: 100 });
  });

  it('puts rows in order of a column, the other way on a second press, and keeps only rows holding a text', async () => {
    const user = userEvent.setup();
    render(view());

    const grid = await openCustomers(user);

    await user.click(grid.getByRole('button', { name: 'name' }));
    expect(api.getDbRows).toHaveBeenLastCalledWith('p-1', 'file:shop.db', { limit: 100, table: 'customers', offset: 0, order: 'name', descending: false });

    await user.click(await screen.findByRole('button', { name: 'name ↑' }));
    expect(api.getDbRows).toHaveBeenLastCalledWith('p-1', 'file:shop.db', expect.objectContaining({ order: 'name', descending: true }));

    await user.type(screen.getByRole('textbox', { name: 'Only rows holding' }), 'oban{Enter}');
    expect(api.getDbRows).toHaveBeenLastCalledWith('p-1', 'file:shop.db', expect.objectContaining({ contains: 'oban', offset: 0 }));
  });

  it('runs a query, keeps it in the history, and brings back a saved one', async () => {
    const user = userEvent.setup();
    render(view());

    await user.click(await screen.findByRole('button', { name: 'shop.db' }));
    await user.selectOptions(await screen.findByRole('combobox', { name: 'Saved queries' }), 'By town');

    expect(screen.getByRole('textbox', { name: 'Query' })).toHaveValue('SELECT town FROM towns');

    await user.click(screen.getByRole('button', { name: 'Run' }));

    expect(api.runDbQuery).toHaveBeenCalledWith('p-1', 'file:shop.db', 'SELECT town FROM towns', false);
    expect(await screen.findByText('2 rows in 0.004 s')).toBeInTheDocument();
    expect(within(screen.getByRole('combobox', { name: 'Queries run before' })).getByRole('option', { name: 'SELECT town FROM towns' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Delete row/ })).not.toBeInTheDocument();  // a query's rows are only shown
  });

  it('runs a query that changes data only on a second press', async () => {
    vi.mocked(api.runDbQuery).mockRejectedValueOnce(new api.NeedsSure('This changes the database. Press again to run it.')).mockResolvedValue({ columns: [], rows: [], cut: false, changed: 3, seconds: 0.01 });
    const user = userEvent.setup();
    render(view());

    await user.click(await screen.findByRole('button', { name: 'shop.db' }));
    await user.type(screen.getByRole('textbox', { name: 'Query' }), "DELETE FROM customers WHERE town = 'Oban'");
    await user.click(screen.getByRole('button', { name: 'Run' }));

    await user.click(await screen.findByRole('button', { name: 'Yes, run it: it changes data' }));

    expect(api.runDbQuery).toHaveBeenLastCalledWith('p-1', 'file:shop.db', "DELETE FROM customers WHERE town = 'Oban'", true);
    expect(await screen.findByText('3 rows changed.')).toBeInTheDocument();
  });

  it('changes one value or deletes one row, by the row\'s key, on a second press', async () => {
    const user = userEvent.setup();
    render(view());

    const grid = await openCustomers(user);

    await user.dblClick(grid.getByText('Ailsa'));

    const value = screen.getByRole('textbox', { name: 'New value for name' });

    await user.clear(value);
    await user.type(value, 'Ailsa M');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    expect(api.changeDbRow).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: 'Yes, change it' }));
    expect(api.changeDbRow).toHaveBeenCalledWith('p-1', 'file:shop.db', 'customers', { id: 1 }, { name: 'Ailsa M' });

    await user.click(await screen.findByRole('button', { name: 'Delete row 2' }));
    expect(api.changeDbRow).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole('button', { name: 'Delete row 2' }));
    expect(api.changeDbRow).toHaveBeenLastCalledWith('p-1', 'file:shop.db', 'customers', { id: 2 }, null);
  });

  it('adds a row on a second press, leaving out the columns that were left empty', async () => {
    vi.mocked(api.addDbRow).mockResolvedValue({ changed: 1 });
    const user = userEvent.setup();
    render(view());

    await openCustomers(user);
    await user.click(screen.getByRole('button', { name: 'Add a row' }));

    expect(screen.getByRole('textbox', { name: 'id of the new row' })).toHaveAttribute('placeholder', 'integer');

    await user.type(screen.getByRole('textbox', { name: 'name of the new row' }), 'Dougal');
    await user.click(screen.getByRole('button', { name: 'Add this row' }));
    expect(api.addDbRow).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: 'Yes, add it' }));

    expect(api.addDbRow).toHaveBeenCalledWith('p-1', 'file:shop.db', 'customers', { name: 'Dougal' });
    await vi.waitFor(() => expect(screen.queryByRole('textbox', { name: 'name of the new row' })).not.toBeInTheDocument());
  });

  it('does not offer to change the rows of a table that has no key', async () => {
    vi.mocked(api.getDbRows).mockResolvedValue({ ...rows, keys: [] });
    const user = userEvent.setup();
    render(view());

    const grid = await openCustomers(user);

    await user.dblClick(grid.getByText('Ailsa'));

    expect(screen.queryByRole('textbox', { name: 'New value for name' })).not.toBeInTheDocument();
    expect(screen.getByText('This has no key, so its rows are changed with a query.')).toBeInTheDocument();
  });

  it('connects a database by its address, takes one off the list, and says what a database said was wrong', async () => {
    vi.mocked(api.getDbTables).mockRejectedValue(new Error("Access denied for user 'joe'"));
    const user = userEvent.setup();
    render(view());

    await user.click(await screen.findByRole('button', { name: 'Connect a database' }));
    await user.type(screen.getByRole('textbox', { name: 'Name' }), 'Staging');
    await user.type(screen.getByRole('textbox', { name: 'Address' }), 'mysql://joe:pw@host/shop');
    await user.click(screen.getByRole('button', { name: 'Connect' }));

    // The one already there goes back as it was shown, its password hidden, which the server reads as "the one you have"
    expect(api.setOwnDatabases).toHaveBeenCalledWith('p-1', [{ name: 'Live', url: 'mysql+pymysql://joe:***@db/shop' }, { name: 'Staging', url: 'mysql://joe:pw@host/shop' }]);

    await user.click(screen.getByRole('button', { name: 'Disconnect Live' }));
    expect(api.setOwnDatabases).toHaveBeenLastCalledWith('p-1', []);

    await user.click(screen.getByRole('button', { name: 'Live' }));
    expect(await screen.findByRole('alert')).toHaveTextContent("Access denied for user 'joe'");
  });
});
