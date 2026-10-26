"""Render accepted artifacts to a separate output directory; never republish a case."""
import argparse,json,hashlib
from pathlib import Path
from .standard import assess,AssessmentStop
from .render import render_assessment

def preview(source,out,case_id):
 source=Path(source).resolve();out=Path(out).resolve()
 if out==source or out.is_relative_to(source):raise AssessmentStop('preview output must be outside source case')
 files=[p for p in source.rglob('*') if p.is_file()]
 sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
 before={str(p.relative_to(source)):sha(p) for p in files}
 e=json.loads((source/'extraction.json').read_text());r=json.loads((source/'reasoning.json').read_text());a=assess(e,r,case_id=case_id)
 provenance=json.loads((source/'media_provenance.json').read_text())
 hashes={Path(x['working_path']).name:x['working_sha256'].removeprefix('sha256:') for x in provenance['items'] if x['kind']=='photo'}
 photos={f['file']:source/'photos'/f['file'] for f in e['frames'] if f['usable']}
 if any(sha(path)!=hashes.get(name) for name,path in photos.items()):raise AssessmentStop('preview photos differ from accepted provenance')
 html,doc=render_assessment(a,e,r,photos=photos,automatic=False)
 out.mkdir(parents=True,exist_ok=True)
 (out/'assessment.json').write_text(json.dumps(a,ensure_ascii=False,indent=2));(out/'report.html').write_text(html)
 doc.write_pdf(out/'report.pdf')
 after={str(p.relative_to(source)):sha(p) for p in source.rglob('*') if p.is_file()}
 if before!=after:raise AssessmentStop('source drift during preview')
 (out/'source-sha256.json').write_text(json.dumps(before,indent=2))
 return a
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('source');p.add_argument('output');p.add_argument('--case-id',required=True);args=p.parse_args()
 a=preview(args.source,args.output,args.case_id);print(json.dumps({'schema':a['schema'],'condition':a['condition']['overall'],'pages':1,'source_unchanged':True}))
