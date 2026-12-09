"""Lossless decision trace from validated assessment; adds no agronomic facts."""
from agronomy.standard import validate

def project(assessment, extraction, reasoning):
    validate(assessment,extraction,reasoning,case_id=assessment['case_id'],automatic=False)
    observations={o['id']:o for o in assessment['observations']}
    return {'schema':'agro.v63-decision-trace/v1','case_id':assessment['case_id'],
            'crop':assessment['crop'],'publication_blockers':assessment['publication']['blockers'],
            'conclusions':[{'id':c['id'],'observations':[observations[o] for o in c['observation_ids']],
                'interpretation':c['interpretation'],'uncertainty':c['limitations'],
                'alternatives':c['alternatives'],'source_reference':c['reference'],
                'field_checks':[d['field_check'] for d in assessment['diagnostics'] if d['concern_id']==c['id']],
                'justified_action':c['action'],
                'decision_change_conditions':[a['decision_change'] for a in assessment['actions']]}
                for c in assessment['chains']]}
