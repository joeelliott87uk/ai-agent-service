import { useEffect, useRef, useState } from 'react';
import { ExternalLink, RotateCw, Smartphone } from 'lucide-react';
import type { AddressAnswer } from '../api';

// Screens to look at a page on, from the narrowest phone to the widest desk. Any other size is typed in beside them
const SCREENS: { name: string; width: number; height: number }[] = [
    { name: 'Folding phone, closed', width: 280, height: 653 },
    { name: 'Small phone', width: 320, height: 568 },
    { name: 'Phone', width: 390, height: 844 },
    { name: 'Large phone', width: 430, height: 932 },
    { name: 'Tablet', width: 768, height: 1024 },
    { name: 'Large tablet', width: 1024, height: 1366 },
    { name: 'Laptop', width: 1366, height: 768 },
    { name: 'Desktop', width: 1920, height: 1080 },
    { name: 'Wide', width: 2560, height: 1440 },
    { name: 'Ultra-wide', width: 3440, height: 1440 },
    { name: 'Double-wide', width: 5120, height: 1440 },
];
const WAIT_MS = 2000;  // how long before an address that did not answer is asked again, since its server may still be starting
const LEAST = 120;
const MOST = 8000;

type LiveViewProps = {
    addresses: { name: string; address: string }[];  // the servers that are running, and where
    ask?: (address: string) => Promise<AddressAnswer>;  // how an address answers, so that an empty page comes with its reason
};

function whole(text: string) {
    const typed = text.trim();

    return typed && !/^https?:\/\//i.test(typed) ? `http://${typed}` : typed;
}

