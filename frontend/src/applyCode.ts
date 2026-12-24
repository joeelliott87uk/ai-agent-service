import { useEffect, useState } from 'react';

// Putting code from the chat into the file in the editor. A code block in a reply offers Apply only while an editor is
// open to take it, and the editor puts the code in at the cursor, in place of whatever is selected.
export const APPLY_CODE = 'code:apply-code';
const CHANGED = 'code:editor-open';
let open = 0;

export function editorIsOpen(is: boolean) {
    open = Math.max(0, open + (is ? 1 : -1));
    window.dispatchEvent(new Event(CHANGED));
}

export function applyCode(code: string) {
    window.dispatchEvent(new CustomEvent<string>(APPLY_CODE, { detail: code }));
}

export function useEditorOpen() {
    const [is, setIs] = useState(open > 0);

    useEffect(() => {
        const heard = () => setIs(open > 0);

        window.addEventListener(CHANGED, heard);
        heard();

        return () => window.removeEventListener(CHANGED, heard);
    }, []);

    return is;
}
