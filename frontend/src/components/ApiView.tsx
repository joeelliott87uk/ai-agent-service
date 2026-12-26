import { useEffect, useState } from 'react';
import { Play, Plus, Trash2, X } from 'lucide-react';
import {
    getApiRequests, getApiRoutes, importApiRequests, readApiRequest, runApiRequests, removeApiRequest, saveApiRequest, sendApiRequest, setApiEnvironments,
    type ApiAnswer, type ApiPair, type ApiRequest, type ApiRequests, type ApiRoute, type ApiRunResult, type ApiValue,
} from '../api';

const EMPTY: ApiRequest = { method: 'GET', url: '', query: [], headers: [], body: { kind: 'none', text: '' }, checks: [] };
const BODIES = [['none', 'No body'], ['json', 'JSON'], ['text', 'Text'], ['form', 'Form, one name=value a line'], ['multipart', 'Form with files: name=value, or name=@file/in/project']];
const CHECK_NAMES: Record<string, string> = { status: 'Status is', contains: 'Body contains', json: 'JSON value at', time: 'Takes at most (ms)' };

function reason(problem: unknown, fallback: string) {
    return problem instanceof Error ? problem.message : fallback;
}

// JSON set out to be read, and anything else as it came
function pretty(text: string) {
    try { return JSON.stringify(JSON.parse(text), null, 2); } catch { return text; }
}

