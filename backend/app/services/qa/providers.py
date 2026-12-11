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
    def generate(self, messages, **options):
        payload={'model':self.client.model,'messages':messages}
        for k in ('temperature','max_tokens','response_format','stream','n'):
            if options.get(k) is not None:
                payload[k]=options[k]
        with self.client._client() as c:
            r=c.post('/chat/completions', headers={'Authorization':f'Bearer {self.client.api_key}'}, json=payload)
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

class MultimodalEmbeddingProvider:
    """图文同空间向量（OpenAI 兼容 /embeddings 多模态端点）。

    文本与图片走同一模型同一向量空间，才能直接比余弦。未配置时不构造，
    调用方回退到文本嵌入 + BM25 门控，绝不伪造向量。
    """

    def __init__(self, client=None, settings=None):
        s = settings or get_settings()
        self.client = client or OpenAIClient(
            s.multimodal_base_url, s.multimodal_api_key.get_secret_value(),
            s.multimodal_model, s.multimodal_timeout_seconds,
        )

    def _post(self, payload):
        with self.client._client() as c:
            r = c.post('/embeddings', headers={'Authorization': f'Bearer {self.client.api_key}'}, json=payload)
            r.raise_for_status()
            data = r.json()
        items = data.get('data') if isinstance(data, dict) else None
        if not isinstance(items, list) or not items:
            raise ValueError('多模态嵌入响应缺少 data')
        out = []
        for item in sorted(items, key=lambda x: x.get('index', 0) if isinstance(x, dict) else 0):
            vec = item.get('embedding') if isinstance(item, dict) else None
            if not isinstance(vec, list) or not vec:
                raise ValueError('多模态嵌入响应缺少向量')
            out.append([float(v) for v in vec])
        return out

    def embed_texts(self, texts):
        return self._post({'model': self.client.model, 'input': list(texts)})

    def embed_query_text(self, text):
        return self.embed_texts([text])[0]

    def embed_images(self, images):
        inputs = []
        for im in images:
            url = f"data:image/png;base64,{base64.b64encode(im).decode()}"
            inputs.append({'type': 'image_url', 'image_url': {'url': url}})
        return self._post({'model': self.client.model, 'input': inputs})


class VisionProvider:
    def __init__(self, client=None, settings=None):
        s=settings or get_settings()
        self.client=client or OpenAIClient(s.vision_base_url, s.vision_api_key.get_secret_value(), s.vision_model, s.vision_timeout_seconds)
    def analyze(self, images, prompt=''):
        msgs=[{'role':'user','content':[{'type':'text','text':prompt}]+[{'type':'image_url','image_url':{'url':f'data:image/png;base64,{base64.b64encode(im).decode()}'}} for im in images]}]
        return self._text(msgs)
    def _text(self, messages):
        from app.services.qa.output_parse import output_text, parse_model_output

        tp=TextProvider(OpenAIClient(self.client.base_url,self.client.api_key,self.client.model,self.client.timeout,self.client._transport))
        generated = tp.generate(messages)
        content = generated.get('content') if isinstance(generated, dict) else generated
        try:
            parsed = parse_model_output(content)
        except Exception:
            # 纯文本直接取 answer 文本，不把整段（含可能的 JSON 碎片）当 answer。
            parsed = {'answer': output_text(content), 'citations': []}
        if not isinstance(parsed.get('answer'), str):
            parsed = {'answer': output_text(content), 'citations': parsed.get('citations') if isinstance(parsed.get('citations'), list) else []}
        # 调用方按 TextProvider 的形状读取，这里统一成 {'content': JSON}。
        return {'content': json.dumps(parsed, ensure_ascii=False), 'raw': generated}
