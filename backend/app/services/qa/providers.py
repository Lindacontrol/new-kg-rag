from __future__ import annotations
import base64, json, httpx
from typing import Any
from app.core.config import get_settings

class OpenAIClient:
    def __init__(self, base_url, api_key, model, timeout=30.0, transport=None):
        self.base_url=base_url.rstrip('/'); self.api_key=api_key; self.model=model; self.timeout=timeout; self._transport=transport
    def _client(self):
        return httpx.Client(base_url=self.base_url, timeout=self.timeout, transport=self._transport)

class TextProvider:
    def __init__(self, client=None, settings=None):
        s=settings or get_settings()
        self.client=client or OpenAIClient(s.llm_base_url, s.llm_api_key.get_secret_value(), s.llm_model, s.llm_timeout_seconds)
    def generate(self, messages):
        with self.client._client() as c:
            r=c.post('/chat/completions', headers={'Authorization':f'Bearer {self.client.api_key}'}, json={'model':self.client.model,'messages':messages})
            r.raise_for_status()
            d=r.json()
            return {'content': d['choices'][0]['message']['content'], 'raw': d}

class EmbeddingProvider:
    def __init__(self, client=None, settings=None):
        s=settings or get_settings()
        self.client=client or OpenAIClient(s.embedding_base_url, s.embedding_api_key.get_secret_value(), s.embedding_model, s.embedding_timeout_seconds)
    def embed(self, texts):
        with self.client._client() as c:
            r=c.post('/embeddings', headers={'Authorization':f'Bearer {self.client.api_key}'}, json={'model':self.client.model,'input':texts})
            r.raise_for_status()
            d=r.json()
            return [x['embedding'] for x in sorted(d['data'], key=lambda x:x['index'])]

class VisionProvider:
    def __init__(self, client=None, settings=None):
        s=settings or get_settings()
        self.client=client or OpenAIClient(s.vision_base_url, s.vision_api_key.get_secret_value(), s.vision_model, s.vision_timeout_seconds)
    def analyze(self, images, prompt=''):
        msgs=[{'role':'user','content':[{'type':'text','text':prompt}]+[{'type':'image_url','image_url':{'url':f'data:image/png;base64,{base64.b64encode(im).decode()}'}} for im in images]}]
        return self._text(msgs)
    def _text(self, messages):
        tp=TextProvider(OpenAIClient(self.client.base_url,self.client.api_key,self.client.model,self.client.timeout,self.client._transport))
        generated = tp.generate(messages)
        # 与文本通道同样的回答契约：JSON 对象 + answer/citations。
        content = generated.get('content') if isinstance(generated, dict) else generated
        try:
            parsed = json.loads(content) if isinstance(content, str) else content
        except Exception:
            parsed = None
        if not isinstance(parsed, dict):
            # 视觉模型常直接回纯文本：包成同一契约，引用为空（不伪造引用）。
            parsed = {'answer': str(content or '').strip(), 'citations': []}
        # 调用方按 TextProvider 的形状读取，这里统一成 {'content': JSON}。
        return {'content': json.dumps(parsed, ensure_ascii=False), 'raw': generated}
