import { useEffect, useRef } from 'react';

export type MenuItem = { name: string; keys?: string; disabled?: boolean; run: () => void };

// A small menu at the place that was right-clicked. It closes on a choice, a click anywhere else or Escape
export default function ContextMenu({ at, items, onClose }: { at: { x: number; y: number }; items: MenuItem[]; onClose: () => void }) {
    const menu = useRef<HTMLDivElement>(null);

    useEffect(() => {
        const away = (event: Event) => { if (!menu.current?.contains(event.target as Node)) onClose(); };
        const key = (event: KeyboardEvent) => { if (event.key === 'Escape') onClose(); };

        window.addEventListener('mousedown', away, true);
        window.addEventListener('keydown', key, true);
        window.addEventListener('blur', onClose);

        return () => {
            window.removeEventListener('mousedown', away, true);
            window.removeEventListener('keydown', key, true);
            window.removeEventListener('blur', onClose);
        };
    }, [onClose]);

    // Kept on the screen when the click was near its edge
    const left = Math.max(4, Math.min(at.x, window.innerWidth - 220));
    const top = Math.max(4, Math.min(at.y, window.innerHeight - items.length * 32 - 16));

    return (
        <div ref={menu} className="contextMenu" role="menu" style={{ left, top }}>
            {items.map(item => (
                <button key={item.name} type="button" role="menuitem" disabled={item.disabled} onClick={() => { onClose(); item.run(); }}>
                    <span>{item.name}</span>
                    {item.keys && <kbd>{item.keys}</kbd>}
                </button>
            ))}
        </div>
    );
}
