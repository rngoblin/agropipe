"""Bound PDF display only; never remove frames from extraction or assessment."""
def select_frames(extraction, limit=4):
    if type(limit) is not int or not 1 <= limit <= 4:
        raise ValueError('PDF photo limit must be 1..4')
    frames=[(i,f) for i,f in enumerate(extraction['frames'],1) if f['usable']]
    observations={o['id']:o for o in extraction['observations']}
    selected=[];covered=set();slots=set()
    while frames and len(selected)<limit:
        def score(item):
            i,f=item;new=set(f['contains'])-covered
            concerns=sum((observations.get(k,{}).get('polarity') or {}).get('value')=='отклонение' for k in new)
            return (concerns,len(new),f['slot'] not in slots,-i)
        chosen=max(frames,key=score);frames.remove(chosen);selected.append(chosen)
        covered.update(chosen[1]['contains']);slots.add(chosen[1]['slot'])
    return sorted(selected,key=lambda item:item[0])
