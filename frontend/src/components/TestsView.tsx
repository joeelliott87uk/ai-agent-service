import { useCallback, useEffect, useRef, useState } from 'react';
import { Bug, ChevronDown, ChevronRight, Play } from 'lucide-react';
import { findTests, getTestTree, runTestTree, type TestSet, type TreeTest } from '../api';

type TestsViewProps = {
    projectId: string;
    onOpen: (path: string, line?: number) => void;  // a path from the top of the project
    onTerminal: (id: string) => void;  // show the terminal a run is in
    onAsk: ((text: string, paths: string[]) => void) | null;  // hand a failure to an agent, when the project has one
    saved?: number;  // goes up when a file is saved, for running again on save
    onDebug?: (key: string, test: string) => void;  // run one test under the debugger
};

const LIGHTS = { passed: '', failed: 'red', skipped: 'amber', none: 'none' };
const SAID = { passed: 'Passed', failed: 'Failed', skipped: 'Skipped', none: 'Not run yet' };
const POLL_MS = 1200;

function reason(problem: unknown, fallback: string) {
    return problem instanceof Error ? problem.message : fallback;
}

function took(seconds: number | null) {
    return seconds === null || seconds < 0.0005 ? '' : seconds < 1 ? `${Math.round(seconds * 1000)} ms` : `${seconds.toFixed(1)} s`;
}

