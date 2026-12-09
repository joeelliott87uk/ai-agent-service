import { mediaUrl } from '../api';

type AvatarProps = { name: string; headshot: string; size?: number };

function avatarStyle(name: string) {
    let hash = 0;
    for (let i = 0; i < name.length; i++) hash = (hash * 31 + name.charCodeAt(i)) % 360;
    return { background: `linear-gradient(135deg, hsl(${hash} 70% 75%), hsl(${(hash + 50) % 360} 65% 55%))` };
}

export default function Avatar({ name, headshot, size = 2.5 }: AvatarProps) {
    const box = { width: `${size}rem`, height: `${size}rem`, fontSize: `${size * 0.4}rem` };

    if (headshot) {
        return <img className="avatar" style={box} src={mediaUrl(headshot)} alt={name} />;
    }

    return (
        <div className="avatar" style={{ ...box, ...avatarStyle(name) }}>
            {name.charAt(0).toUpperCase()}
        </div>
    );
}