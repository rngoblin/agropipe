"""Local, pinned face/text localization; uncertain findings require review.

A clean qualified scan is detector evidence, never a universal proof of absence.
No image or recognized text leaves Server A. No confidence-only suppression of
findings: every returned face/text candidate blocks except an explicitly reviewed,
byte-identical non-personal-text reference. Metadata is checked independently.
"""
import hashlib
import io
import json
import os
from pathlib import Path
from PIL import Image, ImageOps
from .errors import PrivacyError
from state_atomicity import atomic_write_json, sha256_file

POLICY='agro.pixel-screen/v2'
FACE_THRESHOLD=0.5
TEXT_BINARY_THRESHOLD=0.2
TEXT_REGION_THRESHOLD=0.3
MODELS={
 'face_detection_yunet_2026may.onnx':'ebafce4e3c118d6554634be5c27ab333b4c047a9a8c3faf1d7cf93101c22f0f0',
 'text_detection_DB_TD500_resnet18_2021sep.onnx':'ad4952eaa2e383dfc448858ed492d51ed159ac83daeff160fee94d3d9e3f2d7d',
}
# Exact previously cleared outbound bytes, visually re-inspected in the authorized
# privacy investigation. The ruler/brand label is non-personal; no faces, names,
# documents or personal identifiers were visible. This is not a crop/user bypass.
# Any pixel/re-encoding change loses the exception. Face/metadata checks still run.
REVIEWED_NONPERSONAL_TEXT={
 '31d6098db1d681c7fe832b6bd6cbefc212a3d4630baabce1c7273da35393d5e5':
 'wheat-ruler-label-visual-review-20261118',
 '73221dbcb5e8e0bd663b87dc88c18d81ae683a61c7774036db5cd7025bd34226':
 'wheat-ruler-label-working-image-visual-review-20261118',
}

# Visually checked field texture; OpenCV finds a quadrilateral but cannot decode
# any code. Only these exact working-image bytes may suppress that geometry hit.
REVIEWED_NONCODE_GEOMETRY={
 '942cf2cc25dd22a28fe2456d427861a85018ca1285e4a009607eefbe37289837':
 'wheat-field-texture-visual-review-20261118',
}


def engine():
    try:
        import cv2
        import numpy as np
        root=Path(os.environ.get('AGROPIPE_PIXEL_MODELS',Path(__file__).resolve().parents[1]/'privacy_models'))
        if not root.is_absolute() or root.is_symlink():raise ValueError()
        for name,digest in MODELS.items():
            path=root/name
            if path.is_symlink() or sha256_file(path)!=digest:raise ValueError()
        face=cv2.FaceDetectorYN.create(str(root/'face_detection_yunet_2026may.onnx'),'',(320,320),FACE_THRESHOLD,0.3,5000)
        text=cv2.dnn_TextDetectionModel_DB(cv2.dnn.readNet(str(root/'text_detection_DB_TD500_resnet18_2021sep.onnx')))
        text.setBinaryThreshold(TEXT_BINARY_THRESHOLD)
        text.setPolygonThreshold(TEXT_REGION_THRESHOLD)
        text.setUnclipRatio(2.0);text.setMaxCandidates(1000)
        text.setInputParams(1.0/255.0,(736,736),(122.67891434,116.66876762,104.00698793))
        proof={'policy':POLICY,'opencv':cv2.__version__,'models':MODELS,
            'face_threshold':FACE_THRESHOLD,'text_binary_threshold':TEXT_BINARY_THRESHOLD,
            'text_region_threshold':TEXT_REGION_THRESHOLD,'reviewed_text':REVIEWED_NONPERSONAL_TEXT,'reviewed_noncode':REVIEWED_NONCODE_GEOMETRY}
        return cv2,np,face,text,hashlib.sha256(json.dumps(proof,sort_keys=True).encode()).hexdigest()
    except Exception:
        raise PrivacyError('pixel privacy detector unavailable or integrity failed') from None


