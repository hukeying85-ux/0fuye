"""Publish a URL-free diagnostic, never media or private CDN tokens."""
import hashlib
import json
from pathlib import Path
from PIL import Image

root = Path('results/krea-references')
out = Path('reports/krea-reference-diagnostics.json')
out.parent.mkdir(parents=True, exist_ok=True)
result = {}
for name in ('video', 'images'):
    directory = root / name
    entry = {'exit_code': (directory / 'exit-code.txt').read_text().strip(), 'files': []}
    if name == 'images':
        manifest = directory / 'manifest.json'
        if manifest.exists():
            data = json.loads(manifest.read_text(encoding='utf8'))
            entry.update({key: data.get(key) for key in ('aweme_id', 'method', 'image_count')})
            entry['fallback_used'] = any('~tplv' in str(item.get('used_url', '')) for item in data.get('images', []))
    for path in directory.iterdir():
        if path.suffix.lower() not in ('.jpg', '.jpeg', '.png', '.webp', '.mp4', '.mkv', '.webm'):
            continue
        item = {'name': path.name, 'bytes': path.stat().st_size, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
        try:
            with Image.open(path) as im:
                item['dimensions'] = list(im.size)
        except (OSError, ValueError):
            pass
        entry['files'].append(item)
    if name == 'video':
        log = (directory / 'yt-dlp.log').read_text(errors='replace')
        entry['error_lines'] = [line.split('ERROR:', 1)[1].strip().split('https://')[0] for line in log.splitlines() if 'ERROR:' in line][-3:]
    result[name] = entry
out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf8')
