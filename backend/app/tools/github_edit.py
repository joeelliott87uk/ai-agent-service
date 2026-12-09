MAX_EDITS = 50
MAX_EDITED_FILE_CHARS = 1_000_000


def file_text(text, start_line, end_line, limit):
    """A file, or the part of it asked for. A long file comes back in whole lines, with a note on how to read on."""
    start = int(start_line or 0)
    end = int(end_line or 0)

    if start <= 0 and end <= 0 and len(text) <= limit:
        return text

    lines = text.splitlines(keepends=True)
    total = len(lines)
    first = max(start, 1)
    last = min(end, total) if end > 0 else total

    if first > total:
        return f"[The file has only {total} lines.]"

    chosen = []
    size = 0

    for line in lines[first - 1:last]:
        if chosen and size + len(line) > limit:
            break

        chosen.append(line)
        size += len(line)

    body = "".join(chosen)

    if len(body) > limit:
        return f"{body[:limit]}\n[Cut off: {len(body) - limit} more characters on this one line.]"

    shown = first - 1 + len(chosen)
    notes = []

    if first > 1 or shown < total:
        notes.append(f"[Lines {first}-{shown} of {total}.]")

    if shown < total:
        notes.append(f"[More follows: call again with start_line={shown + 1} to read on.]")

    return "\n".join([*notes[:1], body.rstrip("\n"), *notes[1:]])


def edit_list(path, edits):
    if not isinstance(edits, list) or len(edits) > MAX_EDITS:
        raise ValueError(f"{path}: give at most {MAX_EDITS} edits.")

    cleaned = []

    for edit in edits:
        find = edit.get("find") if isinstance(edit, dict) else None

        if not isinstance(find, str) or not find:
            raise ValueError(f"Every edit in {path} needs the exact text to find.")

        cleaned.append({"find": find, "replace": str(edit.get("replace") or "")})

    return cleaned


def apply_edits(path, text, edits):
    """Each find must match exactly one place, so an edit can never land somewhere unintended."""
    for number, edit in enumerate(edits, 1):
        count = text.count(edit["find"])

        if count == 0:
            raise ValueError(f"Edit {number} in {path}: the text to find was not found. Copy it exactly from the file.")

        if count > 1:
            raise ValueError(f"Edit {number} in {path}: the text to find appears {count} times. Include more surrounding lines so it matches once.")

        text = text.replace(edit["find"], edit["replace"], 1)

    if len(text) > MAX_EDITED_FILE_CHARS:
        raise ValueError(f"{path} would be too long: the limit is {MAX_EDITED_FILE_CHARS} characters.")

    return text