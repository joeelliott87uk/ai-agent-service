import { useState } from 'react';
import { replaceInProject, searchProject, type Found, type SearchHow } from '../api';

type SearchViewProps = { projectId: string; onOpen: (path: string, line: number) => void; onMoved?: () => void };

// Searching every file in the project, and replacing what was found. Replacing shows what it will change first: the
// results are the preview, and it takes a second press
export default function SearchView({ projectId, onOpen, onMoved }: SearchViewProps) {
    const [query, setQuery] = useState('');
    const [replacement, setReplacement] = useState('');
    const [how, setHow] = useState<SearchHow>({ regex: false, case: false, word: false, only: '' });
    const [found, setFound] = useState<Found | null>(null);
    const [sure, setSure] = useState(false);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const [said, setSaid] = useState('');

    async function search(e?: React.FormEvent) {
        e?.preventDefault();

        if (!query) return;

        setBusy(true);
        setError('');
        setSaid('');
        setSure(false);

        try {
            setFound(await searchProject(projectId, query, how));
        } catch (problem) {
            setFound(null);
            setError(problem instanceof Error ? problem.message : 'Could not search');
        } finally {
            setBusy(false);
        }
    }

    async function replace() {
        if (!sure) return setSure(true);

        setBusy(true);
        setError('');

        try {
            const done = await replaceInProject(projectId, query, replacement, how);

            setSaid(`Replaced ${done.count} in ${done.changed.length} ${done.changed.length === 1 ? 'file' : 'files'}.`);
            setFound(null);
            onMoved?.();
        } catch (problem) {
            setError(problem instanceof Error ? problem.message : 'Could not replace');
        } finally {
            setBusy(false);
            setSure(false);
        }
    }

    const toggle = (key: 'regex' | 'case' | 'word', label: string, title: string) => (
        <label className="searchWay" title={title}><input type="checkbox" checked={how[key]} onChange={e => { setHow({ ...how, [key]: e.target.checked }); setSure(false); }} />{label}</label>
    );

    return (
        <div className="gitView searchView">
            <form className="gitPublish" aria-label="Search the project" onSubmit={search}>
                <label>Search<input value={query} aria-label="Search for" placeholder="Text to find in every file" spellCheck={false} autoComplete="off" onChange={e => { setQuery(e.target.value); setSure(false); }} /></label>
                <label>Replace with<input value={replacement} aria-label="Replace with" placeholder="Leave empty to only search" spellCheck={false} autoComplete="off" onChange={e => { setReplacement(e.target.value); setSure(false); }} /></label>
                <label>Only in<input value={how.only} aria-label="Only in these files" placeholder="Every file. Or patterns: *.py, src/*" spellCheck={false} autoComplete="off" onChange={e => { setHow({ ...how, only: e.target.value }); setSure(false); }} /></label>
                <div className="searchWays">{toggle('case', 'Match case', 'Capitals must match')}{toggle('word', 'Whole word', 'Not inside a longer word')}{toggle('regex', 'Pattern', 'The search is a regular expression')}</div>
                <button type="submit" className="primaryButton gitHubWide" disabled={busy || !query}>{busy ? 'Searching…' : 'Search'}</button>
            </form>
            {error && <div className="agentError" role="alert">{error}</div>}
            {said && <div className="gitSaid" role="status">{said}</div>}
            {found && (
                <>
                    <div className="jobSection gitHead" role="status">
                        {found.count === 0 ? 'Nothing found' : `${found.count}${found.cut ? ' or more' : ''} in ${found.files.length} ${found.files.length === 1 ? 'file' : 'files'}`}
                        {found.count > 0 && !found.cut && <button type="button" className="linkButton" disabled={busy} title="Replaces every one listed below. Check the list first" onClick={replace}>{sure ? `Yes, replace all ${found.count}` : 'Replace all'}</button>}
                    </div>
                    {found.cut && <p className="headshotHint">There are too many to list, so replacing is off. Narrow the search.</p>}
                    {found.files.map(file => (
                        <section key={file.path} aria-label={file.path}>
                            <h4 className="problemsFile searchFile">{file.path}<span className="problemsCount">{file.lines.length}</span></h4>
                            <ul className="problemsList">
                                {file.lines.map(line => (
                                    <li key={line.line}>
                                        <button type="button" className="searchLine" title={`${file.path}, line ${line.line}`} onClick={() => onOpen(file.path, line.line)}>
                                            <span className="searchNumber">{line.line}</span>
                                            <span className="searchText">{line.text.slice(0, line.hits[0][0]).trimStart()}<mark>{line.text.slice(line.hits[0][0], line.hits[0][1])}</mark>{line.text.slice(line.hits[0][1])}</span>
                                        </button>
                                    </li>
                                ))}
                            </ul>
                        </section>
                    ))}
                </>
            )}
        </div>
    );
}
