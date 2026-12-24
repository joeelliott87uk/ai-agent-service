import { Children, isValidElement, memo, useEffect, useRef, useState } from 'react';
import type { ReactElement, ReactNode } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { Check, Copy, CornerDownLeft } from 'lucide-react';
import { applyCode, useEditorOpen } from '../applyCode';

type MarkdownProps = { text: string };

type CodeProps = { className?: string; children?: ReactNode };

function textOf(node: ReactNode): string {
    if (typeof node === 'string' || typeof node === 'number') return String(node);
    if (Array.isArray(node)) return node.map(textOf).join('');
    if (isValidElement(node)) return textOf((node as ReactElement<CodeProps>).props.children);
    return '';
}

function languageOf(node: ReactNode): string {
    const code = Children.toArray(node)[0];
    const className = isValidElement(code) ? (code as ReactElement<CodeProps>).props.className ?? '' : '';
    return /language-([\w+#-]+)/.exec(className)?.[1] ?? '';
}

// Line numbers are drawn by CSS, so they are never part of what gets copied or selected
const CodeBlock = memo(function CodeBlock({ children }: { children: ReactNode }) {
    const [state, setState] = useState<'idle' | 'copied' | 'failed'>('idle');
    const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
    const code = textOf(children).replace(/\n$/, '');
    const language = languageOf(children);
    const canApply = useEditorOpen();  // only in Code, with a file open to take it

    useEffect(() => () => clearTimeout(timer.current), []);

    async function copy() {
        try {
            await navigator.clipboard.writeText(code);
            setState('copied');
        } catch {
            setState('failed');
        }

        clearTimeout(timer.current);
        timer.current = setTimeout(() => setState('idle'), 1500);
    }

    return (
        <div className="codeBlock">
            <div className="codeHeader">
                <span className="codeLanguage">{language}</span>
                {canApply && (
                    <button type="button" className="codeCopy" title="Puts this in the file in the editor, at the cursor or in place of what is selected. Ctrl+Z takes it back" onClick={() => applyCode(code)}>
                        <CornerDownLeft size={14} />
                        Apply
                    </button>
                )}
                <button type="button" className="codeCopy" onClick={copy}>
                    {state === 'copied' ? <Check size={14} /> : <Copy size={14} />}
                    {state === 'copied' ? 'Copied' : state === 'failed' ? 'Copy failed' : 'Copy'}
                </button>
            </div>
            <pre>
                <code>
                    {code.split('\n').map((line, i) => (
                        <span key={i} className="codeLine">{line}{'\n'}</span>
                    ))}
                </code>
            </pre>
        </div>
    );
});

const components = {
    a: ({ href, children }: { href?: string; children?: ReactNode }) => (
        <a href={href} target="_blank" rel="noopener noreferrer">{children}</a>
    ),
    pre: ({ children }: { children?: ReactNode }) => <CodeBlock>{children}</CodeBlock>,
};

const Markdown = memo(function Markdown({ text }: MarkdownProps) {
    return (
        <div className="markdown">
            <ReactMarkdown remarkPlugins={[remarkGfm]} components={components}>
                {text}
            </ReactMarkdown>
        </div>
    );
});

export default Markdown;