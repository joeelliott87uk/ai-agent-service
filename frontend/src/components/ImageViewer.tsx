import { useEffect } from 'react';
import { X } from 'lucide-react';

type ImageViewerProps = {
    src: string;
    onClose: () => void;
};

export default function ImageViewer({ src, onClose }: ImageViewerProps) {
    useEffect(() => {
        function handleKey(e: KeyboardEvent) {
            if (e.key === 'Escape') onClose();
        }
        window.addEventListener('keydown', handleKey);
        return () => window.removeEventListener('keydown', handleKey);
    }, [onClose]);

    return (
        <div className="modalOverlay viewer" onMouseDown={e => { if (e.target === e.currentTarget) onClose(); }}>
            <img className="viewerImage" src={src} alt="Full size" />
            <button type="button" className="viewerClose" aria-label="Close image" onClick={onClose}>
                <X size={20} />
            </button>
        </div>
    );
}