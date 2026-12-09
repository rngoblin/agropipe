from evals.preparation_losses import trace

def test_trace_reproduces_loss_and_preservation():
    t=trace();assert len(t['rows'])==11
    for row in t['rows']:
        if row['id'].endswith('_contradictory'):
            assert not row['actual']['publication']['automatic_allowed']
        if row['id'].endswith('_healthy'):
            assert any(c['condition']=='FAVORABLE' for c in row['actual']['chains'])
