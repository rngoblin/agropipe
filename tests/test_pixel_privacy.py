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
    monkeypatch.setenv('AGROPIPE_PIXEL_TESSERACT','/missing/tesseract')
    with pytest.raises(PrivacyError):privacy.scan(b'invalid')
    monkeypatch.delenv('AGROPIPE_PIXEL_TESSERACT')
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


def test_malformed_successful_ocr_output_is_not_clearance(monkeypatch):
    runtime=privacy.engine()
    monkeypatch.setattr(privacy.subprocess,'run',lambda *a,**k:SimpleNamespace(stdout=b'PHONE +7 999 123 45 67\n'))
    with pytest.raises(PrivacyError):privacy.scan(encoded(Image.new('RGB',(400,300),'green')),runtime)