// Every test in the project, one by one: run one, a file or all of them, see which failed and why, and open a failure
// at the line it stopped on. Each set is one test runner in one folder. The run itself is in a terminal like any other
export default function TestsView({ projectId, onOpen, onTerminal, onAsk, onDebug, saved = 0 }: TestsViewProps) {
    const [sets, setSets] = useState<TestSet[] | null>(null);
    const [closed, setClosed] = useState<string[]>([]);  // the files folded away, as set key and path
    const [shown, setShown] = useState<string | null>(null);  // the failure whose message is open
    const [onSave, setOnSave] = useState(false);
    const [busy, setBusy] = useState('');  // the set being looked through
    const [error, setError] = useState('');
    const looked = useRef<string[]>([]);  // the sets already looked through once, so it is not done over and over

    const load = useCallback(() => getTestTree(projectId).then(setSets).catch(problem => setError(reason(problem, 'Could not load the tests'))), [projectId]);

    const find = useCallback(async (key: string) => {
        setBusy(key);
        setError('');

        try {
            setSets(await findTests(projectId, key));
        } catch (problem) {
            setError(reason(problem, 'Could not look for the tests'));
        } finally {
            setBusy('');
        }
    }, [projectId]);

    useEffect(() => { load(); }, [load]);

    // A set that has never been looked through is, once, when the view opens
    useEffect(() => {
        const next = sets?.find(set => set.ready && !set.found && !set.running && !looked.current.includes(set.key));

        if (next && !busy) {
            looked.current.push(next.key);
            find(next.key);
        }
    }, [sets, busy, find]);

    const running = sets?.some(set => set.running) ?? false;

    useEffect(() => {
        if (!running) return;

        const timer = window.setInterval(load, POLL_MS);
        return () => window.clearInterval(timer);
    }, [running, load]);

    async function run(set: TestSet, what: { tests?: string[]; files?: string[]; failed?: boolean } = {}, show = true) {
        setError('');

        try {
            const started = await runTestTree(projectId, set.key, what);

            setSets(started.tests);
            if (show) onTerminal(started.terminal.id);
        } catch (problem) {
            setError(reason(problem, 'Could not run the tests'));
        }
    }

    // On save, what failed is run again, or everything when nothing did. Quietly: the terminal is not brought forward
    const first = useRef(true);

    useEffect(() => {
        if (first.current) { first.current = false; return; }
        if (!onSave) return;

        for (const set of sets ?? []) {
            if (set.ready && !set.running) run(set, set.counts.failed > 0 ? { failed: true } : {}, false);
        }
    }, [saved]);  // eslint-disable-line react-hooks/exhaustive-deps

    const inProject = (set: TestSet, path: string) => (set.folder ? `${set.folder}/${path}` : path);

    function ask(set: TestSet, path: string, test: TreeTest) {
        const file = inProject(set, path);

        onAsk?.(`This test is failing: ${test.name} in ${file}${test.at ? `, at line ${test.at}` : ''}. Find out why and fix it. Fix the code if the code is wrong, and the test only if the test is wrong, and say which it was. Run it again to check (its id is ${test.id}).\n\n${test.message}`, [file]);
    }

    function row(set: TestSet, path: string, test: TreeTest) {
        const open = shown === `${set.key} ${test.id}`;

        return (
            <li key={test.id}>
                <div className="testLine">
                    <span className={`light ${LIGHTS[test.state]}`} role="img" aria-label={SAID[test.state]} title={SAID[test.state]} />
                    <button type="button" className="testName" title={`${test.name}. Open it`} onClick={() => onOpen(inProject(set, path), (test.state === 'failed' && test.at) || test.line || undefined)}>{test.name}</button>
                    <span className="testTook">{test.state === 'none' ? '' : took(test.seconds)}</span>
                    <span className="testWaysRow">
                        {onDebug && set.runner === 'pytest' && <button type="button" className="treeButton" aria-label={`Debug ${test.name}`} title="Run this test under the debugger, stopping at your breakpoints" disabled={set.running} onClick={() => onDebug(set.key, test.id)}><Bug size={12} /></button>}
                        <button type="button" className="treeButton" aria-label={`Run ${test.name}`} title="Run this test" disabled={set.running} onClick={() => run(set, { tests: [test.id] })}><Play size={12} /></button>
                    </span>
                </div>
                {test.state === 'failed' && (
                    <div className="testWhy">
                        <div className="testWays">
                            <button type="button" className="linkButton" aria-expanded={open} onClick={() => setShown(open ? null : `${set.key} ${test.id}`)}>{open ? 'Hide why' : 'Why'}</button>
                            {onAsk && <button type="button" className="linkButton" onClick={() => ask(set, path, test)}>Ask agent to fix</button>}
                        </div>
                        {open && <pre className="testMessage">{test.message || 'It did not say why.'}</pre>}
                    </div>
                )}
            </li>
        );
    }

    if (sets === null) return <div className="gitView">{error ? <div className="agentError" role="alert">{error}</div> : <p className="headshotHint">Looking for tests…</p>}</div>;

    return (
        <div className="gitView testsView">
            {error && <div className="agentError" role="alert">{error}</div>}
            {sets.length === 0 && <p className="headshotHint">No tests were found in this project. pytest, Vitest and Jest are looked for, in the project's folder and the folders straight under it.</p>}
            {sets.length > 0 && (
                <label className="searchWay" title="Each time a file is saved, the tests that failed are run again, or all of them when none did">
                    <input type="checkbox" checked={onSave} onChange={e => setOnSave(e.target.checked)} />Run again when a file is saved
                </label>
            )}
            {sets.map(set => {
                const total = set.counts.passed + set.counts.failed + set.counts.skipped + set.counts.none;
                const name = set.folder ? `${set.title} in ${set.folder}` : set.title;

                return (
                    <section key={set.key} aria-label={name} className="testSet">
                        <div className="jobSection gitHead">
                            <span>{name}</span>
                            {set.terminal && <button type="button" className="linkButton" onClick={() => onTerminal(set.terminal!)}>{set.running ? 'Running… show' : 'Show last run'}</button>}
                        </div>
                        {!set.ready && <p className="headshotHint">Cannot run yet: {set.needs.filter(need => !need.met).map(need => need.name.toLowerCase()).join(', ')} is not so.</p>}
                        <div className="gitActions">
                            <button type="button" className="primaryButton" disabled={!set.ready || set.running} onClick={() => run(set)}>Run all</button>
                            <button type="button" className="secondaryButton" disabled={!set.ready || set.running || set.counts.failed === 0} title="Runs again only the tests that failed last time" onClick={() => run(set, { failed: true })}>Run failed</button>
                            <button type="button" className="secondaryButton" disabled={!set.ready || set.running || busy !== ''} title="Looks for tests again, without running them" onClick={() => find(set.key)}>{busy === set.key ? 'Looking…' : 'Refresh'}</button>
                        </div>
                        {set.found && (
                            <p className="testCounts" role="status">
                                {total === 0 ? 'No tests found.' : `${total} ${total === 1 ? 'test' : 'tests'}: ${set.counts.passed} passed, ${set.counts.failed} failed${set.counts.skipped ? `, ${set.counts.skipped} skipped` : ''}${set.counts.none ? `, ${set.counts.none} not run` : ''}.`}
                                {total > set.counts.none && !set.covers_now && !set.running && ' Files have changed since.'}
                            </p>
                        )}
                        {set.errors.map(found => (
                            <div key={`${found.file} ${found.message.slice(0, 40)}`} className="testError" role="alert">
                                {found.file ? <button type="button" className="linkButton" onClick={() => onOpen(inProject(set, found.file))}>{found.file}</button> : <b>The tests</b>} could not be read:
                                <pre className="testMessage">{found.message}</pre>
                            </div>
                        ))}
                        {set.files.map(file => {
                            const folded = closed.includes(`${set.key} ${file.path}`);
                            const failed = file.tests.filter(test => test.state === 'failed').length;

                            return (
                                <div key={file.path} className="testFile">
                                    <div className="testLine testFileLine">
                                        <button type="button" className="treeButton" aria-label={`${folded ? 'Show' : 'Hide'} the tests in ${file.path}`} aria-expanded={!folded} onClick={() => setClosed(folded ? closed.filter(one => one !== `${set.key} ${file.path}`) : [...closed, `${set.key} ${file.path}`])}>
                                            {folded ? <ChevronRight size={13} /> : <ChevronDown size={13} />}
                                        </button>
                                        <button type="button" className="testName" title={`${file.path}. Open it`} onClick={() => onOpen(inProject(set, file.path))}>{file.path}</button>
                                        <span className={`testTook ${failed ? 'bad' : ''}`}>{failed ? `${failed} failed` : file.tests.length || ''}</span>
                                        <button type="button" className="treeButton" aria-label={`Run the tests in ${file.path}`} title="Run this file's tests" disabled={!set.ready || set.running} onClick={() => run(set, { files: [file.path] })}><Play size={12} /></button>
                                    </div>
                                    {!folded && file.tests.length > 0 && <ul className="testList">{file.tests.map(test => row(set, file.path, test))}</ul>}
                                    {!folded && file.tests.length === 0 && <p className="headshotHint testNone">Its tests show once it has run.</p>}
                                </div>
                            );
                        })}
                    </section>
                );
            })}
        </div>
    );
}
