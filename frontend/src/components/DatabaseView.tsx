import { lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react';
import { ChevronDown, ChevronRight, Database, Eye, Table2, Trash2 } from 'lucide-react';
import {
    addDbRow, changeDbRow, getDatabases, getDbRows, getDbTables, NeedsSure, runDbQuery, setOwnDatabases, setSavedQueries,
    type Databases, type DbAnswer, type DbCell, type DbRows, type DbTable, type RowsAsk,
} from '../api';
import type { SqlBoxProps } from './SqlBox';

const SqlBox = lazy(() => import('./SqlBox'));
const PAGE = 100;
const EXPORT_ROWS = 50000;
const HISTORY = 30;

type DatabaseViewProps = { projectId: string; theme: string; fontSize: number; box?: (props: SqlBoxProps) => React.ReactNode };

function reason(problem: unknown, fallback: string) {
    return problem instanceof Error ? problem.message : fallback;
}

// A value as a spreadsheet takes it: quoted when it has a comma, a quote or a line break in it
function csv(columns: string[], rows: DbCell[][]) {
    const one = (value: DbCell) => (value === null ? '' : /[",\r\n]/.test(String(value)) ? `"${String(value).replace(/"/g, '""')}"` : String(value));

    return [columns, ...rows].map(row => row.map(one).join(',')).join('\r\n');
}

function download(name: string, text: string) {
    const link = document.createElement('a');

    link.href = URL.createObjectURL(new Blob([text], { type: 'text/csv' }));
    link.download = name;
    link.click();
    URL.revokeObjectURL(link.href);
}

// What was typed back into a cell, as the value it stands for: empty is NULL, and a number stays a number
function typed(text: string, was: DbCell): DbCell {
    if (text === '') return null;
    if (typeof was === 'number' && text.trim() !== '' && !Number.isNaN(Number(text))) return Number(text);
    if (typeof was === 'boolean') return text === 'true' || text === '1';
    return text;
}

// The database workbench: the project's databases and their tables down the left, and on the right a query box with
// the rows it gives. A table is looked through a page at a time, in an order and holding a text. Anything that
// changes data takes a second press
export default function DatabaseView({ projectId, theme, fontSize, box }: DatabaseViewProps) {
    const [found, setFound] = useState<Databases | null>(null);
    const [tables, setTables] = useState<Record<string, DbTable[]>>({});  // by database, once opened
    const [open, setOpen] = useState<string[]>([]);
    const [at, setAt] = useState<{ key: string; table: string | null } | null>(null);
    const [ask, setAsk] = useState<RowsAsk | null>(null);  // how the table being looked through is being asked for
    const [rows, setRows] = useState<DbRows | null>(null);
    const [answer, setAnswer] = useState<DbAnswer | null>(null);
    const [sql, setSql] = useState('');
    const [put, setPut] = useState<{ text: string; turn: number } | null>(null);  // a query put into the box from outside it
    const [sure, setSure] = useState('');  // the thing that will be done on the next press
    const [editing, setEditing] = useState<{ row: number; column: number; value: string } | null>(null);
    const [adding, setAdding] = useState<{ name: string; url: string } | null>(null);
    const [fresh, setFresh] = useState<Record<string, string> | null>(null);  // the row being added, by column: what is typed for each
    const [filter, setFilter] = useState('');
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const [said, setSaid] = useState('');
    const [history, setHistory] = useState<string[]>(() => { try { return JSON.parse(window.localStorage.getItem(`db-history ${projectId}`) ?? '[]'); } catch { return []; } });
    const running = useRef('');

    useEffect(() => { getDatabases(projectId).then(setFound).catch(problem => setError(reason(problem, 'Could not load the databases'))); }, [projectId]);

    async function act<T>(work: () => Promise<T>, fallback: string, then: (result: T) => void) {
        setBusy(true);
        setError('');
        setSaid('');

        try {
            then(await work());
            setSure('');
        } catch (problem) {
            setError(reason(problem, fallback));
            setSure('');
        } finally {
            setBusy(false);
        }
    }

    const openDatabase = useCallback((key: string) => {
        setOpen(now => (now.includes(key) ? now.filter(one => one !== key) : [...now, key]));

        if (!tables[key]) act(() => getDbTables(projectId, key), 'Could not open that database', list => setTables(now => ({ ...now, [key]: list })));
    }, [projectId, tables]);  // eslint-disable-line react-hooks/exhaustive-deps

    function look(key: string, next: RowsAsk) {
        setAt({ key, table: next.table });
        setAsk(next);
        setAnswer(null);
        setEditing(null);
        setFresh(null);
        act(() => getDbRows(projectId, key, { limit: PAGE, ...next }), 'Could not read that table', setRows);
    }

    function bring(text: string) {
        setSql(text);
        setPut({ text, turn: Date.now() });
        setSure('');
    }

    function remember(text: string) {
        const next = [text, ...history.filter(one => one !== text)].slice(0, HISTORY);

        setHistory(next);
        try { window.localStorage.setItem(`db-history ${projectId}`, JSON.stringify(next)); } catch { /* it is only the history */ }
    }

    async function run(meant = false) {
        const text = sql.trim();

        if (!at || !text || busy) return;

        setBusy(true);
        setError('');
        setSaid('');
        running.current = text;

        try {
            const got = await runDbQuery(projectId, at.key, text, meant);

            setAnswer(got);
            setRows(null);
            setAsk(null);
            setAt({ key: at.key, table: null });
            setSure('');
            remember(text);
            if (got.changed !== null) setSaid(`${got.changed} ${got.changed === 1 ? 'row' : 'rows'} changed.`);
        } catch (problem) {
            if (problem instanceof NeedsSure) setSure(`query ${text}`);
            else { setError(reason(problem, 'Could not run that query')); setSure(''); }
        } finally {
            setBusy(false);
        }
    }

    function saveCell() {
        if (!editing || !rows || !at?.table) return;

        const column = rows.columns[editing.column];
        const row = rows.rows[editing.row];
        const value = typed(editing.value, row[editing.column]);
        const mark = `cell ${editing.row} ${editing.column} ${editing.value}`;

        if (value === row[editing.column]) return setEditing(null);
        if (sure !== mark) return setSure(mark);

        act(() => changeDbRow(projectId, at.key, at.table!, Object.fromEntries(rows.keys.map(key => [key, row[rows.columns.indexOf(key)]])), { [column]: value }), 'Could not change that row', () => { setEditing(null); look(at.key, ask!); });
    }

    function removeRow(index: number) {
        if (!rows || !at?.table) return;
        if (sure !== `row ${index}`) return setSure(`row ${index}`);

        act(() => changeDbRow(projectId, at.key, at.table!, Object.fromEntries(rows.keys.map(key => [key, rows.rows[index][rows.columns.indexOf(key)]])), null), 'Could not delete that row', () => look(at.key, ask!));
    }

    // A column left empty is left out, so the table gives it its own value: a default, or the next number
    function addRow() {
        if (!fresh || !at?.table) return;
        if (sure !== 'add') return setSure('add');

        act(() => addDbRow(projectId, at.key, at.table!, Object.fromEntries(Object.entries(fresh).filter(([, value]) => value !== ''))), 'Could not add that row', () => { setFresh(null); look(at.key, ask!); });
    }

    function exported() {
        if (rows && at?.table) return download(`${at.table}.csv`, csv(rows.columns, rows.rows));
        if (answer && at) act(() => runDbQuery(projectId, at.key, running.current, false, EXPORT_ROWS), 'Could not export that', all => download('query.csv', csv(all.columns, all.rows)));
    }

    const database = found?.databases.find(one => one.key === at?.key);
    const own = (found?.databases ?? []).filter(one => one.own).map(one => ({ name: one.name, url: one.address }));
    const known = at ? tables[at.key] ?? [] : [];
    const names = { tables: known.map(table => table.name), columns: [...new Set(known.flatMap(table => table.columns.map(column => column.name)))] };
    const shown = rows ?? answer;
    const canEdit = rows !== null && rows.keys.length > 0;
    const saved = (found?.queries ?? []).filter(query => !at || query.key === at.key);
    const boxProps: SqlBoxProps = { value: sql, put, onChange: text => { setSql(text); setSure(''); }, onRun: () => run(), names, theme, fontSize };

    return (
        <div className="dbView">
            <aside className="dbSide" aria-label="Databases">
                <div className="jobSection">Databases</div>
                {found && found.databases.length === 0 && <p className="headshotHint">None was found in this project's .env files or as a SQLite file. Connect one by its address.</p>}
                {found?.databases.map(one => (
                    <div key={one.key}>
                        <div className="dbLine">
                            <button type="button" className="dbName" aria-expanded={open.includes(one.key)} title={one.address} onClick={() => { openDatabase(one.key); setAt(now => (now?.key === one.key ? now : { key: one.key, table: null })); }}>
                                {open.includes(one.key) ? <ChevronDown size={13} /> : <ChevronRight size={13} />}<Database size={13} /><span>{one.name}</span>
                            </button>
                            <span className="testTook">{one.kind}</span>
                            {one.own && <button type="button" className="treeButton" aria-label={`Disconnect ${one.name}`} title="Take this database off the list. Nothing in it is touched" disabled={busy} onClick={() => act(() => setOwnDatabases(projectId, own.filter(other => other.name !== one.name)), 'Could not save that', setFound)}><Trash2 size={12} /></button>}
                        </div>
                        {open.includes(one.key) && (
                            <ul className="dbTables">
                                {(tables[one.key] ?? []).map(table => (
                                    <li key={table.name}>
                                        <button type="button" className={`dbName ${at?.key === one.key && at.table === table.name ? 'active' : ''}`} title={table.columns.map(column => `${column.name} ${column.type}${column.key ? ' (key)' : ''}`).join('\n')} onClick={() => { setFilter(''); look(one.key, { table: table.name }); }}>
                                            {table.kind === 'view' ? <Eye size={13} /> : <Table2 size={13} />}<span>{table.name}</span>
                                        </button>
                                    </li>
                                ))}
                                {tables[one.key]?.length === 0 && <li className="headshotHint">It has no tables yet.</li>}
                            </ul>
                        )}
                    </div>
                ))}
                {adding ? (
                    <form className="runAdd" aria-label="Connect a database" onSubmit={e => { e.preventDefault(); act(() => setOwnDatabases(projectId, [...own, adding]), 'Could not save that database', next => { setFound(next); setAdding(null); }); }}>
                        <input autoFocus aria-label="Name" placeholder="What to call it" value={adding.name} maxLength={80} onChange={e => setAdding({ ...adding, name: e.target.value })} />
                        <input aria-label="Address" placeholder="mysql://user:password@host/name" value={adding.url} spellCheck={false} autoComplete="off" onChange={e => setAdding({ ...adding, url: e.target.value })} />
                        <p className="headshotHint">{found?.kinds.join(', ')}. The password is kept on this computer and is never shown again.</p>
                        <button type="submit" className="primaryButton" disabled={busy || !adding.name.trim() || !adding.url.trim()}>Connect</button>
                    </form>
                ) : (
                    <button type="button" className="linkButton dbConnect" onClick={() => setAdding({ name: '', url: '' })}>Connect a database</button>
                )}
            </aside>

            <section className="dbMain" aria-label="Query and rows">
                {!at ? <div className="editEmpty">Choose a database on the left to look through its tables or run a query.</div> : (
                    <>
                        <div className="dbQuery">
                            {box ? box(boxProps) : <Suspense fallback={<div className="sqlBox" />}><SqlBox {...boxProps} /></Suspense>}
                            <div className="dbBar">
                                <button type="button" className="primaryButton" disabled={busy || !sql.trim()} title="Run the query (Ctrl+Enter)" onClick={() => run(sure === `query ${sql.trim()}`)}>{sure === `query ${sql.trim()}` ? 'Yes, run it: it changes data' : 'Run'}</button>
                                {saved.length > 0 && (
                                    <select aria-label="Saved queries" value="" onChange={e => { const query = saved[Number(e.target.value)]; if (query) bring(query.sql); }}>
                                        <option value="">Saved…</option>
                                        {saved.map((query, index) => <option key={query.name} value={index}>{query.name}</option>)}
                                    </select>
                                )}
                                {history.length > 0 && (
                                    <select aria-label="Queries run before" value="" onChange={e => { if (e.target.value) bring(history[Number(e.target.value)]); }}>
                                        <option value="">History…</option>
                                        {history.map((text, index) => <option key={text} value={index}>{text.replace(/\s+/g, ' ').slice(0, 70)}</option>)}
                                    </select>
                                )}
                                <button
                                    type="button" className="secondaryButton" disabled={busy || !sql.trim()} title="Keep this query with the project"
                                    onClick={() => { const name = window.prompt('A name for this query'); if (name?.trim()) act(() => setSavedQueries(projectId, [...(found?.queries ?? []).filter(query => query.name !== name.trim()), { name: name.trim(), key: at.key, sql }]), 'Could not save that query', setFound); }}
                                >
                                    Save query
                                </button>
                                <span className="dbWhere" title={database?.address}>{database?.name}{at.table ? ` › ${at.table}` : ''}</span>
                            </div>
                        </div>
                        {error && <div className="agentError" role="alert">{error}</div>}
                        {said && <div className="gitSaid" role="status">{said}</div>}
                        {rows && ask && (
                            <form className="dbBar" aria-label="Rows shown" onSubmit={e => { e.preventDefault(); look(at.key, { ...ask, offset: 0, contains: filter || null }); }}>
                                <input aria-label="Only rows holding" placeholder="Only rows holding this text, in any column" value={filter} onChange={e => setFilter(e.target.value)} />
                                <button type="submit" className="secondaryButton" disabled={busy}>Filter</button>
                                <span className="dbCount" role="status">{rows.total === 0 ? 'No rows' : `${rows.offset + 1} to ${rows.offset + rows.rows.length} of ${rows.total}`}</span>
                                <button type="button" className="secondaryButton" disabled={busy || rows.offset === 0} onClick={() => look(at.key, { ...ask, offset: Math.max(0, rows.offset - PAGE) })}>Previous</button>
                                <button type="button" className="secondaryButton" disabled={busy || rows.offset + rows.rows.length >= rows.total} onClick={() => look(at.key, { ...ask, offset: rows.offset + PAGE })}>Next</button>
                            </form>
                        )}
                        {shown && shown.columns.length > 0 && (
                            <>
                                <div className="dbGrid">
                                    <table>
                                        <thead>
                                            <tr>
                                                {shown.columns.map(column => (
                                                    <th key={column}>
                                                        {rows && ask ? <button type="button" title="Put the rows in order of this column. Again for the other way" onClick={() => look(at.key, { ...ask, offset: 0, order: column, descending: ask.order === column && !ask.descending })}>{column}{ask.order === column ? (ask.descending ? ' ↓' : ' ↑') : ''}</button> : column}
                                                    </th>
                                                ))}
                                                {canEdit && <th aria-label="Delete" />}
                                            </tr>
                                        </thead>
                                        <tbody>
                                            {rows && fresh && (
                                                <tr className="dbFresh">
                                                    {shown.columns.map(column => (
                                                        <td key={column}><input aria-label={`${column} of the new row`} placeholder={known.find(table => table.name === at.table)?.columns.find(one => one.name === column)?.type.toLowerCase() ?? ''} value={fresh[column] ?? ''} onChange={e => { setFresh({ ...fresh, [column]: e.target.value }); setSure(''); }} onKeyDown={e => { if (e.key === 'Enter') addRow(); if (e.key === 'Escape') setFresh(null); }} /></td>
                                                    ))}
                                                    {canEdit && <td className="dbRowWay" />}
                                                </tr>
                                            )}
                                            {shown.rows.map((row, index) => (
                                                <tr key={index}>
                                                    {row.map((value, column) => (
                                                        <td key={column} className={value === null ? 'null' : typeof value === 'number' ? 'number' : ''} title={canEdit ? 'Double-click to change' : undefined} onDoubleClick={() => { if (canEdit) { setEditing({ row: index, column, value: value === null ? '' : String(value) }); setSure(''); } }}>
                                                            {editing?.row === index && editing.column === column ? (
                                                                <form onSubmit={e => { e.preventDefault(); saveCell(); }}>
                                                                    <input autoFocus aria-label={`New value for ${shown.columns[column]}`} value={editing.value} onChange={e => { setEditing({ ...editing, value: e.target.value }); setSure(''); }} onKeyDown={e => { if (e.key === 'Escape') { setEditing(null); setSure(''); } }} />
                                                                    <button type="submit" className="linkButton" disabled={busy}>{sure.startsWith('cell ') ? 'Yes, change it' : 'Save'}</button>
                                                                </form>
                                                            ) : value === null ? 'NULL' : String(value)}
                                                        </td>
                                                    ))}
                                                    {canEdit && <td className="dbRowWay"><button type="button" className="linkButton" disabled={busy} aria-label={`Delete row ${index + 1}`} onClick={() => removeRow(index)}>{sure === `row ${index}` ? 'Yes, delete' : 'Delete'}</button></td>}
                                                </tr>
                                            ))}
                                        </tbody>
                                    </table>
                                </div>
                                <div className="dbBar dbFoot">
                                    {answer && <span className="dbCount" role="status">{answer.rows.length}{answer.cut ? ' or more' : ''} {answer.rows.length === 1 ? 'row' : 'rows'} in {answer.seconds} s{answer.cut ? '. Export gives up to 50,000.' : ''}</span>}
                                    {rows && !canEdit && <span className="dbCount">This has no key, so its rows are changed with a query.</span>}
                                    {rows && at.table && known.find(table => table.name === at.table)?.kind !== 'view' && (fresh
                                        ? <span className="dbAddWays"><button type="button" className="primaryButton" disabled={busy} onClick={addRow}>{sure === 'add' ? 'Yes, add it' : 'Add this row'}</button><button type="button" className="secondaryButton" onClick={() => { setFresh(null); setSure(''); }}>Cancel</button><span className="dbCount">Leave a column empty for the table's own value.</span></span>
                                        : <button type="button" className="secondaryButton" disabled={busy} onClick={() => { setFresh({}); setSure(''); }}>Add a row</button>)}
                                    <button type="button" className="secondaryButton" disabled={busy} title={rows ? 'Saves the rows shown as a file a spreadsheet opens' : 'Runs the query again for every row, up to 50,000, and saves them as a file'} onClick={exported}>Export CSV</button>
                                </div>
                            </>
                        )}
                        {shown && shown.columns.length === 0 && !said && <p className="headshotHint">It gave no rows back.</p>}
                    </>
                )}
            </section>
        </div>
    );
}
