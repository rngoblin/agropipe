"""One document per native process: no Pango/HarfBuzz teardown in the caller.

The worker keeps native font owners alive until OS process reclamation. A crash,
invalid PDF or timeout never publishes a partial artifact. No retries here.
"""
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace


class NativeRenderError(RuntimeError):
    pass


class RenderedPDF:
    def __init__(self, payload):
        from pypdf import PdfReader
        reader = PdfReader(BytesIO(payload), strict=True)
        if not payload.startswith(b'%PDF-') or not reader.pages:
            raise NativeRenderError('native renderer returned invalid PDF')
        self.payload = payload
        self.pages = tuple(SimpleNamespace(width=float(p.mediabox.width)*4/3,
                                          height=float(p.mediabox.height)*4/3) for p in reader.pages)

    def write_pdf(self, target=None):
        if target is None: return self.payload
        if hasattr(target,'write'): target.write(self.payload)
        else: Path(target).write_bytes(self.payload)


def render_html(html, base_url):
    try:
        result = subprocess.run([sys.executable, str(Path(__file__).resolve()), '--worker'],
            input=json.dumps({'html':html,'base_url':str(base_url)}).encode(),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120, check=False)
    except subprocess.TimeoutExpired:
        raise NativeRenderError('native renderer timed out; no artifact published') from None
    if result.returncode:
        raise NativeRenderError(f'native renderer failed ({result.returncode}); no artifact published')
    try: return RenderedPDF(result.stdout)
    except Exception:
        raise NativeRenderError('native renderer returned invalid PDF; no artifact published') from None


def main():
    import gc
    import os
    import tempfile
    # Isolate WeasyPrint temporary font files too; parent-created process state is
    # never changed. Avoid cyclic finalizers of native font maps on this runtime.
    gc.disable()
    with tempfile.TemporaryDirectory(prefix='agro-pdf-fonts-') as temp:
        tempfile.tempdir = temp
        from weasyprint import HTML
        request = json.loads(sys.stdin.buffer.read())
        document = HTML(string=request['html'],base_url=request['base_url']).render()
        payload = document.write_pdf()
        sys.stdout.buffer.write(payload)
        sys.stdout.buffer.flush()
    # All output is complete; kernel reclaims native owners as a single unit.
    os._exit(0)


if __name__ == '__main__':
    main()
