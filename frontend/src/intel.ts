import { useEffect, useRef, useState } from 'react';
import { getIntel, showInIntel, type IntelLanguage, type Problem } from './api';

export const TELL_MS = 350;  // how long typing pauses before the servers are told what a file holds now
export const LOOK_MS = 1500;  // how often what is wrong is read again

// How many of each kind there are, for the status bar
export function countOf(problems: Problem[]) {
    return { errors: problems.filter(item => item.kind === 'error').length, warnings: problems.filter(item => item.kind === 'warning').length };
}

export function summary(problems: Problem[]) {
    const { errors, warnings } = countOf(problems);

    if (!errors && !warnings) return 'No problems';

    return [errors && `${errors} ${errors === 1 ? 'error' : 'errors'}`, warnings && `${warnings} ${warnings === 1 ? 'warning' : 'warnings'}`].filter(Boolean).join(', ');
}

// The problems file by file, in the order they came: by file, worst first
export function byFile(problems: Problem[]): { path: string; problems: Problem[] }[] {
    const groups: { path: string; problems: Problem[] }[] = [];

    for (const problem of problems) {
        const last = groups[groups.length - 1];

        if (last && last.path === problem.path) last.problems.push(problem);
        else groups.push({ path: problem.path, problems: [problem] });
    }

    return groups;
}

// What the language servers know about a project. tell is called with what a file holds each time it is shown or
// changed; problems is everything they say is wrong, kept up to date; missing is each language the owner has opened a
// file of whose server is not on this computer
export function useIntel(projectId: string) {
    const [problems, setProblems] = useState<Problem[]>([]);
    const [languages, setLanguages] = useState<IntelLanguage[]>([]);
    const [missing, setMissing] = useState<string[]>([]);
    const [watching, setWatching] = useState(false);
    const waiting = useRef<Record<string, number>>({});

    useEffect(() => {
        setProblems([]);
        setMissing([]);
        setWatching(false);
    }, [projectId]);

    const look = () => getIntel(projectId).then(found => { setProblems(found.problems); setLanguages(found.languages); }).catch(() => {});

    useEffect(() => {
        if (!watching) return;

        const timer = window.setInterval(look, LOOK_MS);

        look();

        return () => window.clearInterval(timer);
    }, [projectId, watching]);

    function tell(path: string, text: string) {
        window.clearTimeout(waiting.current[path]);
        waiting.current[path] = window.setTimeout(() => {
            showInIntel(projectId, path, text)
                .then(said => {
                    if (!said.language) return;

                    setWatching(true);
                    setMissing(now => [...new Set([...now.filter(id => id !== said.language || !said.installed), ...(said.missing ?? (said.installed ? [] : [said.language!]))])]);
                })
                .catch(() => {});
        }, TELL_MS);
    }

    return { problems, languages, missing: languages.filter(language => missing.includes(language.id)), tell, look };
}
