import io,json
from pathlib import Path
from types import SimpleNamespace
import pytest
from PIL import Image, ImageDraw, ImageFont
from server_boundary import pixel_privacy as privacy
from server_boundary.errors import PrivacyError


def encoded(image):
    out=io.BytesIO();image.save(out,'PNG');return out.getvalue()

@pytest.mark.parametrize('text,angle',[('PHONE +7 999 123 45 67',0),('PASSPORT 1234567890',90),('ИВАН ИВАНОВ',180)])
def test_visible_identifiers_stop_automatic_path(text,angle):
    image=Image.new('RGB',(800,300),'white');draw=ImageDraw.Draw(image)
    fonts=[Path('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'),Path('/System/Library/Fonts/Supplemental/Arial.ttf')]
    font=ImageFont.truetype(str(next(p for p in fonts if p.exists())),38)
    draw.text((20,100),text,font=font,fill='black')
    result=privacy.scan(encoded(image.rotate(angle,expand=True)))
    assert result['status']=='REVIEW' and 'visible_text_or_identifier' in result['reasons']
    assert text not in json.dumps(result)


def test_real_face_and_blank_control():
    result=privacy.scan((Path(__file__).parent/'fixtures/pixel_privacy/astronaut.png').read_bytes())
    assert result['status']=='REVIEW' and 'visible_face' in result['reasons']
    assert privacy.scan(encoded(Image.new('RGB',(400,300),'green')))['status']=='PASS'


def test_missing_engine_and_unqualified_input_fail_closed(monkeypatch):
    monkeypatch.setenv('AGROPIPE_PIXEL_MODELS','/missing/models')
    with pytest.raises(PrivacyError):privacy.scan(b'invalid')
    monkeypatch.undo()
    with pytest.raises(PrivacyError):privacy.scan(b'invalid')
    assert privacy.scan(encoded(Image.new('RGB',(100,100),'green')))['status']=='REVIEW'


def test_bundle_hash_cache_and_tampering(tmp_path):
    import base64,hashlib
    content=encoded(Image.new('RGB',(400,300),'green'))
    media=SimpleNamespace(sha256='sha256:'+hashlib.sha256(content).hexdigest(),content_base64=base64.b64encode(content).decode())
    bundle=SimpleNamespace(ordered_media=[media])
    report=privacy.require_bundle(tmp_path,bundle)
    assert report['status']=='PASS'
    assert privacy.require_bundle(tmp_path,bundle)==report
    report['findings']=[];(tmp_path/'pixel_privacy.json').write_text(json.dumps(report))
    with pytest.raises(PrivacyError):privacy.require_bundle(tmp_path,bundle)


def test_malformed_detector_output_is_not_clearance():
    runtime=list(privacy.engine())
    class Broken:
        def detect(self,*a):return ([[]],[0.9])
    runtime[3]=Broken()
    with pytest.raises(PrivacyError):privacy.scan(encoded(Image.new('RGB',(400,300),'green')),runtime)


def test_private_metadata_never_passes():
    image=Image.new('RGB',(400,300),'green')
    exif=Image.Exif();exif[315]='SYNTHETIC PRIVATE OWNER';exif[34853]={1:'N',2:(55.0,0.0,0.0),3:'E',4:(37.0,0.0,0.0)}
    buf=io.BytesIO();image.save(buf,'JPEG',exif=exif)
    result=privacy.scan(buf.getvalue())
    assert result['status']=='REVIEW' and 'private_metadata_present' in result['reasons']
    assert 'SYNTHETIC PRIVATE OWNER' not in json.dumps(result)


def test_wire_reencoding_removes_private_metadata():
    from server_boundary.privacy import sanitize_image
    image=Image.new('RGB',(400,300),'green');exif=Image.Exif();exif[315]='SYNTHETIC PRIVATE OWNER'
    buf=io.BytesIO();image.save(buf,'JPEG',exif=exif)
    clean=sanitize_image(buf.getvalue())
    assert not Image.open(io.BytesIO(clean)).getexif()
    assert privacy.scan(clean)['status']=='PASS'


@pytest.mark.parametrize('angle,size',[(0,80),(45,80),(90,48),(180,80)])
def test_face_on_fieldlike_background_is_not_cleared(angle,size):
    source=Image.open(Path(__file__).parent/'fixtures/pixel_privacy/astronaut.png').convert('RGB')
    face=source.crop((170,55,280,170)).resize((size,size)).rotate(angle,expand=True)
    image=Image.new('RGB',(400,400),(30,110,40));image.paste(face,(130,120))
    assert 'visible_face' in privacy.scan(encoded(image))['reasons']


def test_model_integrity_failure_never_falls_back(tmp_path,monkeypatch):
    for name in privacy.MODELS:(tmp_path/name).write_bytes(b'corrupt')
    monkeypatch.setenv('AGROPIPE_PIXEL_MODELS',str(tmp_path))
    with pytest.raises(PrivacyError):privacy.scan(encoded(Image.new('RGB',(400,300),'green')))


def test_qualification_never_suppresses_face_or_metadata(monkeypatch):
    import hashlib
    raw=(Path(__file__).parent/'fixtures/pixel_privacy/astronaut.png').read_bytes()
    monkeypatch.setitem(privacy.REVIEWED_NONPERSONAL_TEXT,hashlib.sha256(raw).hexdigest(),'synthetic text-only review')
    assert 'visible_face' in privacy.scan(raw)['reasons']


def test_pdf_preserves_exact_jpeg_inspection(tmp_path):
    from weasyprint import HTML
    from pypdf import PdfReader
    image=Image.new('RGB',(400,300),'green');buf=io.BytesIO();image.save(buf,'JPEG')
    p=tmp_path/'image.jpg';p.write_bytes(buf.getvalue());pdf=tmp_path/'image.pdf'
    HTML(string='<img src="'+p.as_uri()+'">').write_pdf(pdf)
    item=list(PdfReader(pdf).pages[0].images)[0]
    assert privacy.pdf_image_bytes(item)==p.read_bytes()



def test_machine_readable_identifier_requires_review():
    cv,np,*_=privacy.engine()
    code=cv.QRCodeEncoder_create().encode('synthetic-private-identifier-123456')
    image=Image.fromarray(code).resize((300,300),Image.Resampling.NEAREST)
    result=privacy.scan(encoded(image))
    assert result['status']=='REVIEW' and 'visible_machine_readable_code' in result['reasons']
    assert 'synthetic-private-identifier' not in json.dumps(result)