def scan(content, runtime=None):
    cv2,np,face,text,fingerprint=runtime or engine()
    try:
        reasons=set();findings=[];face_count=text_count=0
        with Image.open(io.BytesIO(content)) as source:
            if source.width*source.height>16_000_000:raise ValueError()
            if getattr(source,'n_frames',1)!=1:reasons.add('animated_or_multipage_media')
            if source.getexif() or any(source.info.get(k) for k in ('exif','xmp','icc_profile','comment','photoshop')):
                reasons.add('private_metadata_present')
            image=ImageOps.exif_transpose(source).convert('RGB')
        if max(image.size)>2400 or min(image.size)<128:
            reasons.add('pixel_resolution_outside_qualified_range')
            return {'status':'REVIEW','reasons':sorted(reasons),'engine':fingerprint}
        review=REVIEWED_NONPERSONAL_TEXT.get(hashlib.sha256(content).hexdigest())
        qr=cv2.QRCodeDetector()
        qr_review=REVIEWED_NONCODE_GEOMETRY.get(hashlib.sha256(content).hexdigest())
        for angle in (0,90,180,270):
            rotated=cv2.cvtColor(np.array(image.rotate(angle,expand=True)),cv2.COLOR_RGB2BGR)
            decoded,points,_=qr.detectAndDecode(rotated)
            if decoded or (points is not None and not qr_review):reasons.add('visible_machine_readable_code')
            face.setInputSize((rotated.shape[1],rotated.shape[0]))
            _,faces=face.detect(rotated)
            if faces is not None:
                values=np.asarray(faces)
                if values.ndim!=2 or values.shape[1]!=15 or not np.isfinite(values).all():raise ValueError()
                for row in values:
                    face_count+=1;reasons.add('visible_face')
                    findings.append({'detector':'yunet','angle':angle,'score':float(row[-1]),
                        'threshold':FACE_THRESHOLD,'box':[float(v) for v in row[:4]],'space':'rotated_original'})
            polygons,scores=text.detect(cv2.resize(rotated,(736,736)))
            if len(polygons)!=len(scores):raise ValueError()
            if len(polygons)>=1000:reasons.add('text_candidate_limit')
            for polygon,score in zip(polygons,scores):
                polygon=np.asarray(polygon)
                if polygon.shape!=(4,2) or not np.isfinite(polygon).all() or not np.isfinite(score):raise ValueError()
                text_count+=1
                if not review:reasons.add('visible_text_or_identifier')
                findings.append({'detector':'dbnet','angle':angle,'score':float(score),
                    'threshold':TEXT_REGION_THRESHOLD,'polygon':polygon.tolist(),'space':'rotated_736_square',
                    'review_reference':review})
        return {'status':'REVIEW' if reasons else 'PASS','reasons':sorted(reasons),'engine':fingerprint,
            'face_candidates':face_count,'text_candidates':text_count,'findings':findings[:32],
            'findings_truncated':len(findings)>32,'review_reference':review,'geometry_review_reference':qr_review}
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


def pdf_image_bytes(item):
    """Inspect stored JPEG bytes, not pypdf's lossy convenience re-encoding.

    Decode transforms/masks or other encodings keep the reconstructed-image path;
    an exact-byte text review is never propagated to an altered visual image.
    """
    reference=getattr(item,'indirect_reference',None)
    if reference is not None:
        obj=reference.get_object()
        if (obj.get('/Filter')=='/DCTDecode' and obj.get('/ColorSpace') in ('/DeviceRGB','/DeviceGray')
            and not any(obj.get(k) for k in ('/Decode','/SMask','/Mask'))):
            raw=obj.get_data()
            with Image.open(io.BytesIO(raw)) as image:
                if image.size!=(obj['/Width'],obj['/Height']):raise PrivacyError('PDF image size mismatch')
            return raw
    return item.data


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
                content=pdf_image_bytes(item)
                with Image.open(io.BytesIO(content)) as photo:
                    if photo.getexif():raise ValueError()
                if scan(content)['status']!='PASS':raise ValueError()
        if any(k in (pdf.metadata or {}) for k in ('/Author','/Subject','/Keywords')):raise ValueError()
    except Exception:
        raise PrivacyError('PDF privacy requires owner review') from None
