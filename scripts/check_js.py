from html.parser import HTMLParser
from pathlib import Path
import subprocess, tempfile
class Scripts(HTMLParser):
    def __init__(self): super().__init__(); self.active=False; self.parts=[]
    def handle_starttag(self, tag, attrs):
        if tag=='script' and not dict(attrs).get('src'): self.active=True; self.parts.append('')
    def handle_endtag(self, tag):
        if tag=='script': self.active=False
    def handle_data(self, data):
        if self.active: self.parts[-1]+=data
for page in sorted(Path('static').glob('*.html')):
    parser=Scripts(); parser.feed(page.read_text())
    for script in parser.parts:
        with tempfile.NamedTemporaryFile(suffix='.js', mode='w') as f:
            f.write(script); f.flush(); subprocess.run(['node','--check',f.name],check=True)
    print(page, 'OK')