function sized(bytes: number) {
    return bytes < 1024 ? `${bytes} B` : bytes < 1024 * 1024 ? `${(bytes / 1024).toFixed(1)} KB` : `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

// Names with values, one a line, each with a tick to leave it out without losing it
function Pairs({ label, pairs, onChange }: { label: string; pairs: ApiPair[]; onChange: (next: ApiPair[]) => void }) {
    const set = (index: number, change: Partial<ApiPair>) => onChange(pairs.map((pair, at) => (at === index ? { ...pair, ...change } : pair)));

    return (
        <fieldset className="apiPairs">
            <legend>{label}</legend>
            {pairs.map((pair, index) => (
                <div key={index} className="apiPair">
                    <input type="checkbox" aria-label={`Send ${pair.name || `${label} ${index + 1}`}`} checked={pair.on} onChange={e => set(index, { on: e.target.checked })} />
                    <input aria-label={`${label} name ${index + 1}`} placeholder="Name" value={pair.name} spellCheck={false} onChange={e => set(index, { name: e.target.value })} />
                    <input aria-label={`${label} value ${index + 1}`} placeholder="Value" value={pair.value} spellCheck={false} onChange={e => set(index, { value: e.target.value })} />
                    <button type="button" className="treeButton" aria-label={`Remove ${label} ${index + 1}`} onClick={() => onChange(pairs.filter((_, at) => at !== index))}><X size={12} /></button>
                </div>
            ))}
            <button type="button" className="linkButton" onClick={() => onChange([...pairs, { name: '', value: '', on: true }])}>Add</button>
        </fieldset>
    );
}

// Trying the project's API: saved requests and the routes its servers describe down the left, and on the right one
// request with the answer it got. Requests are files in the project, and values like the server's address or a key come
// from an environment
export default function ApiView({ projectId }: { projectId: string }) {
    const [found, setFound] = useState<ApiRequests | null>(null);
    const [routes, setRoutes] = useState<ApiRoute[] | null>(null);
    const [request, setRequest] = useState<ApiRequest>(EMPTY);
    const [path, setPath] = useState('');  // where it is saved, or will be: a name, or a collection and a name
    const [opened, setOpened] = useState('');  // the saved request this came from
    const [environment, setEnvironmentNow] = useState<string>(() => { try { return window.localStorage.getItem(`api-environment ${projectId}`) ?? ''; } catch { return ''; } });
    const [values, setValues] = useState<{ name: string; rows: (ApiValue & { key: string })[] } | null>(null);  // the environment being edited
    const [answer, setAnswer] = useState<ApiAnswer | null>(null);
    const [ran, setRan] = useState<{ what: string; results: ApiRunResult[] } | null>(null);  // how a whole collection went
    const [heads, setHeads] = useState(false);
    const [sure, setSure] = useState(false);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const [said, setSaid] = useState('');

    useEffect(() => { getApiRequests(projectId).then(setFound).catch(problem => setError(reason(problem, 'Could not load the requests'))); }, [projectId]);

    async function act<T>(work: () => Promise<T>, fallback: string, then: (result: T) => void) {
        setBusy(true);
        setError('');
        setSaid('');
        setSure(false);

        try {
            then(await work());
        } catch (problem) {
            setError(reason(problem, fallback));
        } finally {
            setBusy(false);
        }
    }

    function setEnvironment(name: string) {
        setEnvironmentNow(name);
        try { window.localStorage.setItem(`api-environment ${projectId}`, name); } catch { /* for this visit only */ }
    }

    const chosen = () => (found && Object.keys(found.environments).includes(environment) ? environment : null);

    function runAll(collection: string | null) {
        act(() => runApiRequests(projectId, collection, chosen()), 'Could not run those', results => { setRan({ what: collection === null ? 'Every request' : collection || 'Requests outside a collection', results }); setValues(null); });
    }

    async function bring(file: File | undefined) {
        if (!file) return;

        const text = await file.text();

        act(() => importApiRequests(projectId, text), 'Could not bring that in', got => { setFound(got); setSaid(`Brought in ${got.made} ${got.made === 1 ? 'request' : 'requests'}.`); });
    }

    function show(next: ApiRequest, at: string, from: string) {
        setRequest(next);
        setPath(at);
        setOpened(from);
        setAnswer(null);
        setRan(null);
    }

    const change = (part: Partial<ApiRequest>) => setRequest({ ...request, ...part });
    const environments = Object.keys(found?.environments ?? {});
    const collections = [...new Set((found?.requests ?? []).map(one => one.collection))].sort();

    function editValues(name: string) {
        setValues({ name, rows: Object.entries(found?.environments[name] ?? {}).map(([key, value]) => ({ key, ...value })) });
    }

    function saveValues() {
        if (!values || !found) return;

        const name = values.name.trim();
        const next = { ...found.environments, [name]: Object.fromEntries(values.rows.filter(row => row.key.trim()).map(row => [row.key.trim(), { value: row.value, private: row.private }])) };

        act(() => setApiEnvironments(projectId, next), 'Could not save those values', saved => { setFound(saved); setValues(null); setEnvironment(name); setSaid(`Saved the values of ${name}.`); });
    }

    return (
        <div className="dbView apiView">
            <aside className="dbSide" aria-label="Requests">
                <div className="apiEnvironment">
                    <select aria-label="Environment" value={environments.includes(environment) ? environment : ''} title="Where {{values}} in a request are filled from" onChange={e => setEnvironment(e.target.value)}>
                        <option value="">No environment</option>
                        {environments.map(name => <option key={name} value={name}>{name}</option>)}
                    </select>
                    <button type="button" className="linkButton" onClick={() => editValues(environments.includes(environment) ? environment : '')}>{environments.includes(environment) ? 'Values' : 'New'}</button>
                </div>

                <div className="jobSection gitHead">
                    <span>Saved</span>
                    <span className="apiHeadWays">
                        <button type="button" className="treeButton" aria-label="Run every request" title="Send every saved request and see which pass their checks" disabled={busy || !found?.requests.length} onClick={() => runAll(null)}><Play size={12} /></button>
                        <button type="button" className="treeButton" aria-label="New request" title="Start a new request" onClick={() => show(EMPTY, '', '')}><Plus size={13} /></button>
                    </span>
                </div>
                {found?.requests.length === 0 && <p className="headshotHint">None yet. They are kept as files in this project's api-requests folder, so they go into git with the code.</p>}
                {collections.map(collection => (
                    <div key={collection} role="group" aria-label={collection || 'Requests'}>
                        {collection && <div className="apiCollection"><span>{collection}</span><button type="button" className="treeButton" aria-label={`Run ${collection}`} title="Send every request in this collection" disabled={busy} onClick={() => runAll(collection)}><Play size={11} /></button></div>}
                        {found!.requests.filter(one => one.collection === collection).map(one => (
                            <button key={one.path} type="button" className={`dbName apiSaved ${opened === one.path ? 'active' : ''}`} title={`${one.method} ${one.url}`} onClick={() => act(() => readApiRequest(projectId, one.path), 'Could not open that request', got => show(got, one.path, one.path))}>
                                <span className={`apiMethod ${one.method.toLowerCase()}`}>{one.method}</span><span>{one.name}</span>
                            </button>
                        ))}
                    </div>
                ))}

                <label className="linkButton apiImport" title="Brings in a collection exported from Postman (Collection v2.1) as request files">
                    Import from Postman<input type="file" accept=".json,application/json" aria-label="Import from Postman" hidden onChange={e => { bring(e.target.files?.[0]); e.target.value = ''; }} />
                </label>

                <div className="jobSection gitHead"><span>Routes</span><button type="button" className="linkButton" disabled={busy} title="Asks this project's running servers for the routes they have" onClick={() => act(() => getApiRoutes(projectId), 'Could not look for routes', setRoutes)}>Find</button></div>
                {routes === null && <p className="headshotHint">A server that describes its routes, as FastAPI does, lists them here while it is running.</p>}
                {routes?.length === 0 && <p className="headshotHint">No running server of this project describes its routes. Start it first.</p>}
                {routes?.map(route => (
                    <button key={`${route.method} ${route.path}`} type="button" className="dbName apiSaved" title={route.about || `${route.method} ${route.path}`} onClick={() => show(route.request, '', '')}>
                        <span className={`apiMethod ${route.method.toLowerCase()}`}>{route.method}</span><span>{route.path}</span>
                    </button>
                ))}
            </aside>

            <section className="dbMain apiMain" aria-label="Request">
                {values ? (
                    <form className="apiValues" aria-label="Values of an environment" onSubmit={e => { e.preventDefault(); saveValues(); }}>
                        <label>Environment<input aria-label="Environment name" placeholder="Such as Local or Live" value={values.name} onChange={e => setValues({ ...values, name: e.target.value })} /></label>
                        <p className="headshotHint">Write a value into a request as {'{{name}}'}. Tick Private for a key or a password: it is kept in a file git leaves out, and is not shown again.</p>
                        {values.rows.map((row, index) => (
                            <div key={index} className="apiPair apiValueRow">
                                <input aria-label={`Value name ${index + 1}`} placeholder="Name, such as base" value={row.key} spellCheck={false} onChange={e => setValues({ ...values, rows: values.rows.map((one, at) => (at === index ? { ...one, key: e.target.value } : one)) })} />
                                <input aria-label={`Value ${index + 1}`} placeholder="Value" value={row.value} spellCheck={false} autoComplete="off" onChange={e => setValues({ ...values, rows: values.rows.map((one, at) => (at === index ? { ...one, value: e.target.value } : one)) })} />
                                <label className="searchWay"><input type="checkbox" checked={row.private} onChange={e => setValues({ ...values, rows: values.rows.map((one, at) => (at === index ? { ...one, private: e.target.checked } : one)) })} />Private</label>
                                <button type="button" className="treeButton" aria-label={`Remove value ${index + 1}`} onClick={() => setValues({ ...values, rows: values.rows.filter((_, at) => at !== index) })}><X size={12} /></button>
                            </div>
                        ))}
                        <div className="dbBar">
                            <button type="button" className="secondaryButton" onClick={() => setValues({ ...values, rows: [...values.rows, { key: '', value: '', private: false }] })}>Add a value</button>
                            <button type="submit" className="primaryButton" disabled={busy || !values.name.trim()}>Save values</button>
                            <button type="button" className="secondaryButton" onClick={() => setValues(null)}>Cancel</button>
                        </div>
                        {error && <div className="agentError" role="alert">{error}</div>}
                    </form>
                ) : ran ? (
                    <section className="apiRan" aria-label="How they went">
                        <div className="dbBar">
                            <b>{ran.what}</b>
                            <span className="dbCount" role="status">{ran.results.filter(one => !one.error && one.failed.length === 0).length} of {ran.results.length} went as they should</span>
                            <button type="button" className="secondaryButton" onClick={() => setRan(null)}>Close</button>
                        </div>
                        {error && <div className="agentError" role="alert">{error}</div>}
                        <ul className="apiRanList">
                            {ran.results.map(one => (
                                <li key={one.path}>
                                    <span className={`light ${one.error || one.failed.length ? 'red' : ''}`} role="img" aria-label={one.error || one.failed.length ? 'Failed' : 'Went as it should'} />
                                    <button type="button" className="testName" onClick={() => act(() => readApiRequest(projectId, one.path), 'Could not open that request', got => show(got, one.path, one.path))}>{one.path}</button>
                                    <span className="dbCount">{one.status === null ? 'not sent' : `${one.status}, ${one.ms} ms`}{one.checks ? `, ${one.checks - one.failed.length} of ${one.checks} checks` : ', no checks'}</span>
                                    {(one.error || one.failed.length > 0) && <span className="apiRanWhy">{one.error || one.failed.join('; ')}</span>}
                                </li>
                            ))}
                        </ul>
                    </section>
                ) : (
                    <>
                        <form className="apiLine" onSubmit={e => { e.preventDefault(); act(() => sendApiRequest(projectId, request, chosen()), 'Could not send that', setAnswer); }}>
                            <select aria-label="Method" value={request.method} onChange={e => change({ method: e.target.value })}>{(found?.methods ?? ['GET']).map(method => <option key={method}>{method}</option>)}</select>
                            <input aria-label="Address" placeholder="{{base}}/users or http://localhost:8000/users" value={request.url} spellCheck={false} onChange={e => change({ url: e.target.value })} />
                            <button type="submit" className="primaryButton" disabled={busy || !request.url.trim()}>{busy ? 'Sending…' : 'Send'}</button>
                        </form>
                        <div className="dbBar">
                            <input aria-label="Save as" placeholder="Save as: a name, or collection/name" value={path} spellCheck={false} onChange={e => setPath(e.target.value)} />
                            <button type="button" className="secondaryButton" disabled={busy || !path.trim()} onClick={() => act(() => saveApiRequest(projectId, path.trim(), request), 'Could not save that request', saved => { setFound(saved); setOpened(path.trim()); setSaid('Saved.'); })}>Save</button>
                            {opened && <button type="button" className="secondaryButton" disabled={busy} onClick={() => (sure ? act(() => removeApiRequest(projectId, opened), 'Could not delete that request', saved => { setFound(saved); show(EMPTY, '', ''); }) : setSure(true))}><Trash2 size={13} />{sure ? 'Yes, delete it' : 'Delete'}</button>}
                        </div>
                        {error && <div className="agentError" role="alert">{error}</div>}
                        {said && <div className="gitSaid" role="status">{said}</div>}

                        <div className="apiParts">
                            <Pairs label="Query" pairs={request.query} onChange={query => change({ query })} />
                            <Pairs label="Headers" pairs={request.headers} onChange={headers => change({ headers })} />
                            <fieldset className="apiPairs">
                                <legend>Body</legend>
                                <select aria-label="Body kind" value={request.body.kind} onChange={e => change({ body: { ...request.body, kind: e.target.value } })}>{BODIES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select>
                                {request.body.kind !== 'none' && <textarea aria-label="Body" value={request.body.text} spellCheck={false} rows={6} onChange={e => change({ body: { ...request.body, text: e.target.value } })} />}
                            </fieldset>
                            <fieldset className="apiPairs">
                                <legend>Checks</legend>
                                {request.checks.map((check, index) => {
                                    const set = (part: Partial<typeof check>) => change({ checks: request.checks.map((one, at) => (at === index ? { ...one, ...part } : one)) });

                                    return (
                                        <div key={index} className="apiPair apiCheck">
                                            <select aria-label={`Check ${index + 1}`} value={check.kind} onChange={e => set({ kind: e.target.value })}>{(found?.checks ?? Object.keys(CHECK_NAMES)).map(kind => <option key={kind} value={kind}>{CHECK_NAMES[kind] ?? kind}</option>)}</select>
                                            {check.kind === 'json' ? <input aria-label={`Check ${index + 1} path`} placeholder="items.0.id" value={check.path} spellCheck={false} onChange={e => set({ path: e.target.value })} /> : <span />}
                                            <input aria-label={`Check ${index + 1} value`} placeholder={check.kind === 'status' ? '200' : check.kind === 'time' ? '500' : 'What it should be'} value={check.value} spellCheck={false} onChange={e => set({ value: e.target.value })} />
                                            <button type="button" className="treeButton" aria-label={`Remove check ${index + 1}`} onClick={() => change({ checks: request.checks.filter((_, at) => at !== index) })}><X size={12} /></button>
                                        </div>
                                    );
                                })}
                                <button type="button" className="linkButton" onClick={() => change({ checks: [...request.checks, { kind: 'status', path: '', value: '200' }] })}>Add a check</button>
                            </fieldset>
                        </div>

                        {answer && (
                            <section className="apiAnswer" aria-label="Answer">
                                <div className="dbBar">
                                    <span className={`apiStatus ${answer.status < 300 ? 'good' : answer.status < 400 ? 'moved' : 'bad'}`} role="status">{answer.status} {answer.reason}</span>
                                    <span className="dbCount">{answer.ms} ms</span>
                                    <span className="dbCount">{sized(answer.size)}</span>
                                    <span className="dbCount">{answer.kind}</span>
                                    <button type="button" className="linkButton" aria-expanded={heads} onClick={() => setHeads(!heads)}>{heads ? 'Hide headers' : `${answer.headers.length} headers`}</button>
                                </div>
                                {answer.checks.length > 0 && (
                                    <ul className="apiChecks" aria-label="Checks">
                                        {answer.checks.map((check, index) => <li key={index}><span className={`light ${check.held ? '' : 'red'}`} role="img" aria-label={check.held ? 'Held' : 'Failed'} />{CHECK_NAMES[check.kind] ?? check.kind} {check.path} {check.value}<span className="dbCount">{check.found}</span></li>)}
                                    </ul>
                                )}
                                {heads && <pre className="testMessage">{answer.headers.map(head => `${head.name}: ${head.value}`).join('\n')}</pre>}
                                <pre className="apiBody" aria-label="Body of the answer">{answer.binary ? 'The answer is not text, so it is not shown.' : pretty(answer.body) || 'The answer had no body.'}</pre>
                                {answer.cut && <p className="headshotHint">Only the first part of the answer is shown.</p>}
                            </section>
                        )}
                    </>
                )}
            </section>
        </div>
    );
}
