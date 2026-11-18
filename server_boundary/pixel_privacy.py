"""Local, conservative pixel screening. No image or OCR text leaves Server A.

PASS means no finding by the pinned detectors, not proof that pixels contain no
personal information. Missing/broken detectors close the automatic path.
"""
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
from PIL import Image, ImageOps
from .errors import PrivacyError
from state_atomicity import atomic_write_json, sha256_file

POLICY='agro.pixel-screen/v1'


def engine():
    try:
        import cv2
        import numpy as np
        binary=os.environ.get('AGROPIPE_PIXEL_TESSERACT','tesseract')
        data=Path(os.environ.get('AGROPIPE_PIXEL_TESSDATA','/usr/share/tesseract-ocr/5/tessdata'))
        version=subprocess.run([binary,'--version'],capture_output=True,check=True,timeout=5).stdout.splitlines()[0].decode()
        models={name:sha256_file(data/(name+'.traineddata')) for name in ('eng','rus')}
        cascades=[Path(cv2.data.haarcascades)/name for name in ('haarcascade_frontalface_default.xml','haarcascade_profileface.xml')]
        detectors=[cv2.CascadeClassifier(str(p)) for p in cascades]
        if any(d.empty() for d in detectors):raise ValueError()
        proof={'policy':POLICY,'opencv':cv2.__version__,'tesseract':version,'languages':models,'faces':[sha256_file(p) for p in cascades]}
        return cv2,np,binary,data,detectors,hashlib.sha256(json.dumps(proof,sort_keys=True).encode()).hexdigest()
    except Exception:
        raise PrivacyError('pixel privacy detector unavailable') from None


def scan(content, runtime=None):
    cv2,np,binary,data,detectors,fingerprint=runtime or engine()
    try:
        with Image.open(io.BytesIO(content)) as source:
            if source.width*source.height>16_000_000:raise ValueError()
            image=ImageOps.exif_transpose(source).convert('RGB')
        if max(image.size)>2400 or min(image.size)<128:
            return {'status':'REVIEW','reasons':['pixel_resolution_outside_qualified_range'],'engine':fingerprint}
        reasons=set()
        for angle in (0,90,180,270):
            rotated=image.rotate(angle,expand=True)
            gray=cv2.cvtColor(np.array(rotated),cv2.COLOR_RGB2GRAY)
            for detector in detectors:
                if len(detector.detectMultiScale(gray,scaleFactor=1.1,minNeighbors=5,minSize=(20,20))) or len(detector.detectMultiScale(cv2.flip(gray,1),scaleFactor=1.1,minNeighbors=5,minSize=(20,20))):
                    reasons.add('visible_face')
            buf=io.BytesIO();rotated.save(buf,format='PNG')
            result=subprocess.run([binary,'stdin','stdout','--tessdata-dir',str(data),'-l','eng+rus','--psm','11','-c','tessedit_create_tsv=1'],
                input=buf.getvalue(),capture_output=True,check=True,timeout=20)
            reader=csv.DictReader(io.StringIO(result.stdout.decode('utf-8')),delimiter='\t')
            if not reader.fieldnames or not {'text','conf','level'}.issubset(reader.fieldnames):raise ValueError()
            for row in reader:
                text=row.get('text','').strip()
                if len(''.join(c for c in text if c.isalnum()))>=2 and float(row.get('conf','-1'))>=20:
                    reasons.add('visible_text_or_identifier')
        return {'status':'REVIEW' if reasons else 'PASS','reasons':sorted(reasons),'engine':fingerprint}
    except Exception:
        raise PrivacyError('pixel privacy inspection incomplete') from None


def require_bundle(case,bundle):
    from .privacy import decode_content
    runtime=engine();case=Path(case)
    hashes=[m.sha256 for m in bundle.ordered_media]
    path=case/'pixel_privacy.json'
    previous=json.loads(path.read_bytes()) if path.is_file() and not path.is_symlink() else None
    if previous and previous.get('media_hashes')==hashes and previous.get('engine')==runtime[-1] and previous.get('policy')==POLICY:
        report=previous
    else:
        rows=[scan(decode_content(m.content_base64),runtime) for m in bundle.ordered_media]
        if not rows:raise PrivacyError('pixel privacy requires photographs')
        report={'policy':POLICY,'engine':runtime[-1],'media_hashes':hashes,'findings':rows,
                'status':'PASS' if all(r['status']=='PASS' for r in rows) else 'REVIEW'}
        atomic_write_json(path,report)
    if (not hashes or report.get('status')!='PASS' or len(report.get('findings',[]))!=len(hashes)
            or any(r.get('status')!='PASS' or r.get('reasons') or r.get('engine')!=runtime[-1] for r in report.get('findings',[]))):
        raise PrivacyError('pixel privacy requires owner review')
    return report


def require_delivery(case, bundle, pdf_path):
    """Rebind scanned outbound bytes and ensure PDF contains no EXIF/private text."""
    require_bundle(case,bundle)
    from pypdf import PdfReader
    from .privacy import _assert_no_direct_private_text
    try:
        pdf=PdfReader(pdf_path)
        for page in pdf.pages:
            _assert_no_direct_private_text(page.extract_text() or '')
            for item in page.images:
                with Image.open(io.BytesIO(item.data)) as photo:
                    if photo.getexif():raise ValueError()
                if scan(item.data)['status']!='PASS':raise ValueError()
        if any(k in (pdf.metadata or {}) for k in ('/Author','/Subject','/Keywords')):raise ValueError()
    except Exception:
        raise PrivacyError('PDF privacy requires owner review') from None
