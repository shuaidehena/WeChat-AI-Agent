"""Syntax, relative-import/export and literal DOM-ID audit (Node + stdlib only)."""
import json
from pathlib import Path
import re
import shutil
import subprocess

WEB = Path(__file__).resolve().parents[1]
files = sorted(WEB.glob('*.js')) + sorted((WEB / 'views').glob('*.js'))
node = shutil.which('node')
assert node, 'node is required for the requested syntax checks'
sources = {p: p.read_text(encoding='utf-8') for p in files}
for path in files:
    result = subprocess.run([node, '--check', str(path)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    print(f'PASS node --check {path.relative_to(WEB)}')

imports = 0
for path, source in sources.items():
    for names, specifier in re.findall(r'import\s+([\s\S]*?)\s+from\s+[\'"]([^\'"]+)[\'"]', source):
        assert specifier.startswith('.'), f'Non-local import: {specifier}'
        target = (path.parent / specifier).resolve()
        assert target.is_file() and WEB in target.parents, f'Broken relative import: {specifier}'
        if names.strip().startswith('{'):
            exports = set(re.findall(r'export\s+(?:async\s+)?(?:function|const|let|class)\s+([$\w]+)', sources[target]))
            requested = {name.strip().split(' as ')[0] for name in names.strip()[1:-1].split(',') if name.strip()}
            assert requested <= exports, f'Missing exports in {target.name}: {requested - exports}'
        else:
            assert 'export default' in sources[target], f'Missing default export: {target.name}'
        imports += 1

all_text = '\n'.join(sources.values()) + (WEB / 'index.html').read_text(encoding='utf-8')
ids = set(re.findall(r'\bid=[\'"]([A-Za-z][\w-]*)[\'"]', all_text))
references = set(re.findall(r'\$\$?\([\'"]#([A-Za-z][\w-]*)(?=[\s.\[\'\"])', all_text))
assert references <= ids, f'Undefined literal DOM IDs: {references - ids}'
assert not re.search(r'<(?:script|link)[^>]+(?:src|href)=[\'"]https?://', (WEB / 'index.html').read_text(encoding='utf-8'))
report = dict(ok=True, javascript_files=len(files), relative_imports=imports,
              literal_dom_references=len(references), missing_ids=[], external_assets=0)
artifacts = WEB / 'tests' / 'artifacts'
artifacts.mkdir(exist_ok=True)
(artifacts / 'static-report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
print(json.dumps(report))
