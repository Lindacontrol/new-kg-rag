from __future__ import annotations
from PIL import Image
import io
from app.core.config import get_settings

def validate_images(images, settings=None):
    s=settings or get_settings()
    if len(images)>s.image_max_count: raise ValueError('too many images')
    out=[]
    for im in images:
        if len(im)>s.image_max_bytes: raise ValueError('image too large')
        Image.open(io.BytesIO(im)).verify()
        out.append(im)
    return out
def load_image(path):
    with open(path,'rb') as f: data=f.read()
    validate_images([data]); return data
