from __future__ import annotations
CONTRACTS = {
 'knowledge': {'require_citation': False},
}
FORBIDDEN = ['citation','probability','_internal','score_raw']
def _keys(obj):
    if isinstance(obj, dict):
        for key, value in obj.items():
            yield key
            yield from _keys(value)
    elif isinstance(obj, list):
        for item in obj:
            yield from _keys(item)
def validate_output(obj: dict) -> dict:
    # 按键名精确匹配：`citation` 是禁用字段，但合法的 `citations` 不应被误伤。
    for key in _keys(obj):
        if key in FORBIDDEN:
            raise ValueError(f'forbidden field: {key}')
    return obj
def contract_for(intent): return CONTRACTS.get(intent, {})
