import pytest
from app.services.qa.retrieval import retrieve
from app.services.qa.providers import EmbeddingProvider, TextProvider
from app.services.qa.intent import classify_intent
from app.services.qa.contract import validate_output
from app.services.qa.images import validate_images

def test_retrieve_basic():
    chunks=[{'text':'hello world'},{'text':'foo bar'}]
    r=retrieve('hello', chunks)
    assert isinstance(r, list) and r[0]['text'].startswith('hello')

def test_intent():
    assert classify_intent('compare a b')=='comparison'
    assert classify_intent('x', has_images=True)=='image'

def test_contract_rejects():
    with pytest.raises(ValueError):
        validate_output({'citation':'x'})

def test_ask_body_rejects_blank_query():
    from pydantic import ValidationError
    from app.web.qa import AskBody

    for blank in ("", "   ", " \n\t "):
        with pytest.raises(ValidationError):
            AskBody(query=blank)
    assert AskBody(query=" 有内容 ").query == " 有内容 "


def test_images():
    from PIL import Image
    import io
    img=Image.new('RGB',(10,10)); b=io.BytesIO(); img.save(b,format='PNG'); d=b.getvalue()
    assert validate_images([d])
    big=[d]*(5)
    import os
    os.environ.setdefault('IMAGE_MAX_COUNT','4')
    from app.core.config import reload_settings
    reload_settings()
    with pytest.raises(ValueError):
        validate_images(big)
