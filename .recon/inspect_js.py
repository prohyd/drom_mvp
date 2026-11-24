from pathlib import Path
import re

text = '\n'.join(
    Path(name).read_text(encoding='utf-8')
    for name in ('.recon/fedresurs_main.js', '.recon/fedresurs_bankrupts_module.js')
)
patterns = [
    r'https?://[^"\'`\\ ]+',
    r'["\']([^"\']*(?:backend|bankrupts|searchString|captcha)[^"\']*)["\']',
]
seen = set()
for pattern in patterns:
    for match in re.finditer(pattern, text, re.IGNORECASE):
        value = match.group(1) if match.lastindex else match.group(0)
        if value not in seen:
            seen.add(value)
            print(value[:1000])
