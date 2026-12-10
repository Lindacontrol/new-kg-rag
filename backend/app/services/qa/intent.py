from __future__ import annotations
INTENTS = ['knowledge','summary','comparison','timeline','image']
def classify_intent(query, has_images=False):
    q=query.lower()
    if has_images: return 'image'
    if any(w in q for w in ['compare','对比','比较']): return 'comparison'
    if any(w in q for w in ['timeline','时间线','历史']): return 'timeline'
    if any(w in q for w in ['summary','总结','概括']): return 'summary'
    return 'knowledge'
