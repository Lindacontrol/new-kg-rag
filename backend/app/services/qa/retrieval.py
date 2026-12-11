from __future__ import annotations
import math, re
from collections import Counter, defaultdict
from typing import Any

def _tokenize(text: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]", text.lower())

def bm25_scores(query: str, chunks: list[dict]) -> list[float]:
    docs = [_tokenize(str(c.get("text",""))) for c in chunks]
    q = _tokenize(query)
    N = len(docs)
    if N == 0: return []
    avgdl = sum(len(d) for d in docs)/N
    df = Counter()
    for d in docs:
        for t in set(d): df[t]+=1
    scores=[0.0]*N
    k1,b=1.5,0.5
    for i,d in enumerate(docs):
        dl=len(d); tf=Counter(d)
        for t in q:
            if t not in tf: continue
            idf=math.log((N-df.get(t,0)+0.5)/(df.get(t,0)+0.5)+1)
            scores[i]+=idf*(tf[t]*(k1+1))/(tf[t]+k1*(1-b+b*dl/(avgdl or 1)))
    return scores

def _cos(a,b):
    if not a or not b: return 0.0
    dot=sum(x*y for x,y in zip(a,b))
    na=math.sqrt(sum(x*x for x in a)); nb=math.sqrt(sum(y*y for y in b))
    return dot/(na*nb) if na and nb else 0.0

def multimodal_scores(image_vectors, text_vectors):
    """图片向量对每个文本片段的最大余弦（多图取 max）。维度不一致视为 0。"""
    out = []
    for tv in text_vectors or []:
        best = 0.0
        for iv in image_vectors or []:
            if iv and tv and len(iv) == len(tv):
                best = max(best, _cos(iv, tv))
        out.append(best)
    return out


def retrieve(query, chunks, nodes=(), relations=(), intent='knowledge', embedder=None, text_provider=None, multimodal=None, images=None):
    scores=bm25_scores(query, list(chunks))
    # embedding
    emb_scores=[0.0]*len(chunks)
    if embedder is not None and chunks:
        try:
            qv=embedder.embed([query])[0]
            cvs=embedder.embed([str(c.get('text','')) for c in chunks])
            for i,cv in enumerate(cvs): emb_scores[i]=_cos(qv,cv)
        except Exception:
            pass
    # 多模态：图片与片段同空间余弦（未配置/失败时为空，不伪造）
    mm_scores=[0.0]*len(chunks)
    if multimodal is not None and images and chunks:
        try:
            ivs=multimodal.embed_images(list(images))
            tvs=multimodal.embed_texts([str(c.get('text','')) for c in chunks])
            mm_scores=multimodal_scores(ivs, tvs)
        except Exception:
            mm_scores=[0.0]*len(chunks)
    # RRF fusion
    order_bm=sorted(range(len(chunks)), key=lambda i:-scores[i])
    order_emb=sorted(range(len(chunks)), key=lambda i:-emb_scores[i])
    order_mm=sorted(range(len(chunks)), key=lambda i:-mm_scores[i])
    rrf=defaultdict(float)
    for rank,i in enumerate(order_bm): rrf[i]+=1.0/(60+rank+1)
    for rank,i in enumerate(order_emb): rrf[i]+=1.0/(60+rank+1)
    if any(v>0 for v in mm_scores):
        for rank,i in enumerate(order_mm): rrf[i]+=2.0/(60+rank+1)  # 图文同空间权重更高
    # graph nodes boost
    node_ids={n.get('id') for n in nodes if isinstance(n,dict)}
    # relations
    # final
    out=[]
    for i,c in enumerate(chunks):
        item=dict(c)
        item['score']=rrf.get(i,0.0)
        item['bm25']=scores[i] if i < len(scores) else 0.0
        item['embedding']=emb_scores[i] if i < len(emb_scores) else 0.0
        item['multimodal']=mm_scores[i] if i < len(mm_scores) else 0.0
        out.append(item)
    out.sort(key=lambda x:(-x['score'], -float(x.get('multimodal') or 0), -float(x.get('embedding') or 0), -float(x.get('bm25') or 0)))
    return out