// A running page, shown in the window at any screen size. A screen bigger than the panel is drawn smaller to fit, with
// every pixel of it there, so a layout for an ultra-wide desk can be checked from a laptop
export default function LiveView({ addresses, ask }: LiveViewProps) {
    const [typed, setTyped] = useState(addresses[0]?.address ?? '');
    const [shown, setShown] = useState(addresses[0]?.address ?? '');
    const [size, setSize] = useState<{ width: number; height: number } | null>(null);  // null fills the panel
    const [turn, setTurn] = useState(0);  // goes up to load the page again
    const [room, setRoom] = useState({ width: 0, height: 0 });
    const [sides, setSides] = useState({ width: '', height: '' });  // the two sides as they are being typed
    const space = useRef<HTMLDivElement>(null);
    const [answer, setAnswer] = useState<AddressAnswer | null | undefined>(null);  // undefined while it is being asked, null when it cannot be known and the page is simply shown
    const first = addresses[0]?.address ?? '';

    // The first server to come up is shown without being asked for, when nothing is being shown yet
    useEffect(() => {
        if (first && !shown) {
            setTyped(first);
            setShown(first);
        }
    }, [first]);

    useEffect(() => {
        if (!space.current) return;

        const watch = new ResizeObserver(([entry]) => setRoom({ width: entry.contentRect.width, height: entry.contentRect.height }));

        watch.observe(space.current);
        return () => watch.disconnect();
    }, []);

    // Before a page is drawn its address is asked how it answers. A browser shows the same sad page for a server that is
    // not up, one that has stopped and one that will not be shown inside another page, and here each is told apart.
    // An address that does not answer is asked again until it does, so a server that is starting shows by itself
    useEffect(() => {
        if (!shown || !ask) {
            setAnswer(null);
            return;
        }

        let wanted = true;
        let again: ReturnType<typeof setTimeout> | undefined;

        function look() {
            ask!(shown)
                .then(found => {
                    if (!wanted) return;

                    setAnswer(found);
                    if (!found.answers) again = setTimeout(look, WAIT_MS);
                })
                .catch(() => { if (wanted) setAnswer(null); });  // not an address of this computer, so nothing is known about it
        }

        setAnswer(undefined);
        look();

        return () => {
            wanted = false;
            clearTimeout(again);
        };
    }, [shown, turn]);

    function go() {
        setTyped(whole(typed));
        setShown(whole(typed));
        setTurn(now => now + 1);
    }

    // A side being typed is taken as soon as it is a size a screen can be, and left alone until then
    function resize(side: 'width' | 'height', text: string) {
        const next = { ...now, [side]: Number(text) };

        setSides({ ...sides, [side]: text });
        if (text.trim() && Number.isInteger(next[side]) && next[side] >= LEAST && next[side] <= MOST) setSize(next);
    }

    const now = size ?? { width: Math.round(room.width), height: Math.round(room.height) };

    useEffect(() => { setSides({ width: String(now.width), height: String(now.height) }); }, [now.width, now.height]);

    const scale = size && room.width > 0 ? Math.min(1, room.width / size.width, room.height / size.height) : 1;
    const picked = size ? SCREENS.findIndex(screen => (screen.width === size.width && screen.height === size.height) || (screen.width === size.height && screen.height === size.width)) : -2;

    return (
        <div className="liveView">
            <div className="liveBar">
                <button type="button" className="treeButton" aria-label="Load the page again" title="Load the page again" disabled={!shown} onClick={() => setTurn(now => now + 1)}><RotateCw size={14} /></button>
                <input className="liveAddress" aria-label="Address" list="liveAddresses" value={typed} placeholder="Start a server, or type an address" spellCheck={false} onChange={e => setTyped(e.target.value)} onKeyDown={e => e.key === 'Enter' && go()} />
                <datalist id="liveAddresses">{addresses.map(found => <option key={found.address} value={found.address}>{found.name}</option>)}</datalist>
                <select
                    className="liveSize" aria-label="Screen" value={picked === -2 ? 'fit' : picked === -1 ? 'own' : picked}
                    onChange={e => setSize(e.target.value === 'fit' ? null : { width: SCREENS[Number(e.target.value)].width, height: SCREENS[Number(e.target.value)].height })}
                >
                    <option value="fit">Fit the panel</option>
                    {SCREENS.map((screen, index) => <option key={screen.name} value={index}>{screen.name} · {screen.width} × {screen.height}</option>)}
                    {picked === -1 && <option value="own">Your own size</option>}
                </select>
                <input className="liveSide" type="number" aria-label="Width in pixels" min={LEAST} max={MOST} value={sides.width} onChange={e => resize('width', e.target.value)} />
                <span className="liveBy">×</span>
                <input className="liveSide" type="number" aria-label="Height in pixels" min={LEAST} max={MOST} value={sides.height} onChange={e => resize('height', e.target.value)} />
                <button type="button" className="treeButton" aria-label="Turn the screen on its side" title="Turn the screen on its side" disabled={!size} onClick={() => size && setSize({ width: size.height, height: size.width })}><Smartphone size={14} /></button>
                <span className="liveScale" title="How big it is drawn. Below 100% the screen is bigger than the panel and is drawn smaller to fit">{Math.round(scale * 100)}%</span>
                <button type="button" className="treeButton" aria-label="Open in the browser" title="Open in the browser" disabled={!shown} onClick={() => window.open(shown, '_blank', 'noopener')}><ExternalLink size={14} /></button>
            </div>

            {shown && answer?.answers && answer.shows_inside && (answer.status ?? 200) >= 400 && (
                <div className="liveNote" role="status">The server answered {answer.status} here, so there may be no page at this address. Try another path in the address above.</div>
            )}
            <div className={`liveSpace ${size ? 'sized' : ''}`} ref={space}>
                {shown && answer === undefined ? (
                    <div className="editEmpty">Looking at {shown}…</div>
                ) : shown && answer && !answer.answers ? (
                    <div className="editEmpty liveWhy" role="status">
                        <strong>Nothing is answering at {shown} yet.</strong>
                        <span>If its server is still starting, the page shows here by itself. If the server has stopped, its terminal says why.</span>
                    </div>
                ) : shown && answer && !answer.shows_inside ? (
                    <div className="editEmpty liveWhy" role="status">
                        <strong>This page does not let itself be shown inside another page.</strong>
                        <span>The server is running and answering. It can only be opened in a window of its own.</span>
                        <button type="button" className="secondaryButton" onClick={() => window.open(shown, '_blank', 'noopener')}>Open it in the browser</button>
                    </div>
                ) : shown ? (
                    <div className="liveScreen" style={size ? { width: size.width * scale, height: size.height * scale } : undefined}>
                        <iframe
                            key={`${shown} ${turn}`} title="Live view" src={shown}
                            style={size ? { width: size.width, height: size.height, transform: `scale(${scale})` } : undefined}
                        />
                    </div>
                ) : (
                    <div className="editEmpty">Start a server and its page shows here, or type an address above.</div>
                )}
            </div>
        </div>
    );
}
